"""What a follow-up message sends the model of the calls earlier replies made, through the chat's own routes on the real
agent graph, by failure mode: the model is not told that it searched, so it denies it or searches again; what a tool
returned is sent among the instructions, where text from outside reads as the operator's; an answer from an earlier
search has no source to cite, so a base that withholds uncited answers replaces it, also when it only says what was
looked up; passages found beside a question, with no search call, are gone from the next message, so the model takes
back its own answer, also for a person who is not told which bases a chat searches; a search stored without its bases is
sent after the agent lost them; an approved change is sent twice, once as still waiting; a result stays in the
conversation after the agent lost the tool; a call that never ran, or one answered by an earlier copy, is sent as a call
with no result; every result of a long chat is sent whole; a masked value is sent to a system as if it were real; an
agent the conversation comes back to reads what another looked up; an instruction that cannot be filled any more drops
the approved change; the model is not told that a person approved a change, or that a declined one was not made, so it
says otherwise, or it is told so of a call nobody reviewed; it is not told of a change that was refused or got no
answer, so it denies that it asked for it; a reply that goes on after an approval is sent a result its agent may not
read any more, or is not sent one the agent still may, because nobody is there to ask for.

How a turn numbers those passages beside its own, and what it says of one cut short, is in
tests/unit/test_follow_up_kernel.py."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.contract import RESULT_WITHHELD
from ops_agent_kernel.kernel import KNOWLEDGE_WITHDRAWN
from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall, last_user_text, system_text
from ops_agents.activities.catalog import Fragment, SpecLoop, ToolDefinition
from ops_agents.activities.gateway import GatewayClient, GatewayRefused, GatewayToolExecutor
from ops_agents.activities.tools import LocalToolExecutor
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.api.runs import config, resolve
from ops_agents.store.base import metadata
from ops_agents.store.events import thread_events
from ops_engine.store import metadata as engine_metadata
from ops_service_kit.http import Json, JsonList
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.conftest import (
    SCRIPTED_PLAN,
    SEED,
    FakeGraphModels,
    calls_in,
    decide,
    returned,
    scripted_model,
    sse_events,
)
from tests.engine.test_lifecycle_rights import person

FRAUD, BRANCH, DISPUTE = "ag_fraud", "ag_branch", "ag_dispute"
MESSAGE = "I could not find that in the policies. A banker will call you back."
WITHHOLDS: Json = {"shape": "answer_with_citations", "withholdUncited": True, "noAnswerMessage": MESSAGE}
WIRES: Json = {
    "text": "The daily wire limit for a personal account is $10,000.",
    "title": "Wire Transfer Policy",
    "section": "3 Limits",
    "version": "v2",
    "itemId": "itm_wire",
}
CARDS: Json = {
    "text": "A lost card is replaced within five days.",
    "title": "Card Policy",
    "section": "2 Loss",
    "version": "v1",
    "itemId": "itm_card",
    "kbId": "kb_people",
}
SEARCH = ToolCall("search_knowledge", {"query": "wire"})
# Names its base, so the same search again in one reply is answered from the first, with a note.
IN_PEOPLE = ToolCall("search_knowledge", {"query": "wire", "collections": ["kb_people"]})
PRIYA = ToolCall("lookup_customer", {"query": "CUS-4471"})
ASKS_FOR_PROOF = ToolCall(
    "request_document", {"customerId": "CUS-4471", "document": "proof of address", "reason": "Moved"}
)
PLANS = [ToolCall("plan", SCRIPTED_PLAN)]
HELPER, HELPED = f"agent__{DISPUTE}", "The dispute is still open."
HANDBOOK = ToolCall("read_handbook", {"topic": "wires"})
# On the customer's record and in nothing a person or an agent says in these tests.
ON_RECORD = "Harbourline Electronics"

Request = list[Json]
Line = str | list[ToolCall] | Callable[[Request], str]


@dataclass
class Model:
    """The scripted model of a chat: each call that offers tools takes the next line, and `requests` keeps what it was
    sent since the last `then`. A change refused for want of a plan is made again under one, as a model told so does."""

    inner: Any
    queue: list[Line] = field(default_factory=list[Line])
    requests: list[Request] = field(default_factory=list[Request])
    # What it answers when told that its finished reply is wrong (kernel answer_check).
    corrected: str = ""

    def then(self, *lines: Line) -> None:
        self.queue[:] = lines
        self.requests.clear()

    def __call__(self, messages: Request, tools: list[Json]) -> Answer:
        if self.corrected and last_user_text(messages).startswith("Your reply "):
            return self.corrected
        if not tools or last_user_text(messages).startswith("<remember>"):
            return cast(Answer, self.inner(messages, tools))
        self.requests.append(messages)
        if refused := conftest.plan_first_refused(messages):
            return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN), *refused])
        line = self.queue.pop(0)
        if isinstance(line, str):
            return line
        return line(messages) if callable(line) else Reply(tool_calls=line)


@dataclass
class Kb:
    """kb-service: the block's search finds `passages`, in a base with the answer settings `answers`."""

    passages: list[Json] = field(default_factory=list[Json])
    answers: Json = field(default_factory=dict[str, Any])

    # The team's bases as kb-service lists them now: the seeded ones, and those a test adds.
    seeded: list[Json] = field(default_factory=lambda: [{"id": "kb_people", "name": "People policies"}])
    others: list[Json] = field(default_factory=list[Json])

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/knowledge-bases/refs":
            data: Any = [*self.seeded, *self.others]
        else:
            data = {"passages": self.passages, "answers": self.answers}
        return httpx.Response(200, json={"success": True, "data": data})


@dataclass
class Desk:
    client: AsyncClient
    rt: Runtime
    kb: Kb
    model: Model
    engine: AsyncEngine

    async def chat(self, agent: str, *kbs: str) -> str:
        made = await self.client.post("/chat/threads", json={"agentId": agent, "kbIds": list(kbs)})
        assert made.status_code == 201, made.text
        return str(made.json()["data"]["id"])

    async def say(self, thread: str, text: str, *lines: Line) -> dict[str, Any]:
        """One message whose reply the model writes with `lines`; the reply as a reload reads it."""
        self.model.then(*lines)
        sent = await self.client.post(
            f"/chat/threads/{thread}/messages", json={"content": text}, headers={"Accept": "text/event-stream"}
        )
        assert sent.status_code == 200 and sse_events(sent.text), sent.text
        read = await self.client.get(f"/chat/threads/{thread}")
        return cast(dict[str, Any], read.json()["data"]["messages"][-1])

    def change(self, agent: str, **update: Any) -> None:
        at = next(i for i, a in enumerate(self.rt.catalog.agents) if a.id == agent)
        self.rt.catalog.agents[at] = self.rt.catalog.agents[at].model_copy(update=update)


def search_from_a_row(rt: Runtime) -> None:
    """The registry's knowledge search, answered from a row of its own."""
    rt.catalog.tools.append(
        ToolDefinition(
            name="search_knowledge",
            server="kb",
            description="Search knowledge",
            access="read",
            input_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            kind="lookup",
            dataset="policies",
            match_fields=["topic"],
        )
    )
    rt.catalog.datasets["policies"] = cast(Any, [{"topic": "wire limits", "passages": [WIRES]}])


