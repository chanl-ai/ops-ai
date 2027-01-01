"""Knowledge refused and no-answer, by failure mode: a stack with no kb-service answering
from somewhere else and looking healthy, a knowledge-free agent unusable without a kb-service, every reply that
found no passage drawn as the not-found note (a plain or tool answer included), a knowledge search that fails
through the tool gateway (the turn says the knowledge service is unavailable and the trace shows the failed step),
a search knowledge refused (never said to be an outage, its reason never shown, and one refused for access
read as finding nothing, not kept for the rest of the chat, and logged), a search the turn itself refuses
(never said to be the knowledge service's failure), a greeting answered with the not-found message, and a question
beside a greeting that goes out unsearched."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.kernel import KNOWLEDGE_REFUSED, KNOWLEDGE_UNAVAILABLE
from ops_agent_kernel.testing import Reply, ToolCall
from ops_agent_kernel.types import BaseAnswer, KnowledgeFound
from ops_agents.activities.catalog import AgentDefinition
from ops_agents.api.agent_registry import registry, spec_from_seed
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.store.base import metadata
from ops_agents.store.outbox import WITHHELD, agents_outbox
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_contracts.knowledge_answer import NOTHING_ANSWERS
from ops_engine.store import metadata as engine_metadata
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.contract import response_checker
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_action_roles import ADMIN, introspect
from tests.conftest import SEED, FakeGraphModels, scripted, scripted_model, sse_events, started
from tests.engine.test_lifecycle_rights import jwks
from tests.knowledge_fixture import FixtureKnowledge


@pytest.fixture
async def no_kb() -> AsyncIterator[tuple[AsyncClient, Any]]:
    """agents-service with no kb-service configured and no stand-in injected."""
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        settings, model=scripted_model(), engine=engine, checkpointer=InMemorySaver(), graph_models=FakeGraphModels()
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", event_hooks={"response": [response_checker(app)]}
        ) as client,
    ):
        yield client, app.state.runtime


async def say(client: AsyncClient, thread_id: str, content: str) -> list[dict[str, Any]]:
    r = await client.post(
        f"/chat/threads/{thread_id}/messages", json={"content": content}, headers={"Accept": "text/event-stream"}
    )
    assert r.status_code == 200, r.text
    return sse_events(r.text)


async def test_without_a_kb_service_knowledge_is_refused_as_unavailable(no_kb: tuple[AsyncClient, Any]) -> None:
    client, _ = no_kb
    named = await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]})
    assert named.status_code == 503 and named.json()["error"]["code"] == "knowledge_unavailable", named.text
    granted = await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": []})
    assert granted.status_code == 503, "an agent that holds knowledge bases needs the knowledge service"


async def test_a_knowledge_free_agent_works_without_a_kb_service(no_kb: tuple[AsyncClient, Any]) -> None:
    client, rt = no_kb
    plain = AgentDefinition.model_validate(
        {**rt.catalog.agent("ag_branch").model_dump(), "id": "ag_plain", "default_kb_ids": []}
    )
    # Served only with a registry row in the caller's tenant, as a published agent is.
    with tenant_scope(LOCAL_TENANT):
        spec = spec_from_seed(plain, rt.settings.model_alias)
        await registry(rt).create(spec, by="seed", team_id="team_ops", agent_id="ag_plain", published=True)
    rt.catalog.put_agent(plain)
    created = await client.post("/chat/threads", json={"agentId": "ag_plain", "kbIds": []})
    assert created.status_code == 201, created.text
    events = await say(client, created.json()["data"]["id"], "Hello there")
    assert events[-1]["type"] == "done" and not events[-1]["message"].get("noAnswer"), events[-1]


async def test_no_answer_only_when_the_conversation_asked_for_knowledge(client: AsyncClient) -> None:
    """`client` carries the fixture knowledge. A thread that names no knowledge base and gets a plain reply is not a
    no-answer; a thread that names one and asks what none of it covers is."""
    plain = (await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": []})).json()["data"]
    events = await say(client, plain["id"], "Hello there")
    assert events[-1]["message"].get("noAnswer") is not True, events[-1]
    stored = (await client.get(f"/chat/threads/{plain['id']}")).json()["data"]["messages"][-1]
    assert stored.get("noAnswer") is not True
    asked = (await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]})).json()["data"]
    events = await say(client, asked["id"], "What is on the staff canteen menu today?")
    assert events[-1]["message"].get("noAnswer") is True, events[-1]


# What tools-service answers for a knowledge search when kb-service does not answer it (ops_tools/knowledge_tools.py).
SEARCH_DOWN = "The knowledge bases cannot be reached: ServiceUnreachable."
SEARCH_KNOWLEDGE_TOOL: dict[str, Any] = {
    "name": "search_knowledge",
    "description": "Search the team's knowledge bases",
    "access": "read",
    "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    "requiresApproval": False,
    "moduleId": "mod_knowledge",
    "moduleName": "Knowledge bases",
}
# The scripted model searches knowledge with these words when it is offered the tool; none of them is in a passage.
SEARCH = 'call search_knowledge {"query": "staff canteen menu"}'


class Tools:
    """tools-service as agents-service reaches it, the one thing faked in these cases: it lists knowledge search as a
    tool and fails every call to it, and keeps the calls it was sent."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.answer: dict[str, Any] = {"ok": False, "output": {"error": SEARCH_DOWN}}

    def handler(self, request: httpx.Request) -> httpx.Response:
        route = (request.method, request.url.path)
        if route == ("GET", "/v1/grantable-operations"):
            return httpx.Response(200, json={"success": True, "data": [SEARCH_KNOWLEDGE_TOOL]})
        if route == ("POST", "/v1/calls"):
            self.calls.append(json.loads(request.content)["tool"])
            return httpx.Response(200, json={"success": True, "data": self.answer})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "No route."}})


