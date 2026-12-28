"""What a follow-up message sends the model of the calls earlier replies made, through the chat's own routes on the
real agent graph, by failure mode: the model is not told that it searched, so it denies it or searches again; what a
tool returned is sent among the instructions, where text from outside reads as the operator's; an answer from an
earlier search has no source to cite, so a base that withholds uncited answers replaces it, also when it only says what
was looked up; passages found beside a question, with no search call, are gone from the next message, so the model
takes back its own answer, also for a person who is not told which bases a chat searches; an old source number names
another passage of this turn, or earlier passages take every number this turn's search needs; an attached file is sent
a second time as a passage of a base; a passage cut short reads as all the answer had; a search stored without its
bases is sent after the agent lost them; an approved change is sent twice, once as still waiting; a result stays in the
conversation after the agent lost the tool; a call that never ran, or one answered by an earlier copy, is sent as a
call with no result; every result of a long chat is sent whole; a masked value is sent to a system as if it were real;
an agent the conversation comes back to, or one a mention moves it to, reads what another looked up; a reply that goes
on after a review is written under other instructions than the one that paused, or an instruction that cannot be filled
any more drops the approved change; the model is not told that a person approved a change, or that a declined one was
not made, so it says otherwise, or it is told so of a call nobody reviewed."""

from __future__ import annotations

import json
import re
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

from ops_agent_kernel.context import PLATFORM_RULES
from ops_agent_kernel.testing import Answer, Reply, ToolCall, last_user_text, system_text
from ops_agents.activities.catalog import Fragment, SpecLoop, ToolDefinition
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.store.base import metadata
from ops_agents.store.events import thread_events
from ops_engine.store import metadata as engine_metadata
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_action_roles import ADMIN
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
PRIYA = ToolCall("lookup_customer", {"query": "CUS-4471"})
ASKS_FOR_PROOF = ToolCall(
    "request_document", {"customerId": "CUS-4471", "document": "proof of address", "reason": "Moved"}
)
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
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    # A base that lets an answer stand without a source: the reply is not written again to add one.
    desk.model.corrected = "I searched for wire [1]."
    second = await desk.say(thread, "Which word did you search for?", "I searched for wire.")
    assert second["content"] == "I searched for wire.", second["content"]
    [request] = desk.model.requests
    assert [(name, given["query"]) for name, given in calls_in(request)] == [("search_knowledge", "wire")], request
    assert str(WIRES["text"]) in json.dumps(returned(request, every=True)), request
    assert_every_call_is_answered(request)
    assert str(WIRES["text"]) not in system_text(request), "a tool's result is among the instructions"