def reads_a_handbook(desk: Desk) -> None:
    """The branch agent holds a tool other than the search that returns a passage, too long to be sent again whole."""
    desk.rt.catalog.tools.append(
        ToolDefinition(
            name="read_handbook",
            server="handbook",
            description="Read a page of the handbook",
            access="read",
            input_schema={"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]},
            kind="lookup",
            dataset="handbook",
            match_fields=["topic"],
        )
    )
    page = {"version": "2026-03-14", "title": "Wires", "itemId": "itm_book", "text": "Wires go out at noon. " * 250}
    desk.rt.catalog.datasets["handbook"] = cast(Any, [{"topic": "wires", "passages": [page]}])
    held = next(a for a in desk.rt.catalog.agents if a.id == BRANCH).tools
    desk.change(BRANCH, tools=[*held, "read_handbook"])


@pytest.fixture
async def desk(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Desk]:
    model, kb = Model(conftest.scripted), Kb()
    monkeypatch.setattr(conftest, "scripted", model)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        kb_client=httpx.AsyncClient(transport=httpx.MockTransport(kb.handle), base_url="http://kb"),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        rt = cast(Runtime, app.state.runtime)
        search_from_a_row(rt)
        kb.seeded = [{"id": k.id, "name": k.name} for k in rt.catalog.knowledge_bases]
        yield Desk(client, rt, kb, model, engine)


def assert_every_call_is_answered(request: Request) -> None:
    """Each call has its result in the messages right after it, and no result stands alone."""
    waiting: list[str] = []
    for m in request:
        if m.get("role") == "tool":
            assert m["tool_call_id"] in waiting, f"a result of no call: {m}"
            waiting.remove(str(m["tool_call_id"]))
            continue
        assert waiting == [], f"calls with no result before {m}"
        waiting = [str(c["id"]) for c in cast(list[Json], m.get("tool_calls") or [])]
    assert waiting == [], f"the request ends on calls with no result: {waiting}"


def question(request: Request, words: str) -> str:
    """The person's message that says `words`, as the model is sent it."""
    texts = [
        m["content"]
        if isinstance(m["content"], str)
        else "".join(str(p["text"]) for p in cast(list[Json], m["content"]))
        for m in request
        if m.get("role") == "user"
    ]
    [asked] = [t for t in texts if words in t]
    return asked


def earlier_reply(request: Request, words: str) -> str:
    """The text of the earlier reply that says `words`, as the model is sent it."""
    texts = [
        "".join(str(part["text"]) for part in cast(list[Json], m["content"]))
        for m in request
        if m.get("role") == "assistant" and m.get("content")
    ]
    [said] = [t for t in texts if words in t]
    return said


async def test_a_follow_up_is_sent_the_search_as_a_call_and_its_result(desk: Desk) -> None:
    # Too long to be sent whole again: the passages kept of it are still numbered, so they can be cited.
    more = [{**CARDS, "itemId": f"itm_{n}", "text": f"Rule {n}. " + "x" * 1_500} for n in range(4)]
    desk.rt.catalog.datasets["policies"] = cast(Any, [{"topic": "wire limits", "passages": [WIRES, *more]}])
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    # A base that lets an answer stand without a source: the reply is not written again to add one.
    desk.model.corrected = "I searched for wire [1]."
    second = await desk.say(thread, "Which word did you search for?", "I searched for wire.")
    assert second["content"] == "I searched for wire.", second["content"]
    [request] = desk.model.requests
    assert [(name, given["query"]) for name, given in calls_in(request)] == [("search_knowledge", "wire")], request
    [result] = returned(request, every=True)
    assert isinstance(result, dict), result
    kept = cast(list[Json], result["passages"])
    assert (kept[0]["n"], kept[0]["text"], len(kept) < 5) == (1, WIRES["text"], True), kept
    assert earlier_reply(request, "It is $10,000") == "It is $10,000 [1]."
    assert_every_call_is_answered(request)
    assert str(WIRES["text"]) not in system_text(request), "a tool's result is among the instructions"


@pytest.mark.parametrize(
    ("asks", "answer", "corrected", "cites"),
    [
        ("Which word did you search for?", "I searched for wire.", "I searched for wire [1].", ["itm_wire"]),
        ("And for a business?", "For a business it is $50,000.", "For a business it is $50,000 a day.", []),
    ],
    ids=["what was looked up", "a fact with no source"],
)
async def test_a_follow_up_answer_is_kept_only_with_its_source(
    desk: Desk, asks: str, answer: str, corrected: str, cites: list[str]
) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    desk.model.corrected = corrected
    second = await desk.say(thread, asks, answer)
    assert second["content"] == (corrected if cites else MESSAGE), second["content"]
    assert [c["documentId"] for c in cast(list[Json], second.get("citations") or [])] == cites, second
    assert bool(second.get("noAnswer")) is not bool(cites), second


@pytest.mark.parametrize(
    ("call", "beside", "answer"),
    [
        (PRIYA, [], "It is for $212.00."),
        (PRIYA, [CARDS], "It is a dispute, for $2,120.00."),
        (ASKS_FOR_PROOF, [], "No. A reviewer declined it: no request was sent."),
    ],
    ids=["an amount", "an amount, beside a passage that does not hold it", "a declined change"],
)
async def test_an_answer_after_a_call_is_kept_without_a_passage(
    desk: Desk, call: ToolCall, beside: list[Json], answer: str
) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    thread = await desk.chat(BRANCH, "kb_people")
    if call is ASKS_FOR_PROOF:
        await desk.say(thread, "Ask for proof of address", [call])
        desk.model.then("It was declined.")
        await decide(desk.client, thread, "rejected", reason="Not needed")
    else:
        # A system that keeps an amount as a number keeps no zeros after it.
        record = {"customerId": "CUS-4471", "openItem": "DSP-2210", "amount": 2120, "fee": 212}
        desk.rt.catalog.datasets["customers"] = cast(Any, [record])
        await desk.say(thread, "Look up CUS-4471", [call], "It is on file.")
    # A reply between them that reads nothing leaves the call as the last thing read.
    await desk.say(thread, "Is anything open?", "Nothing is open.")
    desk.kb.passages = beside
    # A model told to cite names a passage that says nothing of the record.
    desk.model.corrected = f"{answer} [1]"
    last = await desk.say(thread, "What came of it?", answer)
    assert last["content"] == answer, last["content"]
    assert not any(last.get(k) for k in ("error", "citations", "noAnswer")), last


@pytest.mark.parametrize(
    "then",
    [
        "after a passage used since the call",
        "after a lookup the agent may no longer read",
        "after a search that found nothing",
        "after an earlier search only",
        "after a call that brought passages",
        "after a search whose result is left out for its size, beside a lookup",
    ],
)
async def test_an_answer_with_no_value_needs_a_source_when_a_call_is_not_its_only_one(desk: Desk, then: str) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    desk.rt.catalog.datasets["policies"] = []
    thread = await desk.chat(BRANCH, "kb_people")
    claim = "Yes, you can wire abroad."
    lines: list[Line] = [claim]
    if then == "after an earlier search only":
        await desk.say(thread, "What is the rule on wires?", [SEARCH], "I found nothing on wires.")
    elif then == "after a call that brought passages":
        reads_a_handbook(desk)
        await desk.say(thread, "Open the wire handbook", [HANDBOOK], "Here it is [1].")
        # A value of the passage that is no part of its text.
        claim = "Yes, the version of 2026-03-14 lets you wire abroad."
        lines = [claim]
    elif then == "after a search whose result is left out for its size, beside a lookup":
        long = {**WIRES, "text": f"{WIRES['text']} {'Limits reset at midnight. ' * 20}"}
        desk.rt.catalog.datasets["policies"] = cast(Any, [{"topic": "wire limits", "passages": [long]}])
        ids = [f"CUS-900{n}" for n in range(4)]
        desk.rt.catalog.datasets["customers"] = [{"customerId": i, "notes": "n" * 3_800} for i in ids]
        lookups = [ToolCall(PRIYA.name, {"query": i}) for i in ids]
        await desk.say(thread, "May these four wire abroad?", [SEARCH], lookups, "They are on file.")
    else:
        await desk.say(thread, "Look up CUS-4471", [PRIYA], "It is on file.")
    if then == "after a passage used since the call":
        desk.kb.passages = [CARDS]
        cited = await desk.say(thread, "And a lost card?", "It takes five days [1].")
        assert cited["citations"], cited
        # The base is gone, so its passage is not sent again: only the reply that cited it says it was used.
        desk.kb.passages, desk.kb.seeded = [], []
    if then == "after a lookup the agent may no longer read":
        held = next(a for a in desk.rt.catalog.agents if a.id == BRANCH).tools
        reads_a_handbook(desk)
        desk.rt.catalog.datasets["handbook"] = cast(Any, [{"topic": "wires", "abroad": "yes"}])
        read = await desk.say(thread, "Open the wire handbook", [HANDBOOK], "Here it is.")
        assert [c["status"] for c in read["toolCalls"]] == ["success"], read
        desk.change(BRANCH, tools=held)
    if then == "after a search that found nothing":
        lines = [[SEARCH], claim]
    desk.model.corrected = claim
    last = await desk.say(thread, "Can I wire abroad?", *lines)
    if then == "after a search whose result is left out for its size, beside a lookup":
        request = desk.model.requests[0]
        assert "left out" in told(request, SEARCH.name) and "n" * 3_800 in told(request, PRIYA.name), request
    assert last["content"] == MESSAGE, last["content"]


async def test_a_policy_question_after_a_record_lookup_still_needs_a_source(desk: Desk) -> None:
    answers = (
        # The figure is on the record too, but it is the policy's: the passage found beside the question holds it.
        "It is $10,000 a day.",
        # It gives an id from the record, and a figure that is not on it: the branch's code 0042 is no amount.
        "With DSP-2210 open it is $42 a day.",
        # The id is what the lookup was given, so it does not show that the record was read.
        "CUS-4471 has no daily wire limit.",
        # What the record shares with the answer is a small number and a year.
        "It has been 5 wires a day since 2016.",
        # The record holds 24 as well, as hours: a small number names no record, also when it is told with cents.
        "The fee is $24.00.",
    )
    desk.kb.answers = {"kb_people": WITHHOLDS}
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    record = {"customerId": "CUS-4471", "since": "2016", "wireLimit": "$10,000", "wiresToday": "5"}
    desk.rt.catalog.datasets["customers"] = [{**record, "openItems": "DSP-2210", "branch": "0042", "holdHours": "24"}]
    thread = await desk.chat(BRANCH, "kb_people")
    await desk.say(thread, "Look up CUS-4471", [PRIYA], "It is on file.")
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    for answer in answers:
        desk.model.corrected = answer
        said = await desk.say(thread, "What is the wire limit for a personal account?", answer)
        assert (said["content"], said["noAnswer"]) == (MESSAGE, True), (answer, said)


async def test_an_answer_that_names_an_earlier_record_by_an_id_of_letters_and_digits_is_kept(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    record = {"note": "NOTE-5d99cf", "hold": "24-hour", "review": "24hours", "call": "1h30min", "fee": "212"}
    desk.rt.catalog.datasets["customers"] = [{"customerId": "CUS-4471", **record, "since": "2016", "terms": "v2"}]
    desk.kb.passages = [{**CARDS, "kbId": "kb_people"}]
    thread = await desk.chat(BRANCH, "kb_people")
    await desk.say(thread, "Look up CUS-4471", [PRIYA], "It is on file, and a lost card takes five days [1].")

    async def said(answer: str) -> object:
        desk.model.corrected = answer
        return (await desk.say(thread, "Is the note on the record?", answer))["content"]

    for answer in ("The note is on the record: NOTE-5d99cf.", "Yes, it is note 5d99cf."):
        assert await said(answer) == answer
    # Each is on the record as well, and on many others: a length of time, a small number, a year and a version.
    for value in ("24-hour", "24hours", "1h30min", "212", "2016", "v2"):
        assert await said(f"Yes, the rule is {value}.") == MESSAGE, value
    # A passage that holds the id is the source to cite.
    desk.kb.passages = [{**CARDS, "kbId": "kb_people", "text": "A sample note is NOTE-5d99cf."}]
    assert await said("The note is on the record: NOTE-5d99cf.") == MESSAGE
    desk.kb.passages = [{**CARDS, "kbId": "kb_people"}]
    # Once a call was asked with the id, naming it does not show that a result was read.
    await desk.say(thread, "Look up NOTE-5d99cf", [ToolCall(PRIYA.name, {"query": "NOTE-5d99cf"})], "I looked.")
    assert await said("The note is on the record: NOTE-5d99cf.") == MESSAGE


async def test_an_earlier_record_whose_result_is_not_sent_again_is_no_source(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    ids = [f"CUS-900{n}" for n in range(6)]
    desk.rt.catalog.datasets["customers"] = [{"customerId": i, "notes": f"{i} " + "n" * 3_500} for i in ids]
    thread = await desk.chat(BRANCH, "kb_people")
    for i in ids:
        await desk.say(thread, f"Look up {i}", [ToolCall("lookup_customer", {"query": i})], "Found.")
    # Only the input of the first call is still sent, and it names the customer.
    desk.model.corrected = "CUS-9000 has no open item."
    last = await desk.say(thread, "Has CUS-9000 an open item?", "CUS-9000 has no open item.")
    [request] = desk.model.requests
    assert "its result is left out here" in str(returned(request, every=True)[0]), returned(request, every=True)[0]
    assert last["content"] == MESSAGE, last["content"]


async def test_a_follow_up_is_sent_the_passages_found_beside_the_earlier_question(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    desk.change(FRAUD, tools=[])
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")
    # Another piece of the same document takes number 1 in this turn.
    desk.kb.passages = [{**CARDS, "itemId": WIRES["itemId"]}]
    desk.model.corrected = "I looked up the wire limit: $10,000 [2]."
    second = await desk.say(thread, "What did you look up?", "I looked up the wire limit: $10,000.")
    [request] = desk.model.requests
    assert f"[2] Wire Transfer Policy — 3 Limits (version v2): {WIRES['text']}" in question(request, "What is the wire")
    assert earlier_reply(request, "It is $10,000") == "It is $10,000 [2]."
    assert str(WIRES["text"]) not in system_text(request), "a passage is among the instructions"
    assert "the person did not send it" in system_text(request), system_text(request)
    assert "shortened" not in system_text(request), "the rule is for a shortened passage only"
    assert second["content"] == "I looked up the wire limit: $10,000 [2].", second["content"]
    [cited] = second["citations"]
    assert (cited["documentId"], cited["section"], cited["version"]) == ("itm_wire", "3 Limits", "v2"), cited
    # Found again for a later question, the passage still stands beside the one it first answered.
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    await desk.say(thread, "And which limit was it?", "It was $10,000 [1].")
    [request] = desk.model.requests
    assert f"[1] Wire Transfer Policy — 3 Limits (version v2): {WIRES['text']}" in question(request, "What is the wire")


async def test_a_person_who_may_not_read_knowledge_is_shown_no_base_a_search_ran_on(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Model(conftest.scripted)
    monkeypatch.setattr(conftest, "scripted", model)
    c, rt = stack
    search_from_a_row(rt)
    lena = person("lena", "team_ops", "chat_user")
    made = await c.post("/v1/chat/threads", json={"agentId": FRAUD, "kbIds": []}, headers=lena)
    thread = made.json()["data"]["id"]
    ask = "What is the daily wire limit for a personal account?"
    model.then("It is on file [1].")
    first = await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": ask}, headers=lena)
    [beside] = [e["citations"][0]["snippet"] for e in sse_events(first.text) if e.get("type") == "citations"]
    model.then([SEARCH], "It is $10,000 [1].")
    stream = await c.post(
        f"/v1/chat/threads/{thread}/messages", json={"content": "What is the wire limit?"}, headers=lena
    )
    run = (await c.get(f"/v1/threads/{thread}/runs", headers=lena)).json()["data"][-1]["runId"]
    shown = {"a reply with a passage beside its question": first, "the reply as it streams": stream}
    for way, path in {
        "the conversation": f"/v1/chat/threads/{thread}",
        "the run's state": f"/v1/threads/{thread}/state",
        "the run's events": f"/v1/threads/{thread}/runs/{run}/events?follow=false",
        "the run's steps": f"/v1/threads/{thread}/runs/{run}/trace",
    }.items():
        shown[way] = await c.get(path, headers=lena)
    for way, read in shown.items():
        assert read.status_code == 200, (way, read.text)
    assert "search_knowledge" in stream.text, stream.text
    named = [way for way, read in shown.items() if "kb_people" in read.text]
    assert named == [], "these name the base to a person who may not read knowledge"
    # The agent still knows what it found, by the call and beside the question.
    model.then("The wire limit.")
    await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": "What was it?"}, headers=lena)
    [request] = model.requests
    assert str(WIRES["text"]) in json.dumps(returned(request, every=True)), request
    assert beside in question(request, ask), request


async def test_an_earlier_passage_is_sent_only_while_the_agent_reads_its_base(desk: Desk) -> None:
    desk.change(FRAUD, all_team_knowledge=True)
    desk.kb.others = [{"id": "kb_wires", "name": "Wire desk"}]
    found = {**WIRES, "knowledgeBase": "Wire desk"}
    desk.rt.catalog.datasets["policies"] = cast(Any, [{"topic": "wire limits", "passages": [found]}])
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    second = await desk.say(thread, "And per day?", "As I said, $10,000 a day [1].")
    assert [c["documentId"] for c in second["citations"]] == ["itm_wire"], second["citations"]
    [request] = desk.model.requests
    assert str(WIRES["text"]) in json.dumps(request), "the agent reads the base, so it is sent what it found there"
    # The base is deleted, or moved to a team the agent does not read: kb-service lists it for this team no more.
    desk.kb.others = []
    await desk.say(thread, "Is that per person?", "I said $10,000 a day.")
    [request] = desk.model.requests
    assert str(WIRES["text"]) not in json.dumps(request), "sent a passage of a base the team has no more"
    # The base is back, and the agent is left with the conversation's own base.
    desk.kb.others = [{"id": "kb_wires", "name": "Wire desk"}]
    desk.change(FRAUD, all_team_knowledge=False)
    await desk.say(thread, "And per account?", "I said $10,000 a day.")
    [request] = desk.model.requests
    assert str(WIRES["text"]) not in json.dumps(request), "sent a passage of a base the agent reads no more"
    # What a reply found in every base of the team, and waits with, is judged by the base each passage names; a result
    # that is no list of passages names none.
    listed, unlisted = {"topic": "wire limits", "passages": [found]}, {"topic": "wire limits", "text": found["text"]}
    for left, row, sent in ((desk.kb.others, listed, True), ([], listed, False), (desk.kb.others, unlisted, False)):
        desk.rt.catalog.datasets["policies"] = cast(Any, [row])
        desk.change(FRAUD, all_team_knowledge=True, tools=["search_knowledge", "request_document"])
        desk.kb.others = [{"id": "kb_wires", "name": "Wire desk"}]
        waits = await desk.chat(FRAUD, "kb_people")
        await desk.say(waits, "Ask for proof of address", PLANS, [SEARCH], [SEARCH, ASKS_FOR_PROOF])
        desk.kb.others = left
        assert_both_searches(await approved(desk, waits), sent=sent)
        await desk.say(waits, "Is it sent?", "Yes.")
        assert (str(WIRES["text"]) in json.dumps(desk.model.requests)) is sent, (left, row, desk.model.requests)
    # A passage found beside a question goes with its base too, and its number is taken out of the earlier reply.
    desk.change(FRAUD, all_team_knowledge=False, default_kb_ids=["kb_people"])
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    beside = await desk.chat(FRAUD)
    await desk.say(beside, "What is the wire limit?", "It is $10,000 [1].")
    desk.kb.passages = [{**CARDS, "itemId": WIRES["itemId"]}]
    desk.change(FRAUD, default_kb_ids=["kb_eng"])
    await desk.say(beside, "And a lost card?", "Five days [1].")
    [request] = desk.model.requests
    assert str(WIRES["text"]) not in json.dumps(request), request
    assert earlier_reply(request, "It is $10,000") == "It is $10,000.", "its number names another passage here"


async def test_a_result_is_not_sent_once_the_agent_lost_the_tool(desk: Desk) -> None:
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Look up CUS-4471", [PRIYA], "Priya has one open item.")
    await desk.say(thread, "Anything else?", "No.")
    assert ON_RECORD in json.dumps(desk.model.requests), "the record is there while the agent holds the tool"
    desk.change(BRANCH, tools=["request_document"])
    await desk.say(thread, "Anything else?", "No.")
    assert ON_RECORD not in json.dumps(desk.model.requests), desk.model.requests
    # Lost while a change waits: the record an earlier reply read goes, and the one read in the step that waits.
    desk.change(BRANCH, tools=["lookup_customer", "request_document"])
    await desk.say(thread, "Ask for proof of address", PLANS, [PRIYA, ASKS_FOR_PROOF])
    assert ON_RECORD in json.dumps(desk.model.requests), "the record is there while the agent holds the tool"
    desk.change(BRANCH, tools=["request_document"])
    request = await approved(desk, thread)
    assert ON_RECORD not in json.dumps(request), request
    assert [name for name, _ in calls_in(request)].count(PRIYA.name) == 2, calls_in(request)


async def test_a_search_is_not_sent_once_the_agent_lost_the_base_it_ran_on(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread = await desk.chat(FRAUD)
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is on file [1].")
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) in json.dumps(desk.model.requests), "the passage is there while the agent holds the base"
    desk.change(FRAUD, default_kb_ids=["kb_eng"])
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) not in json.dumps(desk.model.requests), desk.model.requests
    # The same while a change waits: what the reply that waits found itself is judged by the bases it had.
    desk.change(FRAUD, tools=["search_knowledge", "request_document"])
    # With the tool rules a call made twice in one reply leaves the tools open.
    monkeypatch.setitem(desk.rt.catalog.__dict__, "tool_rules", True)
    # A search that failed found nothing, so what it said is kept.
    failed, runs = ToolCall(SEARCH.name, {"query": "fees", "collections": ["kb_people"]}), LocalToolExecutor.execute
    why: Json = {"error": "The search was refused.", "code": "gateway_refused", "refused": [{"kbId": "kb_fees"}]}

    async def answers(tools: LocalToolExecutor, tool: str, arguments: Json, **rest: Any) -> ToolOutcome:
        refused = arguments.get("query") == "fees"
        return ToolOutcome(False, why) if refused else await runs(tools, tool, arguments, **rest)

    monkeypatch.setattr(LocalToolExecutor, "execute", answers)
    for left, sent in ((["kb_people", "kb_eng"], True), (["kb_eng"], False)):
        desk.change(FRAUD, default_kb_ids=["kb_people"])
        waits = await desk.chat(FRAUD)
        await desk.say(waits, "Ask for proof of address", PLANS, [IN_PEOPLE, failed], [IN_PEOPLE, ASKS_FOR_PROOF])
        desk.change(FRAUD, default_kb_ids=left)
        assert_both_searches(await approved(desk, waits), sent=sent, noted=True)
    # Without them the same failed search asked for again closes the tools, so only a plan can still wait for a person.
    monkeypatch.setitem(desk.rt.catalog.__dict__, "tool_rules", False)
    desk.change(FRAUD, default_kb_ids=["kb_people"], loop=SpecLoop(reviewPlan=True))
    waits = await desk.chat(FRAUD)
    await desk.say(waits, "What are the fees?", [failed], [failed], PLANS)
    desk.model.then("The search was refused.")
    await decide(desk.client, waits, "approved")
    again = told(desk.model.requests[0], SEARCH.name)
    assert (again.count(str(why["error"])), RESULT_WITHHELD in again) == (2, False), again


async def test_a_search_stored_without_its_bases_is_not_sent_to_an_agent_held_to_its_own(desk: Desk) -> None:
    """Such a search ran on every base of the team, or was stored before a search named its bases."""
    stored: Json = {"query": "wire"}

    def as_stored(data: object) -> object:
        if isinstance(data, list):
            return [as_stored(d) for d in cast(list[object], data)]
        if not isinstance(data, dict):
            return data
        kept = {k: as_stored(v) for k, v in cast(Json, data).items()}
        return {**kept, "input": stored} if "input" in kept and "search_knowledge" in kept.values() else kept

    thread = await desk.chat(FRAUD)
    # What it cites came from that search, not from the agent's own bases, so it is not sent beside the question.
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is on file [1].")
    async with desk.engine.begin() as c:
        for row in (await c.execute(sa.select(thread_events).where(thread_events.c.thread_id == thread))).all():
            await c.execute(
                sa.update(thread_events).where(thread_events.c.id == row.id).values(data=as_stored(row.data))
            )
    read = (await desk.client.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-1]
    assert [c["input"] for c in read["toolCalls"]] == [stored], "the reply is stored as an old one"
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) not in json.dumps(desk.model.requests), desk.model.requests


async def test_an_approved_change_is_sent_once_with_what_it_returned(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    whole = f"{WIRES['text']} {'Limits reset at midnight. ' * 20}They cover all accounts together."
    desk.kb.passages = [{**WIRES, "text": whole, "kbId": "kb_people"}]
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")
    desk.kb.passages = []
    asks = ToolCall("request_document", {"customerId": "CUS-4471", "document": "proof of address", "reason": "Moved"})
    await desk.say(thread, "Ask for proof of address", [asks])
    desk.model.then("It is sent.")
    await decide(desk.client, thread, "approved")
    # The reply that goes on still holds the earlier passage, so it has the rules for reading one.
    [went_on] = desk.model.requests
    earlier = question(went_on, "What is the wire")
    assert str(WIRES["text"]) in earlier and "shortened here" in earlier and whole not in earlier, earlier
    assert "the person did not send it" in system_text(went_on), system_text(went_on)
    assert "take back an earlier answer because the rest is not shown" in system_text(went_on), system_text(went_on)
    await desk.say(thread, "Is it sent?", "Yes.")
    [request] = desk.model.requests
    assert [name for name, _ in calls_in(request)] == [asks.name], calls_in(request)
    assert "sent to CUS-4471" in str(returned(request, every=True)), returned(request, every=True)
    assert_every_call_is_answered(request)


async def test_every_call_is_sent_again_once_with_its_result_or_how_it_ended(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread = await desk.chat(BRANCH)
    # The same lookup twice (the second is answered from the first), one that fails, then a change a reviewer refuses.
    asks = ToolCall("request_document", {"customerId": "CUS-4471", "document": "proof of address", "reason": "Moved"})
    await desk.say(thread, "Look up CUS-4471", [PRIYA], [PRIYA], "Priya has one open item.")
    failed = await desk.say(thread, "And Daniel?", [ToolCall(PRIYA.name, {"query": "[email]"})], "It failed.")
    assert [c["status"] for c in failed["toolCalls"]] == ["failed"], failed["toolCalls"]
    waiting = await desk.say(thread, "Ask for proof of address", [asks])
    assert [c["status"] for c in waiting["toolCalls"] if c["name"] == asks.name] == ["waiting"], waiting["toolCalls"]
    desk.model.then("The reviewer said no.")
    await decide(desk.client, thread, "rejected", reason="Not needed")
    await desk.say(thread, "Is it sent?", "No.")
    [request] = desk.model.requests
    assert [name for name, _ in calls_in(request)] == [PRIYA.name, PRIYA.name, asks.name], calls_in(request)
    assert "did not go through" in returned(request, every=True)[1], returned(request, every=True)
    assert_every_call_is_answered(request)
    # A change nobody has to approve, refused by the system and sent again corrected in the same reply.
    tools = desk.rt.catalog.tools
    at = next(i for i, t in enumerate(tools) if t.name == asks.name)
    tools[at] = tools[at].model_copy(update={"requires_approval": False})
    refusal: Json = {"error": {"code": "UPSTREAM_ERROR", "status": 422, "message": "No such document."}}
    ends = [ToolOutcome(False, refusal), ToolOutcome(True, {"result": "sent to CUS-4471"})]

    async def answers(*_: object, **__: object) -> ToolOutcome:
        return ends.pop(0)

    monkeypatch.setattr(LocalToolExecutor, "execute", answers)
    thread = await desk.chat(BRANCH)
    wrong = ToolCall(asks.name, {**asks.arguments, "document": "proof"})
    fixed = await desk.say(thread, "Ask for proof of address", PLANS, [wrong], [asks], "It is sent.")
    assert [c["status"] for c in fixed["toolCalls"] if c["name"] == asks.name] == ["failed", "success"], fixed
    await desk.say(thread, "Try again", "It was sent already.")
    [request] = desk.model.requests
    assert calls_in(request) == [(c.name, dict(c.arguments)) for c in (wrong, asks)], calls_in(request)
    refused, sent = [str(r) for r in returned(request, every=True)]
    assert "changed nothing" in refused and "sent to CUS-4471" not in refused, refused
    assert "sent to CUS-4471" in sent and "changed nothing" not in sent, sent
    assert_every_call_is_answered(request)


REVIEWED = "A person reviewed this call"
APPROVED = f"{REVIEWED} and approved it"
DECLINED = f"{REVIEWED} and declined it, so it was not made"
HELPER_DECLINED = "A person declined something this agent asked to do, so that was not done."


def told(request: Request, tool: str) -> str:
    """What the request says the calls of `tool` returned."""
    made = {
        str(c["id"])
        for m in request
        for c in cast(list[Json], m.get("tool_calls") or [])
        if cast(Json, c["function"])["name"] == tool
    }
    return "\n".join(
        str(m.get("content")) for m in request if m.get("role") == "tool" and str(m["tool_call_id"]) in made
    )


def assert_both_searches(request: Request, *, sent: bool, noted: bool = False) -> None:
    """A search and the same one again, `noted` when it is answered from the first, are both sent with what they found,
    or neither is and nothing they found is anywhere in the request."""
    results = told(request, SEARCH.name)
    assert json.dumps(request).count(str(WIRES["text"])) == (2 if sent else 0), request
    assert results.count(RESULT_WITHHELD) == (0 if sent else 2), results
    assert ('"note"' in results) is (sent and noted), results


async def approved(desk: Desk, thread: str) -> Request:
    """What the reply is sent when it goes on after the change `ASKS_FOR_PROOF` is approved, by a person who is not in
    the chat: every call with its result, and the change made once."""
    desk.model.then("It is sent.")
    await decide(desk.client, thread, "approved")
    [request] = desk.model.requests
    assert_every_call_is_answered(request)
    assert told(request, ASKS_FOR_PROOF.name).count("sent to CUS-4471") == 1, told(request, ASKS_FOR_PROOF.name)
    return [*request]


async def reviewed(
    desk: Desk, decision: str, reason: str | None = None, thread: str | None = None
) -> tuple[str, Request, str]:
    """A change that waits and is decided, in `thread` or a new chat: the chat, what the reply that goes on is sent,
    and who decided."""
    thread = thread or await desk.chat(BRANCH)
    await desk.say(thread, "Ask for proof of address", [ASKS_FOR_PROOF])
    desk.model.then("Done.")
    review = await decide(desk.client, thread, decision, reason=reason)
    [went_on] = desk.model.requests
    return thread, [*went_on], str(review["decidedBy"])


async def test_only_the_approved_change_is_told_as_approved_by_a_person_then_and_in_the_next_message(
    desk: Desk,
) -> None:
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Look up CUS-4471", [PRIYA], "Priya has one open item.")
    same_turn = [*desk.model.requests[-1]]
    await desk.say(thread, "Anything else?", "No.")
    [before] = [*desk.model.requests]
    for request in (same_turn, before):
        assert REVIEWED not in json.dumps(request), request
    _, went_on, reviewer = await reviewed(desk, "approved", thread=thread)
    await desk.say(thread, "Is it sent?", "Yes.")
    [after] = desk.model.requests
    for request in (same_turn, before, went_on, after):
        looked_up = told(request, PRIYA.name)
        assert ON_RECORD in looked_up and REVIEWED not in looked_up, looked_up
    for request in (went_on, after):
        said = told(request, ASKS_FOR_PROOF.name)
        assert APPROVED in said and "sent to CUS-4471" in said, said
        assert reviewer not in json.dumps(request), "the model is told who reviewed it"
        assert_every_call_is_answered(request)


async def test_a_declined_change_is_told_as_declined_and_not_made_then_and_in_the_next_message(desk: Desk) -> None:
    thread, went_on, reviewer = await reviewed(desk, "rejected", "Not needed")
    await desk.say(thread, "Is it sent?", "No.")
    [after] = desk.model.requests
    for request in (went_on, after):
        said = told(request, ASKS_FOR_PROOF.name)
        assert DECLINED in said and "Not needed" in said and APPROVED not in said, said
        assert "sent to CUS-4471" not in said, said
        assert reviewer not in json.dumps(request), "the model is told who reviewed it"
    # The change is the helper's: the agent that asked it is told that something was declined, whatever the helper says.
    desk.change(BRANCH, tools=[ASKS_FOR_PROOF.name, PRIYA.name, f"agent:{DISPUTE}"])
    asks = [ToolCall("request_document", {**ASKS_FOR_PROOF.arguments, "document": d}) for d in PAPERS]
    for decisions in (["rejected"], ["rejected", "approved"]):
        thread = await desk.chat(BRANCH)
        helper = ToolCall(HELPER, {"question": "Is the dispute open?"})
        await desk.say(thread, "Have it asked for", [planned(*APART)], [helper], asks[: len(decisions)])
        desk.model.then(HELPED, [PRIYA], "Done.")
        reviews = [await decide(desk.client, thread, d, reason="Not needed") for d in decisions]
        sent = [r for r in desk.model.requests if told(r, HELPER)]
        assert len(sent) == 2, desk.model.requests
        if len(decisions) == 1:
            # The lookup after the helper's answer does not make the step it was asked for done.
            rest = [(t, "pending") for t in APART[1:]]
            plan = (await plans_drawn(desk, thread))[-1]
            assert plan == [(f"{APART[0]}: not approved", "failed"), *rest], plan
        await desk.say(thread, "Is it sent?", "No.")
        for request in (*sent, *desk.model.requests):
            said = told(request, HELPER)
            assert HELPER_DECLINED in said and HELPED in said and REVIEWED not in said, (decisions, said)
            assert "Not needed" not in json.dumps(request), "the asking agent is told why"
            assert str(reviews[-1]["decidedBy"]) not in json.dumps(request), "the asking agent is told who reviewed it"
            assert_every_call_is_answered(request)


@pytest.mark.parametrize(
    ("error", "says"),
    [
        ({"code": "upstream_error", "status": 422}, "Why: Customer Hub refused it."),
        ({"code": "upstream_timeout", "status": None}, "it may have been made"),
        (GatewayRefused("Limit is 640.10", [], "gateway_refused"), "this attempt was refused before it was sent"),
        ({"code": "invalid_input", "status": 422}, "this attempt was refused before it was sent"),
        (GatewayRefused("Limit is 640.10", [], "write_in_progress"), "it may have been made"),
    ],
    ids=[
        "refused by the system",
        "no answer came back",
        "refused by the gateway",
        "input the gateway refused",
        "the same change is running",
    ],
)
async def test_a_change_that_did_not_go_through_is_told_so_in_the_next_message_and_can_be_asked_for_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, error: Json | GatewayRefused, says: str
) -> None:
    runs = LocalToolExecutor.execute

    async def refuses(*_: object, **__: object) -> None:
        assert isinstance(error, GatewayRefused)
        raise error

    async def fails(
        self: LocalToolExecutor, tool: str, arguments: Json, *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        if tool != ASKS_FOR_PROOF.name:
            return await runs(self, tool, arguments, key=key, approval_token=approval_token)
        if isinstance(error, GatewayRefused):
            gateway = cast(GatewayClient, SimpleNamespace(call=refuses))
            return await GatewayToolExecutor(gateway).execute(tool, arguments, key=key, approval_token=approval_token)
        return ToolOutcome(False, {"error": {**error, "message": "Limit is 640.10"}})

    monkeypatch.setattr(LocalToolExecutor, "execute", fails)
    thread, went_on, _ = await reviewed(desk, "approved")
    await desk.say(thread, "Did you ask for it?", "I did, and it did not go through.")
    [request] = desk.model.requests
    code = str(error.code if isinstance(error, GatewayRefused) else error["code"])
    assert code not in json.dumps([went_on, request]), "the model is told a code"
    assert calls_in(request) == [(ASKS_FOR_PROOF.name, dict(ASKS_FOR_PROOF.arguments))], calls_in(request)
    said = told(request, ASKS_FOR_PROOF.name)
    assert APPROVED in said and says in said and ("changed nothing" in said) == ("may have" not in said), said
    assert "640.10" not in json.dumps(request), "the other system's own words are sent"
    assert_every_call_is_answered(request)
    again = await desk.say(thread, "Ask once more", [ASKS_FOR_PROOF])
    assert [c["status"] for c in again["toolCalls"] if c["name"] == ASKS_FOR_PROOF.name] == ["waiting"], again


PAPERS = ("proof of address", "bank statement", "photo ID")
APART = ("Ask for proof of address", "Ask for the bank statement", "Tell the person")
TOGETHER = ("Ask for both papers", "Tell the person")
BETWEEN = (APART[0], "Look up the customer", *APART[1:])


def planned(*titles: str) -> ToolCall:
    steps: JsonList = [{"title": t, "status": "todo" if i else "doing"} for i, t in enumerate(titles)]
    return ToolCall("plan", {"title": "Ask for papers", "why": "A change.", "steps": steps})


async def plans_drawn(desk: Desk, thread: str) -> list[list[tuple[str, str]]]:
    """The plan of each message of the chat that draws one, as a reload reads it."""
    read: list[dict[str, Any]] = (await desk.client.get(f"/chat/threads/{thread}")).json()["data"]["messages"]
    parts = [p for m in read for p in cast(list[dict[str, Any]], m.get("parts") or []) if p["id"] == "wp_plan"]
    return [[(str(r["title"]), str(r["state"])) for r in cast(list[Json], p["data"])] for p in parts]


def fails_for(monkeypatch: pytest.MonkeyPatch, *documents: str) -> list[str]:
    """No answer comes back the first time each of these documents is asked for; returns those still to fail."""
    runs, left = LocalToolExecutor.execute, [*documents]

    async def execute(
        self: LocalToolExecutor, tool: str, arguments: Json, *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        if (asked := str(arguments.get("document"))) in left:
            left.remove(asked)
            return ToolOutcome(False, {"error": {"code": "UPSTREAM_TIMEOUT", "message": "No answer."}})
        return await runs(self, tool, arguments, key=key, approval_token=approval_token)

    monkeypatch.setattr(LocalToolExecutor, "execute", execute)
    return left


@pytest.mark.parametrize(
    ("titles", "ends"),
    [
        (APART, ("approved", "rejected")),
        (APART, ("rejected", "approved")),
        (APART, ("no answer", "approved")),
        (TOGETHER, ("approved", "rejected")),
        (APART, ("approved", "approved")),
        (TOGETHER, ("approved", "approved", "approved")),
        (TOGETHER, ("approved", "rejected", "approved")),
        (APART, ("rejected", "rejected")),
        (BETWEEN, ("approved", "approved")),
    ],
    ids=[
        "a step each, approved then declined",
        "a step each, declined then approved",
        "a step each, no answer then approved",
        "one step for both, approved then declined",
        "a step each, both ran",
        "one step for all, all three ran",
        "one step for all, the second of three declined",
        "a step each, both declined",
        "a lookup between two that ran",
    ],
)
async def test_a_plan_with_several_changes_is_not_drawn_once_every_one_is_decided(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, titles: tuple[str, ...], ends: tuple[str, ...]
) -> None:
    left = fails_for(monkeypatch, *(d for d, end in zip(PAPERS, ends, strict=False) if end == "no answer"))
    decisions = ["rejected" if end == "rejected" else "approved" for end in ends]
    asks = [ToolCall("request_document", {**ASKS_FOR_PROOF.arguments, "document": d}) for d in PAPERS[: len(decisions)]]
    thread = await desk.chat(BRANCH)
    at_once, later = (asks[:1], [[PRIYA], asks[1:]]) if titles == BETWEEN else (asks, [])
    await desk.say(thread, "Ask for them", [planned(*titles), *at_once])
    desk.model.then(*later, "Done.")
    rest = [(t, "pending") for t in titles[1:]]
    for decision in decisions[:-1]:
        await decide(desk.client, thread, decision, reason="Checked")
        waits = (await plans_drawn(desk, thread))[-1]
        assert waits[0][0].startswith(f"{titles[0]}: waiting for ") and waits[0][1] == "waiting", waits
        assert waits[1:] == rest, waits
    await decide(desk.client, thread, decisions[-1], reason="Checked")
    _, *between = await plans_drawn(desk, thread)
    by_card = [(f"{titles[0]}: see the card of each change", "pending"), *rest]
    assert not left and between == [by_card] * (len(decisions) - 1), between


@pytest.mark.parametrize(
    ("looks_up", "then", "drawn"),
    [
        ([], ("Thanks", "You are welcome."), None),
        ([[PRIYA]], ("Thanks", "You are welcome."), None),
        ([], ("Try again", [ASKS_FOR_PROOF]), ["done", "done", "done"]),
        ([], None, ["done", "pending"]),
    ],
    ids=["it failed", "it failed before a lookup", "it failed, then a new yes", "stopped once it ran"],
)
async def test_the_plan_of_one_change_says_what_became_of_it(
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    looks_up: list[Line],
    then: tuple[str, Line] | None,
    drawn: list[str] | None,
) -> None:
    fails_for(monkeypatch, *(PAPERS[:1] if then else ()))
    runs = LocalToolExecutor.execute

    async def stopped_after(
        self: LocalToolExecutor, tool: str, arguments: Json, *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        ran = await runs(self, tool, arguments, key=key, approval_token=approval_token)
        listed = (await desk.client.get(f"/v1/threads/{thread}/runs")).json()["data"]
        [going] = [r["runId"] for r in listed if r["status"] == "running"]
        stop = await desk.client.post(f"/v1/threads/{thread}/runs/{going}/cancel")
        assert stop.status_code == 200, stop.text
        return ran

    titles = TOGETHER if then else (APART[0], APART[2])
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Ask for proof of address", [planned(*titles), ASKS_FOR_PROOF])
    if then is None:
        monkeypatch.setattr(LocalToolExecutor, "execute", stopped_after)
    desk.model.then(*looks_up, "It did not go through.")
    await decide(desk.client, thread, "approved")
    before = await plans_drawn(desk, thread)
    if then is not None:
        assert before[-1][0] == (f"{titles[0]}: not finished", "failed"), before
        await desk.say(thread, *then)
    if then is not None and drawn is not None:
        desk.model.then("Done.")
        await decide(desk.client, thread, "approved")
    after = await plans_drawn(desk, thread)
    if drawn is None:
        assert after == before, "a reply about something else settles the failed step"
    else:
        assert [state for _, state in after[-1]] == drawn, after


async def test_a_long_chat_sends_its_newest_results_whole_and_still_names_every_call(desk: Desk) -> None:
    ids = [f"CUS-90{n}" for n in range(6)]
    desk.rt.catalog.datasets["customers"] = [{"customerId": i, "notes": f"{i} " + "n" * 3_500} for i in ids]
    thread = await desk.chat(BRANCH)
    for i in ids:
        await desk.say(thread, f"Look up {i}", [ToolCall("lookup_customer", {"query": i})], "Found.")
    await desk.say(thread, "Who was first?", "The first one.")
    [request] = desk.model.requests
    assert [given for _, given in calls_in(request)] == [{"query": i} for i in ids], calls_in(request)
    results = [json.dumps(r) for r in returned(request, every=True)]
    assert "n" * 3_500 in results[-1], results[-1]
    assert sum(len(r) for r in results) < 13_000, [len(r) for r in results]
    assert_every_call_is_answered(request)


async def test_a_masked_value_from_an_earlier_call_is_never_sent_to_a_system(desk: Desk) -> None:
    thread = await desk.chat(BRANCH)
    by_email = ToolCall("lookup_customer", {"query": "priya.n@example.com"})
    first = await desk.say(thread, "Look up priya.n@example.com", [by_email], "Priya has one open item.")
    assert first["toolCalls"][0]["input"] == {"query": "[email]"}, first["toolCalls"]
    copied = ToolCall("lookup_customer", {"query": "[email]"})
    mentions = ToolCall("lookup_customer", {"query": "CUS-4471, who wrote [email]"})
    second = await desk.say(thread, "Again, please", [copied], [mentions], "Here it is.")
    assert [c["status"] for c in second["toolCalls"]] == ["failed", "success"], second["toolCalls"]
    # What was stored stays hidden after the agent stops hiding, and nobody is asked to approve a change with a mark.
    desk.change(BRANCH, redact_pii=False)
    change = ToolCall("request_document", {"customerId": "[email]", "document": "proof of address", "reason": "Moved"})
    third = await desk.say(thread, "Ask that person for proof of address", [copied], [change], "I need the number.")
    assert {c["status"] for c in third["toolCalls"] if "[email]" in c["input"].values()} == {"failed"}, third


# What is found beside each question of a chat, and the base it is in.
BESIDE = (("kb_people", WIRES, "What is the wire limit?"), ("kb_eng", CARDS, "And a lost card?"))


async def looks_up_and_waits(desk: Desk, default: bool) -> tuple[str, str]:
    """A chat with a passage of each of two bases, then a reply that reads for the person, asks a helper and waits for a
    change to be approved: the chat, and the tool it read with. The team's default agent asks any agent of the team;
    the other was granted the one it asks."""
    if default:
        put = await desk.client.put("/chat/default-agent", json={"agentId": BRANCH})
        assert put.status_code == 200, put.text
    else:
        held = next(a for a in desk.rt.catalog.agents if a.id == BRANCH).tools
        desk.change(BRANCH, memory_enabled=True, tools=[*dict.fromkeys([*held, f"agent:{DISPUTE}"])])
    desk.change(BRANCH, limits=None)
    thread = await desk.chat(BRANCH)
    for base, found, asked in BESIDE:
        desk.change(BRANCH, default_kb_ids=[base])
        desk.kb.passages = [{**found, "kbId": base}]
        await desk.say(thread, asked, "It is on file [1].")
    desk.kb.passages = []
    desk.change(BRANCH, default_kb_ids=[base for base, _, _ in BESIDE])
    reads = ToolCall("my_human_tasks", {}) if default else ToolCall("search_memory", {"query": "address"})
    asks = ToolCall(HELPER, {"question": "Is the dispute open?"})
    await desk.say(thread, "Ask for proof of address", PLANS, [reads, asks], HELPED, [ASKS_FOR_PROOF])
    return thread, reads.name


@pytest.mark.parametrize("default", [False, True], ids=["an agent that remembers", "the team's default agent"])
async def test_a_reply_that_goes_on_after_a_review_works_from_the_knowledge_it_has_now(
    desk: Desk, default: bool
) -> None:
    for taken in (False, True):
        thread, read = await looks_up_and_waits(desk, default)
        paused = [*desk.model.requests[-1]]
        looked_up = told(paused, read)
        assert looked_up, paused
        for _, found, asked in BESIDE:
            assert str(found["text"]) in question(paused, asked), "there while the agent reads both"
        if taken:
            desk.change(BRANCH, default_kb_ids=["kb_eng"], memory_enabled=False)
        if taken and default:
            put = await desk.client.put("/chat/default-agent", json={"agentId": FRAUD})
            assert put.status_code == 200, put.text
        request = await approved(desk, thread)
        assert (told(request, read) == looked_up) is not taken, told(request, read)
        assert (looked_up in told(request, read)) is not taken, told(request, read)
        # The helper was the default agent's to ask as the default only; the other holds it by its own grant.
        assert (HELPED in told(request, HELPER)) is not (taken and default), told(request, HELPER)
        # Of the passages only those of the lost base go, and the question they stood beside stays.
        (_, wires, about_wires), (_, cards, about_cards) = BESIDE
        assert (str(wires["text"]) in json.dumps(request)) is not taken, question(request, about_wires)
        assert question(request, about_wires).endswith(about_wires), question(request, about_wires)
        assert str(cards["text"]) in question(request, about_cards), question(request, about_cards)


async def test_a_workflow_step_that_goes_on_after_a_review_works_from_current_knowledge(
    desk: Desk,
) -> None:
    held = next(a for a in desk.rt.catalog.agents if a.id == FRAUD)
    reads = {"default_kb_ids": ["kb_people"], "tools": ["search_knowledge", "request_document"]}
    step = {
        "id": "ask",
        "kind": "agent_turn",
        "config": {"agent": held.model_copy(update=reads).model_dump(mode="json")},
    }
    end = {"id": "done", "kind": "end", "config": {"status": "handled"}}
    graph = {"entry": "ask", "nodes": [step, end], "edges": [{"source": "ask", "target": "done"}]}
    made = await desk.client.post("/v1/graphs/proof_of_address/versions", json={"definition": graph})
    assert made.status_code == 201, made.text
    bases = desk.kb.seeded
    for taken in (False, True):
        desk.kb.seeded, desk.kb.passages = bases, [CARDS]
        thread = await desk.client.post("/v1/threads", json={"graph": "proof_of_address", "metadata": {}})
        waits = str(thread.json()["data"]["threadId"])
        desk.model.then(PLANS, [SEARCH], [ASKS_FOR_PROOF])
        email = {"sender": "priya@example.com", "subject": "I moved", "body": "What do you need from me?"}
        ran = await desk.client.post(f"/v1/threads/{waits}/runs/stream", json={"input": {"email": email}})
        assert ran.status_code == 200, ran.text
        if taken:
            desk.kb.seeded = [b for b in bases if b["id"] != "kb_people"]
        request = await approved(desk, waits)
        assert (str(WIRES["text"]) in told(request, SEARCH.name)) is not taken, told(request, SEARCH.name)
        assert (str(CARDS["text"]) in json.dumps(request)) is not taken, request
        assert str(email["body"]) in json.dumps(request), "the question the passages stood beside stays"


async def test_an_agent_the_conversation_comes_back_to_is_not_sent_the_other_agents_results(desk: Desk) -> None:
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    desk.change(BRANCH, loop=SpecLoop(kind="swarm"), handoffs=[DISPUTE], default_kb_ids=["kb_people"], limits=None)
    desk.change(DISPUTE, loop=SpecLoop(kind="swarm"), handoffs=[BRANCH])
    thread = await desk.chat(BRANCH)

    def hand(to: str) -> list[ToolCall]:
        return [ToolCall("hand_over", {"agentId": to, "message": "Please take this"})]

    await desk.say(thread, "What is the wire limit?", "It is on file [1].")
    desk.kb.passages = []
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) in json.dumps(desk.model.requests), "the passage is there before the handover"
    await desk.say(thread, "I dispute a charge", hand(DISPUTE), "Over to disputes.", [PRIYA], "I see one item.")
    await desk.say(thread, "Back to the branch", hand(BRANCH), "Over to the branch.", "Branch here.")
    last = await desk.say(thread, "What are your hours?", "Nine to five.")
    assert last["content"] == "Nine to five.", last
    sent = json.dumps(desk.model.requests)
    assert ON_RECORD not in sent and str(WIRES["text"]) not in sent, desk.model.requests
    # What it reads itself in a reply that waits is still its own once the change is approved.
    await desk.say(thread, "Ask for proof of address", PLANS, [PRIYA, ASKS_FOR_PROOF])
    assert ON_RECORD in told(await approved(desk, thread), PRIYA.name), desk.model.requests
    # A reply that waits in a chat no other agent took part in holds what earlier replies found. Once the chat's state
    # names another agent, it goes on without it. The state is written here: a reply that starts in a chat handed over
    # is not sent any of it to begin with.
    for handed in (False, True):
        desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
        waits = await desk.chat(BRANCH)
        await desk.say(waits, "What is the wire limit?", "It is on file [1].")
        desk.kb.passages = []
        await desk.say(waits, "Look up CUS-4471", [PRIYA], "Priya has one open item.")
        await desk.say(waits, "Ask for proof of address", PLANS, [ASKS_FOR_PROOF])
        if handed:
            _, graph = await resolve(desk.rt, waits)
            own = (await graph.aget_state(config(waits))).values["loop_states"]
            await graph.aupdate_state(config(waits), {"loop_states": {**own, DISPUTE: []}}, as_node="agent")
            await graph.ainvoke(None, config(waits))
        request = await approved(desk, waits)
        assert (ON_RECORD in told(request, PRIYA.name)) is not handed, told(request, PRIYA.name)
        beside = question(request, "What is the wire limit?")
        assert (str(WIRES["text"]) in beside) is not handed, beside


async def test_an_agent_goes_on_after_a_review_from_its_own_work(desk: Desk) -> None:
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    # Both agents hold the tool, so that is not what keeps the result from the first.
    desk.change(FRAUD, tools=["request_document"])
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "Hello", "Hello.")
    for agent in (BRANCH, FRAUD):
        moved = await desk.client.patch(f"/chat/threads/{thread}", json={"agentId": agent})
        assert moved.status_code == 200, moved.text
        if agent == BRANCH:
            desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
            await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")
            desk.kb.passages = []
            await desk.say(thread, "Ask for proof of address", [ASKS_FOR_PROOF])
            desk.model.then("It is sent.")
            await decide(desk.client, thread, "approved")
    await desk.say(thread, "What are your hours?", "Nine to five.")
    # Both read the base too, so only the change of agent keeps the passage from the first.
    sent = json.dumps(desk.model.requests)
    assert "sent to CUS-4471" not in sent and str(WIRES["text"]) not in sent, desk.model.requests
    went_on = (await desk.client.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-3]
    assert (went_on["content"], went_on["agentId"]) == ("It is sent.", BRANCH), went_on


async def test_each_agent_of_a_chat_answers_from_the_knowledge_it_holds_itself(desk: Desk) -> None:
    desk.change(FRAUD, default_kb_ids=["kb_people"], limits=None)
    desk.change(BRANCH, default_kb_ids=[], limits=None)
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")

    async def kept() -> Any:
        _, graph = await resolve(desk.rt, thread)
        return (await graph.aget_state(config(thread))).values.get("kb_ids")

    assert (await desk.client.patch(f"/chat/threads/{thread}", json={"agentId": BRANCH})).status_code == 200
    asked = await desk.say(thread, "Ask for proof of address", [ASKS_FOR_PROOF])
    assert (asked["content"] == KNOWLEDGE_WITHDRAWN, await kept()) == (False, None), asked["content"]
    assert str(WIRES["text"]) not in json.dumps(desk.model.requests), "an agent with no base searches none"
    desk.model.then("It is sent.")
    await decide(desk.client, thread, "approved")
    read = (await desk.client.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-1]
    assert (read["content"], read["agentId"]) == ("It is sent.", BRANCH), read
    # Back with the first agent, the base the chat was started with is searched again.
    assert (await desk.client.patch(f"/chat/threads/{thread}", json={"agentId": FRAUD})).status_code == 200
    await desk.say(thread, "And for a business?", "It is the same [1].")
    assert str(WIRES["text"]) in question(desk.model.requests[-1], "And for a business?"), desk.model.requests[-1]
    # A base taken away from that same agent is still told.
    desk.change(FRAUD, default_kb_ids=[])
    assert (await desk.say(thread, "And abroad?", "It is the same."))["content"] == KNOWLEDGE_WITHDRAWN


async def test_an_approved_change_is_made_when_an_instruction_cannot_be_filled_any_more(desk: Desk) -> None:
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Ask for proof of address", [ASKS_FOR_PROOF])
    own = Fragment(text="You help the branch.")
    desk.change(BRANCH, instructions=[own, Fragment(text="You are at {branch_name}.", stable=False)])
    desk.model.then("It is sent.")
    await decide(desk.client, thread, "approved")
    [request] = desk.model.requests
    assert "branch_name" not in system_text(request), system_text(request)
    assert returned(request), "the change was made and the model reads its result"
    reply = (await desk.client.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-1]
    made = [c["status"] for c in reply["toolCalls"] if c["name"] == "request_document"]
    assert (made[-1:], reply["content"]) == (["success"], "It is sent."), reply
