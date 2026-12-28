"""What a follow-up message sends the model of the calls earlier replies made, through the chat's own routes on the real
agent graph, by failure mode: the model is not told that it searched, so it denies it or searches again; what a tool
returned is sent among the instructions, where text from outside reads as the operator's; an answer from an earlier
search has no source to cite, so a base that withholds uncited answers replaces it; an old source number names another
passage of this turn; a result stays in the conversation after the agent lost the tool; a call that never ran, or one
answered by an earlier copy, is sent as a call with no result; every result of a long chat is sent whole; a masked
value is sent to a system as if it were real; an agent the conversation comes back to reads what another looked up."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, cast

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.testing import Answer, Reply, ToolCall, last_user_text, system_text
from ops_agents.activities.catalog import SpecLoop, ToolDefinition
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests import conftest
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

    def then(self, *lines: Line) -> None:
        self.queue[:] = lines
        self.requests.clear()

    def __call__(self, messages: Request, tools: list[Json]) -> Answer:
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

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/knowledge-bases/refs":
            data: Any = [{"id": "kb_people", "name": "People policies"}]
        else:
            data = {"passages": self.passages, "answers": self.answers}
        return httpx.Response(200, json={"success": True, "data": data})


@dataclass
class Desk:
    client: AsyncClient
    rt: Runtime
    kb: Kb
    model: Model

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
        # The registry's knowledge search, answered from a row of its own.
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
        yield Desk(client, rt, kb, model)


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
    await desk.say(thread, "Which word did you search for?", "I searched for wire.")
    [request] = desk.model.requests
    assert [(name, given["query"]) for name, given in calls_in(request)] == [("search_knowledge", "wire")], request
    assert str(WIRES["text"]) in json.dumps(returned(request, every=True)), request
    assert_every_call_is_answered(request)
    assert str(WIRES["text"]) not in system_text(request), "a tool's result is among the instructions"


async def test_an_answer_from_the_earlier_search_cites_it_beside_this_turns_own_passages(desk: Desk) -> None:
    desk.kb.answers = {"kb_people": WITHHOLDS}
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


async def test_an_old_source_number_with_no_passage_behind_it_is_taken_out(desk: Desk) -> None:
    desk.kb.passages = [{**WIRES, "kbId": "kb_people"}]
    thread = await desk.chat(FRAUD, "kb_people")
    await desk.say(thread, "What is the wire limit?", "It is $10,000 [1].")
    desk.kb.passages = [CARDS]
    await desk.say(thread, "And a lost card?", "Five days [1].")
    [request] = desk.model.requests
    assert earlier_reply(request, "It is $10,000") == "It is $10,000."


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
    await desk.say(thread, "What is the wire limit?", [SEARCH], "It is on file.")
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) in json.dumps(desk.model.requests), "the passage is there while the agent holds the base"
    desk.change(FRAUD, default_kb_ids=["kb_eng"])
    await desk.say(thread, "Anything else?", "No.")
    assert str(WIRES["text"]) not in json.dumps(desk.model.requests), desk.model.requests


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
    assert "rejected" in str(returned(request, every=True)[-1]), "the model is told the change was refused"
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


async def test_an_agent_the_conversation_comes_back_to_is_not_sent_the_other_agents_results(desk: Desk) -> None:
    desk.change(BRANCH, loop=SpecLoop(kind="swarm"), handoffs=[DISPUTE])
    desk.change(DISPUTE, loop=SpecLoop(kind="swarm"), handoffs=[BRANCH])
    thread = await desk.chat(BRANCH)

    def hand(to: str) -> list[ToolCall]:
        return [ToolCall("hand_over", {"agentId": to, "message": "Please take this"})]

    await desk.say(thread, "I dispute a charge", hand(DISPUTE), "Over to disputes.", [PRIYA], "I see one item.")
    await desk.say(thread, "Back to the branch", hand(BRANCH), "Over to the branch.", "Branch here.")
    last = await desk.say(thread, "What are your hours?", "Nine to five.")
    assert last["content"] == "Nine to five.", last
    assert ON_RECORD not in json.dumps(desk.model.requests), desk.model.requests
