"""What a run on an agent's thread takes: the message, the knowledge bases to search, the time zone and, on the shared
agent graph, the agent's id. An unlisted field is refused by name. The live version of an agent of the thread's team
answers each message, and a run that is recovered, or goes on after a wait, has the listed fields and its sender.
Callers carry real roles, and the key is a read and write key of the team, as platform-service introspects it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.testing import (
    Answer,
    Reply,
    ToolCall,
    last_user_text,
    system_text,
    tool_names,
    trailing_tool_results,
)
from ops_agents.activities.tool_directory import CatalogTools
from ops_agents.api.app import create_app
from ops_agents.api.auth import Principal
from ops_agents.api.deps import Runtime
from ops_agents.api.hitl_facade import check_thread_decider
from ops_agents.api.runs import config, graph_store, pending, resolve
from ops_agents.api.sweeper import recover
from ops_agents.graphs.agent_wrapper import AgentState
from ops_agents.store.base import metadata
from ops_agents.store.events import EventLog
from ops_engine.store import metadata as engine_metadata
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_service_kit.settings import Settings
from tests.api.test_action_roles import KEY, REVIEWER, introspect
from tests.api.test_ask_first_chat import _asks_first  # pyright: ignore[reportPrivateUsage]
from tests.api.test_team_default_agent import move
from tests.conftest import (
    SCRIPTED_PLAN,
    SEED,
    FakeGraphModels,
    fixture_knowledge,
    model_on,
    plan_first_refused,
    sse_events,
)
from tests.engine.test_lifecycle_rights import BUILDER, VIEWER, jwks

AGENT = "ag_branch"
VIEWER_EMAIL = "vera@harborpine.example"
# Listed as well as the message: the agent's own knowledge bases to search, and the time zone the date is told in.
OPTIONAL = {"kb_ids", "time_zone"}
# A field outside the list.
UNKNOWN = "priority"
# An agent whose change, request_document, asks the person first under `_asks_first`, and what is asked of it.
DESK = "ag_dispute"
HIDDEN = "123-45-6789"  # Personal data in the change, masked for whoever may not decide it.
ASK = "Ask for the document"


class Seen:
    """Answers with the marker in the instructions the turn was given, so a reply says which definition ran, and keeps
    what each call was told."""

    def __init__(self) -> None:
        self.told: list[str] = []

    def script(self, messages: list[Json], tools: list[Json]) -> Answer:
        self.told.append(system_text(messages))
        marks = [w for w in system_text(messages).split() if w.startswith("MARK-")]
        if refused := plan_first_refused(messages):
            return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN), *refused])
        if last_user_text(messages) == ASK and not trailing_tool_results(messages):
            change = {"customerId": "C-1042", "document": "proof of address", "reason": f"SSN {HIDDEN}"}
            return Reply(tool_calls=[ToolCall("request_document", change)])
        if "place_hold" in tool_names(tools) and not any(m.get("role") == "tool" for m in messages):
            return Reply(tool_calls=[ToolCall("place_hold", {"accountId": "8821-004417", "amount": 40})])
        return f"ran {marks[-1] if marks else 'published'}"


async def _introspect(key: str) -> dict[str, Any] | None:
    """The key with its id, which a thread it starts names as its starter."""
    found = await introspect(key)
    return found and {"apiKey": {"id": "key_k1", "target": None}, **found}


Stack = tuple[AsyncClient, Runtime, Seen]


@pytest.fixture
async def stack() -> AsyncIterator[Stack]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    seen = Seen()
    app = create_app(
        settings,
        model=model_on(seen.script),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        auth=Auth(
            Identity(audience="agents", jwks=jwks, introspect=_introspect, key_cache_s=0),
            ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
        ),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c, cast(Runtime, app.state.runtime), seen


async def _thread(c: AsyncClient, who: dict[str, str], graph: str) -> str:
    made = await c.post("/v1/threads", json={"graph": graph, "metadata": {}}, headers=who)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["threadId"])


async def _run(c: AsyncClient, who: dict[str, str], tid: str, given: dict[str, Any]) -> Any:
    return await c.post(f"/v1/threads/{tid}/runs/stream", json={"input": given}, headers=who)


def _principal(name: str, role: str) -> Principal:
    return Principal(
        name=name,
        email=f"{name}@harborpine.example",
        team_id="team_ops",
        tenant_id="local",
        team_ids=("team_ops",),
        role=role,
        roles={"team_ops": role},
    )


def _said(res: Any) -> str:
    """The reply a finished run streamed."""
    assert res.status_code == 200 and sse_events(res.text)[-1]["event"] == "end", res.text
    return "".join(str(e["data"]) for e in sse_events(res.text) if e["event"] == "text")


def _marked(rt: Runtime, mark: str) -> dict[str, Any]:
    """The live agent's definition with one more line of instructions, as a saved draft of it would read."""
    live = rt.catalog.agent(AGENT)
    assert live is not None
    definition = live.model_dump(mode="json")
    definition["instructions"] = [*definition["instructions"], {"text": mark, "stable": True}]
    return definition