async def test_an_answer_from_the_earlier_search_cites_it_beside_this_turns_own_passages(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    # Too long to be sent whole again: what is kept of it can still be cited.
    more = [{**CARDS, "itemId": f"itm_{n}", "text": f"Rule {n}. " + "x" * 1_500} for n in range(4)]
    desk.rt.catalog.datasets["policies"] = cast(Any, [{"topic": "wire limits", "passages": [WIRES, *more]}])
    thread = await desk.chat(FRAUD, "kb_people")
    first = await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    assert [c["documentId"] for c in first["citations"]] == ["itm_wire"], first
    desk.kb.passages = [CARDS]

    def from_the_earlier_search(request: Request) -> str:
        numbers = re.findall(r'"n": (\d+)', json.dumps(returned(request, every=True)))
        return f"As I said, $10,000 a day [{numbers[0]}]." if numbers else "I did not search for anything."

    second = await desk.say(thread, "And per day?", from_the_earlier_search)
    assert second["content"] == "As I said, $10,000 a day [2].", second["content"]
    assert [(c["n"], c["documentId"]) for c in second["citations"]] == [(2, "itm_wire")], second["citations"]
    [request] = desk.model.requests
    assert earlier_reply(request, "It is $10,000") == "It is $10,000 [2].", "[1] is the card policy in this turn"


async def test_an_answer_that_says_what_was_looked_up_names_its_source_and_is_kept(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    desk.model.corrected = "I searched for wire [1]."
    second = await desk.say(thread, "Which word did you search for?", "I searched for wire.")
    assert second["content"] == "I searched for wire [1].", second["content"]
    assert [c["documentId"] for c in second["citations"]] == ["itm_wire"], second["citations"]


async def test_a_follow_up_fact_with_no_source_is_still_withheld(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is $10,000 [1].")
    desk.model.corrected = "For a business it is $50,000 a day."
    second = await desk.say(thread, "And for a business?", "For a business it is $50,000.")
    assert second["content"] == MESSAGE, second["content"]


@pytest.mark.parametrize("found", ["by a call", "beside the question"])
async def test_a_search_after_a_long_one_is_still_numbered_so_it_can_be_cited(desk: Desk, found: str) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    tiny = [{"text": f"p{n}", "itemId": f"i{n}"} for n in range(99)]
    thread = await desk.chat(FRAUD, "kb_people")
    if found == "by a call":
        desk.rt.catalog.datasets["policies"] = cast(Any, [{"topic": "every rule", "passages": tiny}])
        await desk.say(thread, "List every rule", [ToolCall("search_knowledge", {"query": "every rule"})], "Here [1].")
    else:
        rest: Json = {"title": "", "section": "", "version": "", "kbId": "kb_people"}
        desk.kb.passages = [{**rest, **p} for p in tiny]
        listed = await desk.say(thread, "List every rule", "Here " + "".join(f"[{n}]" for n in range(1, 100)) + ".")
        assert len(listed["citations"]) == 99, listed["citations"]
        desk.kb.passages = []
    desk.rt.catalog.datasets["policies"] = cast(Any, [{"topic": "wire limits", "passages": [WIRES]}])

    def from_the_new_search(request: Request) -> str:
        [wires] = [p for r in returned(request) for p in cast(list[Json], cast(Json, r)["passages"])]
        return f"It is $10,000 [{wires['n']}]."

    second = await desk.say(thread, "What is the wire limit?", [SEARCH], from_the_new_search)
    assert [c["documentId"] for c in second["citations"]] == ["itm_wire"], second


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


async def test_a_long_passage_sent_again_says_that_the_earlier_answer_was_written_from_all_of_it(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
    whole = f"{WIRES['text']} {'Limits reset at midnight. ' * 20}They cover all accounts together."
    desk.kb.passages = [{**WIRES, "text": whole, "kbId": "kb_people"}]
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", "It is $10,000 over all accounts together [1].")
    desk.kb.passages = []
    await desk.say(thread, "What did you look up?", "The wire limit [1].")
    [request] = desk.model.requests
    earlier = question(request, "What is the wire")
    assert str(WIRES["text"]) in earlier and whole not in earlier, earlier
    assert "shortened here; the earlier answer was written from the whole passage" in earlier, earlier
    assert "take back an earlier answer because the rest is not shown" in system_text(request), system_text(request)


async def test_an_attached_file_is_sent_once_and_not_as_a_passage_of_a_base(desk: Desk) -> None:
    text = "The lease ends on 30 June."

    async def read(*_: object, **__: object) -> SimpleNamespace:
        page: Json = {"documentId": "file_lease", "title": "lease.pdf", "section": "Page 1", "text": text, "page": 1}
        file = SimpleNamespace(file_id="file_lease", name="lease.pdf", unread=None)
        return SimpleNamespace(files=[file], passages=[page], notes=[])

    desk.rt.chat_attachments = cast(Any, SimpleNamespace(read=read))
    thread = await desk.chat(FRAUD, "kb_people")
    desk.model.then("It ends on 30 June [1].")
    body = {"content": "When does it end?", "attachments": [{"fileId": "file_lease", "name": "lease.pdf", "size": 9}]}
    sent = await desk.client.post(f"/chat/threads/{thread}/messages", json=body)
    assert sent.status_code == 200, sent.text
    second = await desk.say(thread, "Are you sure?", "Yes, 30 June [1].")
    [request] = desk.model.requests
    assert json.dumps(request).count(text) == 1, request
    assert [c["fileId"] for c in second["citations"]] == ["file_lease"], second["citations"]


async def test_a_passage_is_not_sent_once_the_agent_lost_the_base_it_came_from(desk: Desk) -> None:
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    thread = await desk.chat(FRAUD)
    await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")
    desk.kb.passages = [{**CARDS, "itemId": WIRES["itemId"]}]
    desk.change(FRAUD, default_kb_ids=["kb_eng"])
    await desk.say(thread, "And a lost card?", "Five days [1].")
    [request] = desk.model.requests
    assert str(WIRES["text"]) not in json.dumps(request), request
    assert earlier_reply(request, "It is $10,000") == "It is $10,000.", "its number names another passage here"


async def test_a_person_not_told_the_bases_still_gets_an_agent_that_knows_what_it_found(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Model(conftest.scripted)
    monkeypatch.setattr(conftest, "scripted", model)
    c, _ = stack
    lena = person("lena", "team_ops", "chat_user")
    made = await c.post("/v1/chat/threads", json={"agentId": FRAUD, "kbIds": []}, headers=lena)
    sent = f"/v1/chat/threads/{made.json()['data']['id']}/messages"
    ask = "What is the daily wire limit for a personal account?"
    model.then("It is on file [1].")
    first = sse_events((await c.post(sent, json={"content": ask}, headers=lena)).text)
    [found] = [e["citations"][0]["snippet"] for e in first if e.get("type") == "citations"]
    model.then("I looked it up.")
    second = await c.post(sent, json={"content": "What did you look up?"}, headers=lena)
    [request] = model.requests
    assert found in question(request, ask), request
    assert "kb_people" not in second.text, "the reply names a base to a person who may not read knowledge"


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
    model.then([SEARCH], "It is $10,000 [1].")
    stream = await c.post(
        f"/v1/chat/threads/{thread}/messages", json={"content": "What is the wire limit?"}, headers=lena
    )
    run = (await c.get(f"/v1/threads/{thread}/runs", headers=lena)).json()["data"][-1]["runId"]
    shown = {"the reply as it streams": stream}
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
    model.then("The wire limit.")
    await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": "What was it?"}, headers=lena)
    [request] = model.requests
    assert str(WIRES["text"]) in json.dumps(returned(request, every=True)), request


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


async def test_a_result_is_not_sent_once_the_agent_lost_the_tool(desk: Desk) -> None:
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Look up CUS-4471", [PRIYA], "Priya has one open item.")
    await desk.say(thread, "Anything else?", "No.")
    assert ON_RECORD in json.dumps(desk.model.requests), "the record is there while the agent holds the tool"
    desk.change(BRANCH, tools=["request_document"])
    await desk.say(thread, "Anything else?", "No.")
    assert ON_RECORD not in json.dumps(desk.model.requests), desk.model.requests


async def test_a_search_is_not_sent_once_the_agent_lost_the_base_it_ran_on(desk: Desk) -> None:
    thread = await desk.chat(FRAUD)
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is on file [1].")
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) in json.dumps(desk.model.requests), "the passage is there while the agent holds the base"
    desk.change(FRAUD, default_kb_ids=["kb_eng"])
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) not in json.dumps(desk.model.requests), desk.model.requests


@pytest.mark.parametrize("stored", [{"query": "wire"}, {"query": "wire", "allTeamKnowledgeBases": True}])
async def test_a_search_stored_without_its_bases_is_not_sent_to_an_agent_held_to_its_own(
    desk: Desk, stored: Json
) -> None:
    """Such a search ran on every base of the team, or was stored before a search named its bases."""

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
    desk.kb.passages = [{**WIRES, "text": f"{WIRES['text']} {'Limits reset at midnight. ' * 20}", "kbId": "kb_people"}]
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
    assert "shortened here" in question(went_on, "What is the wire"), went_on
    assert "the person did not send it" in system_text(went_on), system_text(went_on)
    assert "take back an earlier answer because the rest is not shown" in system_text(went_on), system_text(went_on)
    await desk.say(thread, "Is it sent?", "Yes.")
    [request] = desk.model.requests
    assert [name for name, _ in calls_in(request)] == [asks.name], calls_in(request)
    assert "sent to CUS-4471" in str(returned(request, every=True)), returned(request, every=True)
    assert_every_call_is_answered(request)


async def test_only_calls_that_ran_are_sent_again_each_once_and_with_its_result(desk: Desk) -> None:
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
    assert [name for name, _ in calls_in(request)] == [PRIYA.name, asks.name], calls_in(request)
    assert_every_call_is_answered(request)


REVIEWED = "A person reviewed this call"
APPROVED = f"{REVIEWED} and approved it"
DECLINED = f"{REVIEWED} and declined it, so it was not made"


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


async def reviewed(desk: Desk, decision: str, reason: str | None = None) -> tuple[str, Request, str]:
    """A change that waits and is decided: the chat, what the reply that goes on is sent, and who decided."""
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Ask for proof of address", [ASKS_FOR_PROOF])
    desk.model.then("Done.")
    review = await decide(desk.client, thread, decision, reason=reason)
    [went_on] = desk.model.requests
    return thread, [*went_on], str(review["decidedBy"])


async def test_an_approved_change_is_told_as_approved_by_a_person_then_and_in_the_next_message(desk: Desk) -> None:
    thread, went_on, reviewer = await reviewed(desk, "approved")
    await desk.say(thread, "Is it sent?", "Yes.")
    [after] = desk.model.requests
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


async def test_a_call_that_needed_no_approval_is_not_told_as_reviewed(desk: Desk) -> None:
    thread = await desk.chat(BRANCH)
    await desk.say(thread, "Look up CUS-4471", [PRIYA], "Priya has one open item.")
    same_turn = [*desk.model.requests[-1]]
    await desk.say(thread, "Anything else?", "No.")
    [after] = desk.model.requests
    for request in (same_turn, after):
        assert ON_RECORD in told(request, PRIYA.name), told(request, PRIYA.name)
        assert REVIEWED not in json.dumps(request), request


async def test_a_stored_change_whose_wait_is_not_found_is_sent_with_no_word_of_a_review(desk: Desk) -> None:
    """Such a reply was stored before the call that goes on kept the id of the one that waited."""

    def as_stored(data: object) -> object:
        if isinstance(data, list):
            return [as_stored(d) for d in cast(list[object], data)]
        if not isinstance(data, dict):
            return data
        kept = {k: as_stored(v) for k, v in cast(Json, data).items()}
        waits = kept.get("status") in ("gated", "waiting") or kept.get("output") == {"status": "awaiting_approval"}
        return {**kept, "id": f"old_{kept['id']}"} if waits and "id" in kept else kept

    thread, _, _ = await reviewed(desk, "approved")
    async with desk.engine.begin() as c:
        for row in (await c.execute(sa.select(thread_events).where(thread_events.c.thread_id == thread))).all():
            await c.execute(
                sa.update(thread_events).where(thread_events.c.id == row.id).values(data=as_stored(row.data))
            )
    await desk.say(thread, "Is it sent?", "Yes.")
    [request] = desk.model.requests
    said = told(request, ASKS_FOR_PROOF.name)
    assert "sent to CUS-4471" in said and REVIEWED not in said, said
    assert_every_call_is_answered(request)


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


async def test_after_a_mention_the_agent_is_not_sent_what_was_looked_up_before_it(desk: Desk) -> None:
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")
    await desk.say(thread, "Search for it", [SEARCH], "It is on file [1].")
    desk.kb.passages = []
    # Both agents hold the search and the base, so neither is what keeps the results from the second.
    for agent in (BRANCH, FRAUD):
        moved = await desk.client.patch(f"/chat/threads/{thread}", json={"agentId": agent})
        assert moved.status_code == 200, moved.text
        await desk.say(thread, "What are your hours?", "Nine to five.")
        assert str(WIRES["text"]) not in json.dumps(desk.model.requests), (agent, desk.model.requests)
    # What the agent looks up after the switch is its own again.
    await desk.say(thread, "Search for it", [SEARCH], "It is on file [1].")
    await desk.say(thread, "Which was it?", "The wire limit.")
    assert str(WIRES["text"]) in json.dumps(desk.model.requests), desk.model.requests


async def test_an_agent_is_not_sent_what_another_agent_did_after_a_review(desk: Desk) -> None:
    desk.change(BRANCH, default_kb_ids=["kb_people"], limits=None)
    # Both agents hold the tool, so that is not what keeps the result from the first.
    desk.change(FRAUD, tools=["request_document"])
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "Hello", "Hello.")
    for agent in (BRANCH, FRAUD):
        moved = await desk.client.patch(f"/chat/threads/{thread}", json={"agentId": agent})
        assert moved.status_code == 200, moved.text
        if agent == BRANCH:
            await desk.say(thread, "Ask for proof of address", [ASKS_FOR_PROOF])
            desk.model.then("It is sent.")
            await decide(desk.client, thread, "approved")
    await desk.say(thread, "What are your hours?", "Nine to five.")
    assert "sent to CUS-4471" not in json.dumps(desk.model.requests), desk.model.requests
    went_on = (await desk.client.get(f"/chat/threads/{thread}")).json()["data"]["messages"][-3]
    assert (went_on["content"], went_on["agentId"]) == ("It is sent.", BRANCH), went_on


async def test_a_reply_that_goes_on_after_a_review_has_the_instructions_it_paused_with(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = Model(conftest.scripted)
    monkeypatch.setattr(conftest, "scripted", model)
    c, rt = stack
    own, added = Fragment(text="You help the branch."), Fragment(text="Answer in two sentences.", stable=False)
    at = next(i for i, a in enumerate(rt.catalog.agents) if a.id == BRANCH)
    branch = rt.catalog.agents[at]
    held = {"instructions": [own, added], "tools": [*branch.tools, "workflow:dispute_email"]}
    rt.catalog.agents[at] = branch.model_copy(update=held)
    # The person may not run the workflow; the admin who approves their change may.
    lena = person("lena", "team_ops", "chat_user")
    made = await c.post("/v1/chat/threads", json={"agentId": BRANCH, "kbIds": []}, headers=lena)
    thread = made.json()["data"]["id"]
    model.then([ASKS_FOR_PROOF])
    ask = {"content": "Ask for proof of address"}
    await c.post(f"/v1/chat/threads/{thread}/messages", json=ask, headers=lena)
    paused = system_text(model.requests[-1])
    model.then("It is sent.")
    decided = await c.post(f"/reviews/{thread}/decision", json={"decision": "approved"}, headers=ADMIN)
    assert decided.status_code == 200, decided.text
    [request] = model.requests
    first = "\n\n".join([own.text, PLATFORM_RULES, added.text])
    assert paused.startswith(first) and "Dispute email: the person in this chat may not run it" in paused, paused
    assert system_text(request).startswith(first), system_text(request)
    assert "Dispute email: the person in this chat may not run it" in system_text(request), system_text(request)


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