@pytest.fixture
async def desk() -> AsyncIterator[tuple[AsyncClient, Tools, Runtime]]:
    """agents-service in process, reached by a signed-in admin, with the tool gateway above and the stock kb-service
    stand-in (it finds no passage for the words in SEARCH)."""
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes),
    )
    tools = Tools()
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    async with started(engine, settings, FakeGraphModels(), gateway=gateway, auth=auth) as (app, client):
        yield client, tools, app.state.runtime


async def new_chat(client: AsyncClient, agent: str) -> str:
    made = await client.post("/chat/threads", json={"agentId": agent, "kbIds": []}, headers=ADMIN)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["id"])


async def search_turn(
    client: AsyncClient, agent: str, thread: str | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One chat turn of `agent` whose model searches knowledge, in a new chat or in `thread`: its reply, and the tool
    steps its trace shows to the person who reads the conversation (chat.view)."""
    thread = thread or await new_chat(client, agent)
    sent = await client.post(
        f"/chat/threads/{thread}/messages", json={"content": SEARCH}, headers={**ADMIN, "Accept": "text/event-stream"}
    )
    assert sent.status_code == 200, sent.text
    reply = (await client.get(f"/chat/threads/{thread}", headers=ADMIN)).json()["data"]["messages"][-1]
    trace = await client.get(f"/v1/threads/{thread}/runs/{reply['runId']}/trace?kind=tool", headers=ADMIN)
    assert trace.status_code == 200, trace.text
    return reply, trace.json()["data"]["steps"]


async def test_a_knowledge_search_that_fails_says_the_service_is_unavailable_and_the_trace_shows_the_failed_step(
    desk: tuple[AsyncClient, Tools, Runtime],
) -> None:
    client, tools, _ = desk
    reply, steps = await search_turn(client, "ag_fraud")
    assert tools.calls == ["search_knowledge"], "the search never reached the gateway"
    assert KNOWLEDGE_UNAVAILABLE in reply["content"], reply
    searched = [s for s in steps if s["tool"] == "search_knowledge"]
    assert [s["status"] for s in searched] == ["error"], steps
    assert searched[0]["output"], "the failed step shows no error"


# A reason that names what the person may not know of.
REASON = "This agent is not given the knowledge base Board minutes."


@pytest.mark.parametrize(
    ("status", "code", "line"),
    [
        (503, "unavailable", KNOWLEDGE_UNAVAILABLE),
        (418, "never_seen", KNOWLEDGE_UNAVAILABLE),
        (422, "invalid_input", KNOWLEDGE_REFUSED),
    ],
)
async def test_a_refused_search_is_not_said_to_be_an_outage_and_its_reason_is_kept_from_the_person(
    desk: tuple[AsyncClient, Tools, Runtime], status: int, code: str, line: str
) -> None:
    client, tools, _ = desk
    tools.answer = {"ok": False, "output": {"error": {"code": code, "status": status, "message": REASON}}}
    reply, steps = await search_turn(client, "ag_fraud")
    assert line in reply["content"], reply
    if line == KNOWLEDGE_REFUSED:
        assert REASON not in json.dumps([reply, steps]), (reply, steps)


@pytest.mark.parametrize(("status", "code"), [(403, "forbidden"), (404, "not_found")])
async def test_a_search_refused_for_access_reads_as_one_that_found_nothing(
    desk: tuple[AsyncClient, Tools, Runtime], status: int, code: str
) -> None:
    client, tools, _ = desk
    tools.answer = {"ok": True, "output": {"passages": [], "note": NOTHING_ANSWERS}}
    empty, empty_steps = await search_turn(client, "ag_fraud")
    tools.answer = {"ok": False, "output": {"error": {"code": code, "status": status, "message": REASON}}}
    refused, refused_steps = await search_turn(client, "ag_fraud")
    assert refused["content"] == empty["content"], (refused, empty)
    assert refused.get("noAnswer") == empty.get("noAnswer")
    assert [(s["status"], s["output"]) for s in refused_steps] == [(s["status"], s["output"]) for s in empty_steps]


async def test_a_search_refused_for_access_is_sent_again_when_the_chat_asks_again(
    desk: tuple[AsyncClient, Tools, Runtime], caplog: pytest.LogCaptureFixture
) -> None:
    """Once access is back, the same question in the same chat is searched again. The refusal is logged as a warning
    with its status, since the reply does not show it, and without the reason, which may name a base."""
    client, tools, _ = desk
    thread = await new_chat(client, "ag_fraud")
    tools.answer = {"ok": False, "output": {"error": {"code": "forbidden", "status": 403, "message": REASON}}}
    with caplog.at_level(logging.WARNING):
        await search_turn(client, "ag_fraud", thread)
    said = [r.getMessage() for r in caplog.records if "knowledge_search_refused" in r.getMessage()]
    assert len(said) == 1 and "403" in said[0] and "Board minutes" not in caplog.text, caplog.text
    caplog.clear()
    tools.answer = {"ok": False, "output": {"error": {"code": "not_found", "status": 404, "message": REASON}}}
    with caplog.at_level(logging.WARNING):
        await search_turn(client, "ag_fraud", thread)
    assert "knowledge_search_refused" not in caplog.text, caplog.text
    passage = {"text": "Soup.", "title": "Canteen", "itemId": "itm_1", "knowledgeBase": "Staff"}
    tools.answer = {"ok": True, "output": {"passages": [passage]}}
    _, steps = await search_turn(client, "ag_fraud", thread)
    assert tools.calls == ["search_knowledge"] * 3, "the refused search was answered from what the chat kept"
    assert "Soup." in json.dumps(steps), steps


async def test_a_search_the_turn_itself_refuses_is_never_said_to_be_the_knowledge_services_failure(
    desk: tuple[AsyncClient, Tools, Runtime],
) -> None:
    """An agent that holds the search tool and no knowledge base: the turn has nothing to search, and the kernel
    refuses the call before it reaches the gateway."""
    client, tools, rt = desk
    branch = rt.catalog.agent("ag_branch")
    assert branch is not None
    held = {"id": "ag_bare", "tools": ["search_knowledge"], "default_kb_ids": []}
    bare = AgentDefinition.model_validate({**branch.model_dump(), **held})
    with tenant_scope(LOCAL_TENANT):
        spec = spec_from_seed(bare, rt.settings.model_alias)
        await registry(rt).create(spec, by="seed", team_id="team_ops", agent_id="ag_bare", published=True)
    rt.catalog.put_agent(bare)
    reply, steps = await search_turn(client, "ag_bare")
    assert tools.calls == [], "the refusal was meant to be the turn's own"
    assert [s["status"] for s in steps if s["tool"] == "search_knowledge"] == ["error"], steps
    assert KNOWLEDGE_UNAVAILABLE not in reply["content"], reply


DOWN = {"lane": "meaning", "reason": "embedding_unavailable: provider_unavailable"}
NO_KEY = {"lane": "meaning", "reason": "embedding_unavailable: provider_key_missing"}
WITHHOLDS = {"kb_people": {"shape": "answer_with_citations", "withholdUncited": True, "noAnswerMessage": "Not found."}}


def searched(*skipped: dict[str, str]) -> dict[str, Any]:
    lanes = {"skippedLanes": [*skipped]} if skipped else {}
    return {"ok": True, "output": {"passages": [], "answers": WITHHOLDS, **lanes}}


FAILED: dict[str, Any] = {"ok": False, "output": {"error": SEARCH_DOWN}}
# The two bases ag_fraud holds; a search that names none is one of both.
BOTH: list[str] = []
PEOPLE, ENG = ["kb_people"], ["kb_eng"]


@pytest.mark.parametrize(
    ("answers", "events"),
    [
        ([(BOTH, searched())], 1),
        ([(BOTH, searched(DOWN))], 0),
        ([(BOTH, FAILED)], 0),
        ([(BOTH, searched(NO_KEY))], 1),
        ([(BOTH, FAILED), (BOTH, searched())], 1),
        ([(BOTH, searched()), (BOTH, searched(DOWN))], 0),
        ([(PEOPLE, FAILED), (ENG, searched())], 0),
        ([(BOTH, FAILED), (ENG, searched()), (PEOPLE, searched())], 1),
    ],
    ids=[
        "whole",
        "ran_in_part",
        "not_reached",
        "a_part_an_admin_must_set_up",
        "whole_on_the_retry",
        "in_part_last",
        "whole_in_another_base_only",
        "whole_on_the_retry_of_each_base",
    ],
)
async def test_only_a_tool_search_that_finished_sends_its_question_as_unanswered(
    desk: tuple[AsyncClient, Tools, Runtime],
    monkeypatch: pytest.MonkeyPatch,
    answers: list[tuple[list[str], dict[str, Any]]],
    events: int,
) -> None:
    client, tools, rt = desk
    left = list(answers)

    def searches_again(messages: list[Any], offered: list[Any]) -> Any:
        """The scripted model, which searches once for each answer the gateway has left."""
        if not left or not offered:
            return scripted(messages, offered)
        bases, tools.answer = left.pop(0)
        asked: dict[str, Any] = {"query": f"staff canteen menu {len(left)}", "collections": bases}
        return Reply(tool_calls=[ToolCall("search_knowledge", asked)])

    monkeypatch.setattr(conftest, "scripted", searches_again)
    reply, _ = await search_turn(client, "ag_fraud")
    assert tools.calls == ["search_knowledge"] * len(answers), tools.calls
    assert reply["noAnswer"] is True, reply
    sent = sa.select(sa.func.count()).where(agents_outbox.c.name == WITHHELD)
    async with rt.db.connect() as c:
        assert (await c.execute(sent)).scalar_one() == events


RULE = BaseAnswer(shape="answer_with_citations", withhold_uncited=True, no_answer_message="Not found.")


async def told(
    desk: tuple[AsyncClient, Tools, Runtime], monkeypatch: pytest.MonkeyPatch, *turns: tuple[str, Any]
) -> tuple[dict[str, Any], list[str], int]:
    """A chat that names a base which withholds uncited answers and finds nothing. `turns`: what the person says and
    what the model answers it with, a text or calls. The last reply, the searches it sent out, and the questions the
    bases were told nobody could answer because of it."""
    client, _, rt = desk
    asked: list[str] = []
    answers: list[Any] = []

    async def search(_: FixtureKnowledge, query: str, kb_ids: list[str]) -> KnowledgeFound:
        asked.append(query)
        return KnowledgeFound([], dict.fromkeys(kb_ids, RULE))

    def model(messages: list[Any], offered: list[Any]) -> Any:
        return answers.pop(0) if offered and answers else scripted(messages, offered)

    async def unanswered() -> int:
        sent = sa.select(sa.func.count()).where(agents_outbox.c.name == WITHHELD)
        async with rt.db.connect() as c:
            return (await c.execute(sent)).scalar_one()

    monkeypatch.setattr(FixtureKnowledge, "search", search)
    monkeypatch.setattr(conftest, "scripted", model)
    made = await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]}, headers=ADMIN)
    thread, before = made.json()["data"]["id"], 0
    for said, answer in turns:
        asked.clear()
        answers[:] = [answer]
        before = await unanswered()
        sent = await client.post(
            f"/chat/threads/{thread}/messages",
            json={"content": said},
            headers={**ADMIN, "Accept": "text/event-stream"},
        )
        assert sent.status_code == 200, sent.text
    reply = (await client.get(f"/chat/threads/{thread}", headers=ADMIN)).json()["data"]["messages"][-1]
    return reply, asked, await unanswered() - before


WELCOME = "You're welcome, have a good day."


@pytest.mark.parametrize("said", ["Hi", "Merci !", "Thanks a lot, bye 👋"])
async def test_a_greeting_keeps_its_reply_and_is_not_searched(
    desk: tuple[AsyncClient, Tools, Runtime], monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    reply, asked, unanswered = await told(desk, monkeypatch, (said, WELCOME))
    assert (reply["content"], reply.get("noAnswer") is True) == (WELCOME, False), reply
    assert (asked, unanswered) == ([], 0)


@pytest.mark.parametrize(
    ("before", "said"),
    [
        ([], "Hi, what is the wire fee?"),
        ([], "Thanks, and for seniors?"),
        ([], "Seniors"),
        ([("Is the canteen open?", "Which site do you mean?")], "Thanks"),
    ],
    ids=["question_after_hi", "question_after_thanks", "one_word", "after_a_question"],
)
async def test_a_message_that_says_more_than_a_greeting_is_searched(
    desk: tuple[AsyncClient, Tools, Runtime],
    monkeypatch: pytest.MonkeyPatch,
    before: list[tuple[str, Any]],
    said: str,
) -> None:
    reply, asked, unanswered = await told(desk, monkeypatch, *before, (said, WELCOME))
    assert (reply["content"], reply["noAnswer"]) == (RULE.no_answer_message, True), reply
    assert len(asked) == 1 and asked[0].endswith(said), asked
    assert unanswered == 1


async def test_a_greeting_whose_agent_searches_is_held_to_the_bases_rule(
    desk: tuple[AsyncClient, Tools, Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, tools, _ = desk
    tools.answer = searched()
    call = Reply(tool_calls=[ToolCall("search_knowledge", {"query": "staff canteen menu"})])
    reply, _, unanswered = await told(desk, monkeypatch, ("Hi", call))
    assert tools.calls == ["search_knowledge"]
    assert (reply["content"], reply["noAnswer"], unanswered) == ("Not found.", True, 1), reply