@pytest.mark.parametrize(
    ("graph", "who", "own"),
    [
        (f"agent:{AGENT}", VIEWER, {"message": "Hello"}),
        (f"agent:{AGENT}", KEY, {"message": "Hello"}),
        ("agent_wrapper", BUILDER, {"agent_id": AGENT, "message": "Hello"}),
    ],
    ids=["a viewer on the agent's thread", "a key on the agent's thread", "a builder on the shared agent graph"],
)
async def test_a_run_takes_only_the_listed_fields(
    stack: Stack, graph: str, who: dict[str, str], own: dict[str, Any]
) -> None:
    c, _, seen = stack
    plain = await _thread(c, who, graph)
    assert _said(await _run(c, who, plain, own)) == "ran published"
    chosen: dict[str, Any] = {**own, "kb_ids": [], "time_zone": "America/Toronto"}
    assert _said(await _run(c, who, await _thread(c, who, graph), chosen)) == "ran published"
    calls = len(seen.told)
    unlisted = sorted({*AgentState.__annotations__, UNKNOWN} - set(own) - OPTIONAL)
    answers = {f: await _run(c, who, plain, {**own, f: None}) for f in unlisted}
    codes = {f: (a.status_code, a.json().get("error", {}).get("details", {}).get("fields")) for f, a in answers.items()}
    assert codes == {f: (422, [f]) for f in unlisted}
    unusable: list[tuple[str, Any]] = [("kb_ids", None), ("kb_ids", "kb_people"), ("message", None), ("message", " ")]
    values = [await _run(c, who, plain, {**own, f: v}) for f, v in unusable]
    assert [a.status_code for a in values] == [422] * len(unusable), unusable
    assert [a.json()["error"]["details"]["fields"] for a in values] == [[f] for f, _ in unusable]
    assert len(seen.told) == calls, "a refused run makes no model call"


async def test_the_live_version_answers_each_message_of_a_thread(stack: Stack) -> None:
    c, rt, _ = stack
    tid = await _thread(c, VIEWER, f"agent:{AGENT}")
    assert (await _run(c, VIEWER, tid, {"message": "Hello"})).status_code == 200
    # The thread's state as an earlier run left it, written where a run keeps it.
    _, graph = await resolve(rt, tid)
    await graph.aupdate_state(config(tid), {"test_agent": _marked(rt, "MARK-EARLIER")}, as_node="agent")
    held = await graph.aget_state(config(tid))
    assert held.values.get("test_agent") and not held.next, (list(held.values), held.next)
    assert _said(await _run(c, VIEWER, tid, {"message": "Hello again"})) == "ran published"


async def test_an_agent_of_the_threads_team_answers_its_runs(stack: Stack) -> None:
    c, rt, seen = stack
    theirs = rt.catalog.agent("ag_fraud")
    assert theirs is not None
    words = theirs.instructions[0].text
    await move(rt, "ag_fraud", "team_fraud")
    # Named in the input of a run on the shared agent graph.
    given = {"agent_id": "ag_fraud", "message": "Hello"}
    named = await _run(c, BUILDER, await _thread(c, BUILDER, "agent_wrapper"), given)
    assert named.status_code in (403, 404), named.text[:300]
    # Left in the state of a thread of this team's own agent, as a hand-over leaves the agent it handed to.
    tid = await _thread(c, VIEWER, f"agent:{AGENT}")
    assert (await _run(c, VIEWER, tid, {"message": "Hello"})).status_code == 200
    _, graph = await resolve(rt, tid)
    await graph.aupdate_state(config(tid), {"active_agent": "ag_fraud"}, as_node="agent")
    held = await graph.aget_state(config(tid))
    assert held.values.get("active_agent") == "ag_fraud" and not held.next, (held.values.get("active_agent"), held.next)
    assert (await _run(c, VIEWER, tid, {"message": "Hello again"})).status_code == 200
    assert not [t for t in seen.told if words in t], "the thread's own agent answers"


@pytest.mark.parametrize("saved", [False, True], ids=["before its first checkpoint", "after its first checkpoint"])
async def test_a_recovered_run_goes_on_with_the_listed_fields_and_its_sender(stack: Stack, *, saved: bool) -> None:
    c, rt, _ = stack
    tid = await _thread(c, VIEWER, f"agent:{AGENT}")
    stored = {"message": "Hello", "test_agent": _marked(rt, "MARK-STORED"), "requested_by": "james@harborpine.example"}
    if saved:
        _, graph = await resolve(rt, tid)
        await graph.ainvoke(stored, config(tid), interrupt_before=["agent"])
        assert (await graph.aget_state(config(tid))).next == ("agent",)
    store = graph_store(rt)
    assert await store.start_run("run_died", tid, "input", now_iso(), {"input": stored})
    assert await recover(rt, tid, "run_died") is not None
    _, graph = await resolve(rt, tid)
    values = (await graph.aget_state(config(tid))).values
    assert (values["reply"], values["requested_by"]) == ("ran published", VIEWER_EMAIL), values


async def test_a_paused_run_goes_on_with_the_live_version_and_asks_its_sender(stack: Stack) -> None:
    c, rt, _ = stack
    tid = await _thread(c, VIEWER, f"agent:{AGENT}")
    row, graph = await resolve(rt, tid)
    named = "james@harborpine.example"
    stored = {**_marked(rt, "MARK-STORED"), "tools": ["place_hold"]}
    await graph.ainvoke({"message": "Hello", "test_agent": stored, "requested_by": named}, config(tid))
    waiting = pending(await graph.aget_state(config(tid)))
    assert len(waiting) == 1, waiting
    # A step the person who asked answers alone, as an app that asks before changes makes it.
    step: Json = {**cast(Json, waiting[0]["payload"]), "ask_first": True}
    sender, other = _principal("vera", "viewer"), _principal("james", "builder")
    await check_thread_decider(rt, sender, row, step, [])
    with pytest.raises(Forbidden):
        await check_thread_decider(rt, other, row, step, [])
    decided = await c.post(f"/reviews/{tid}/decision", json={"decision": "rejected", "reason": "No"}, headers=REVIEWER)
    assert decided.status_code == 200, decided.text
    values = (await graph.aget_state(config(tid))).values
    assert (values["reply"], values["requested_by"]) == ("ran published", VIEWER_EMAIL), values["reply"]


async def test_a_repeated_decision_is_answered_for_who_made_it_after_the_next_message(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, _, _ = stack
    monkeypatch.setattr(CatalogTools, "operations", _asks_first)
    tid = await _thread(c, VIEWER, f"agent:{DESK}")
    asked = await _run(c, VIEWER, tid, {"message": ASK})
    assert any(e["event"] == "interrupt" and e["data"]["payload"].get("ask_first") for e in sse_events(asked.text))
    decision = f"/reviews/{tid}/decision"
    first = await c.post(decision, json={"decision": "approved"}, headers=VIEWER)
    assert first.status_code == 200, first.text
    assert _said(await _run(c, BUILDER, tid, {"message": "Hello"})) == "ran published"
    again = await c.post(decision, json={"decision": "approved"}, headers=VIEWER)
    assert again.status_code == 200, again.text
    other = await c.post(decision, json={"decision": "approved"}, headers=BUILDER)
    assert (other.status_code, other.json()["error"]["code"]) == (403, "not_the_asker"), other.text


async def test_a_waiting_change_no_person_asked_for_is_a_reviewers(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt, _ = stack
    monkeypatch.setattr(CatalogTools, "operations", _asks_first)
    tid = await _thread(c, KEY, f"agent:{DESK}")
    row, graph = await resolve(rt, tid)
    # A key's run as an earlier version left it: its step names a person.
    await graph.ainvoke({"message": ASK, "requested_by": VIEWER_EMAIL}, config(tid))
    waiting = pending(await graph.aget_state(config(tid)))
    step = cast(Json, waiting[0]["payload"])
    assert step["ask_first"] and step["requested_by"] == VIEWER_EMAIL, step
    store = graph_store(rt)
    assert await store.start_run("run_waiting", tid, "input", now_iso(), {})
    frame: Json = {"event": "interrupt", "data": waiting[0]}
    await store.finish_run("run_waiting", "interrupted", [frame], now_iso())
    await EventLog(store.engine).append(
        thread_id=tid, team_id=str(row["team_id"]), run_id="run_waiting", type_="waiting", data=waiting[0]
    )
    reads = [f"/v1/threads/{tid}/state", f"/v1/threads/{tid}/runs/run_waiting/events?follow=false"]
    reads.append("/v1/events?follow=false")
    seen = {read: [(await c.get(read, headers=who)).text for who in (VIEWER, REVIEWER)] for read in reads}
    # A run id sent again is answered with the frames kept of that run.
    again = {"input": {"message": ASK}, "runId": "run_waiting"}
    stream = f"/v1/threads/{tid}/runs/stream"
    seen["a repeated run"] = [(await c.post(stream, json=again, headers=who)).text for who in (VIEWER, REVIEWER)]
    for read, (viewers, reviewers) in seen.items():
        assert "request_document" in viewers and HIDDEN not in viewers and HIDDEN in reviewers, read
    decision = f"/reviews/{tid}/decision"
    refused = await c.post(decision, json={"decision": "approved"}, headers=VIEWER)
    assert refused.status_code == 403, refused.text
    decided = await c.post(decision, json={"decision": "approved"}, headers=REVIEWER)
    assert decided.status_code == 200, decided.text
    assert not (await graph.aget_state(config(tid))).next, "the run goes on to its end"
