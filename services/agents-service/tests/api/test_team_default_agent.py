"""A team's default agent, its specialists and the @mention handover, by failure mode: someone other than a
team admin changes the default; a chat starts on no default, a default that is not live or another team's agent; the
default agent asks a specialist the person may not chat with, or reaches it by naming the tool; a specialist runs
without the person, or asks another agent; a handover to an agent the person may not chat with or one not live; Back
returns to the wrong agent, or a reload loses who answered. Tokens carry roles as platform-service mints them."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, NamedTuple, cast

import pytest
from httpx import ASGITransport, AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agents.api.agent_calls import AgentCalls
from ops_agents.api.app import create_app
from ops_agents.api.auth import Principal
from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from ops_agents.api.ops_tools import ops_assistant_id
from ops_agents.api.run_person import person_of_thread
from ops_agents.api.runs import config, pending, resolve
from ops_agents.graphs.common import Asker
from ops_agents.store.agent_registry import registry_agents
from ops_agents.store.base import metadata
from ops_agents.store.events import EventLog
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_agents.store.workflow_registry import registry_workflows
from ops_contracts import chain
from ops_engine.store import metadata as engine_metadata
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity import Principal as Caller
from ops_metering import Budget
from ops_service_kit.settings import Settings
from ops_store.isolation import scope
from tests.api.test_action_roles import ADMIN, OUTSIDER, REVIEWER, VIEWER, introspect
from tests.conftest import SEED, FakeGraphModels, empty_engine, fixture_knowledge, scripted_model, sse_events
from tests.engine.test_lifecycle_rights import TENANT, jwks, person
from tests.model_gateway import through_gateway
from tests.saves import save_agent

URL = "/v1/chat/default-agent"
EMAIL: dict[str, Any] = {"sender": "a@b.example", "subject": "Dispute", "body": "I did not make this payment."}
Stack = tuple[AsyncClient, Runtime]


@pytest.fixture
async def stack() -> AsyncIterator[Stack]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes),
    )
    app = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        auth=auth,
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c, cast(Runtime, app.state.runtime)


@pytest.fixture
async def budget_stack(database_url: str) -> AsyncIterator[Stack]:
    """`stack` with its model calls through the model gateway, which holds the chain's budget."""
    settings = Settings(database_url=database_url, seed_dir=SEED)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes),
    )
    async with (
        empty_engine(database_url) as engine,
        through_gateway(engine, FakeGraphModels(), checked=True, auth=auth) as g,
    ):
        yield g.client, g.runtime


def live(rt: Runtime, agent_id: str) -> Asker:
    """The agent as a turn on its published version runs it."""
    a = rt.catalog.agent(agent_id)
    assert a is not None, agent_id
    return Asker.of(a.id, a.version, list(a.tools))


async def move(rt: Runtime, agent_id: str, team: str) -> None:
    """Gives a seeded agent to another team, as a builder of that team would own it."""
    async with rt.db.begin() as c:
        await c.execute(registry_agents.update().where(registry_agents.c.id == agent_id).values(team_id=team))


def viewer() -> Principal:
    return Principal(
        name="vera",
        email="vera@harborpine.example",
        team_id="team_ops",
        tenant_id=TENANT,
        team_ids=("team_ops",),
        role="viewer",
        roles={"team_ops": "viewer"},
    )


async def start(c: AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    r = await c.post("/v1/chat/threads", json={"kbIds": []}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def say(c: AsyncClient, thread: str, text: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    r = await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": text}, headers=headers)
    assert r.status_code == 200, r.text
    return sse_events(r.text)


async def test_only_a_team_admin_sets_the_default(stack: Stack) -> None:
    c, _ = stack
    assert (await c.get(URL, headers=VIEWER)).json()["data"]["agentId"] is None, "no default until one is set"
    # The default is team.manage, an admin's: a builder holds chat.manage (D59) yet is refused like a reviewer and a
    # viewer, and is not offered the control.
    builder = person("jo", "team_ops", "builder")
    refused = [await c.put(URL, json={"agentId": "ag_branch"}, headers=h) for h in (builder, REVIEWER, VIEWER)]
    assert [r.status_code for r in refused] == [403, 403, 403], [r.text for r in refused]
    assert (await c.get(URL, headers=builder)).json()["data"].get("canChange") is False
    saved = await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    assert (await c.get(URL, headers=VIEWER)).json()["data"] == {
        "agentId": "ag_branch",
        "agentName": "Branch Concierge",
        "canChange": False,
    }
    assert (await c.get(URL, headers=ADMIN)).json()["data"]["canChange"] is True, "the console offers it to admins only"


async def test_a_chat_without_an_agent_starts_only_on_a_live_default_of_the_team(stack: Stack) -> None:
    c, rt = stack
    # A team that has set no default gets its own Ops Assistant on the first chat, rather than a refusal.
    assert (await start(c, VIEWER))["agentId"] == ops_assistant_id(LOCAL_TENANT, "team_ops")
    assert (await c.get(URL, headers=VIEWER)).json()["data"]["agentId"] == ops_assistant_id(LOCAL_TENANT, "team_ops")
    # An id the tenant does not hold reads as another tenant's would: not found.
    gone = await c.put(URL, json={"agentId": "ag_missing"}, headers=ADMIN)
    assert gone.status_code == 404 and gone.json()["error"]["code"] == "not_found", gone.text
    await move(rt, "ag_fraud", "team_fraud")
    other = await c.put(URL, json={"agentId": "ag_fraud"}, headers=ADMIN)
    assert other.status_code == 422 and other.json()["error"]["code"] == "other_team_agent", other.text
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    assert (await start(c, VIEWER))["agentId"] == "ag_branch"


async def test_the_default_asks_only_specialists_the_person_may_chat_with_and_as_that_person(stack: Stack) -> None:
    c, rt = stack
    await move(rt, "ag_fraud", "team_fraud")  # a viewer of team_ops may not chat with it
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    events = await say(c, thread, 'call agent__ag_dispute {"question": "Can I dispute a card charge?"}', VIEWER)
    ended = [e["call"] for e in events if e.get("type") == "tool_end"]
    assert [(t["name"], t["output"]["status"]) for t in ended] == [("agent__ag_dispute", "answered")], ended
    # The person reads the helper being asked, then answering, named as the agents list names it.
    asked = [(e["agentId"], e["status"], bool(e.get("summary"))) for e in events if e.get("type") == "agent_asked"]
    assert asked == [("ag_dispute", "started", False), ("ag_dispute", "finished", True)], asked
    assert rt.graph_store is not None
    children = [
        t
        for t in [r.model_dump() for r in await rt.graph_store.thread_rows("agent_wrapper")]
        if cast(dict[str, Any], t["meta"] or {}).get("calledBy")
    ]
    assert [(t["meta"]["agentId"], t["meta"]["calledBy"], t["meta"]["startedFor"]) for t in children] == [
        ("ag_dispute", "ag_branch", "vera@harborpine.example")
    ], "the specialist ran its own turn, for the person"
    calls_ = AgentCalls(rt)
    with tenant_scope(TENANT):
        with acting_for(viewer()):
            offered = {g.name for g in await calls_.offers_in(live(rt, "ag_branch"), thread)}
            assert "agent__ag_dispute" in offered and "agent__ag_fraud" not in offered, offered
            named = await calls_.run(
                asker=live(rt, "ag_branch"),
                agent="ag_fraud",
                arguments={"question": "x"},
                key="k-fraud",
                parent_thread_id=thread,
                parent_run_id=None,
            )
            assert not named.ok and named.output["code"] == "specialist_not_offered", named.output
            assert await calls_.offers_in(live(rt, "ag_branch"), children[0]["id"]) == [], (
                "a specialist asks no other agent"
            )
            assert await calls_.offers_in(live(rt, "ag_dispute"), thread) == [], (
                "only the team default asks specialists"
            )
        nobody = await calls_.run(
            asker=live(rt, "ag_branch"),
            agent="ag_dispute",
            arguments={"question": "x"},
            key="k-none",
            parent_thread_id=thread,
            parent_run_id=None,
        )
        assert not nobody.ok and nobody.output["code"] == "specialist_not_offered", "no person, no specialist"


ASK_DISPUTE = 'call agent__ag_dispute {"question": "Can I dispute a card charge?"}'


async def called(rt: Runtime) -> list[str]:
    """The specialists that ran a turn of their own, by the agent that asked."""
    assert rt.graph_store is not None
    metas = [t.meta_object() for t in await rt.graph_store.thread_rows("agent_wrapper")]
    return [f"{m['calledBy']}>{m['agentId']}" for m in metas if m.get("calledBy")]


async def grant(c: AsyncClient, holder: str, asked: str) -> None:
    """Publishes `holder` holding `agent:<asked>`, as a builder grants one agent another."""
    held: list[str] = (await c.get(f"/v1/agents/{holder}", headers=ADMIN)).json()["data"]["toolIds"]
    saved = await save_agent(c, holder, {"toolIds": [*held, f"agent:{asked}"]}, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    body = {"version": saved.json()["data"]["version"], "note": "go"}
    live = await c.post(f"/v1/agents/{holder}/publish-requests", json=body, headers=ADMIN)
    assert live.status_code == 201 and live.json()["data"]["status"] == "approved", live.text


async def grant_dispute(c: AsyncClient) -> None:
    await grant(c, "ag_branch", "ag_dispute")


def ask(agent: str, question: str) -> str:
    """What makes the scripted model ask `agent` the question, which may itself ask another agent."""
    return f"call agent__{agent} {json.dumps({'question': question})}"


async def test_an_agent_already_on_the_chain_is_not_asked_again(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    c, rt = stack
    # Chains two calls deep, so an asked agent may ask on, and two agents granted each other.
    monkeypatch.setattr(chain, "MAX_DEPTH", 2)
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    await grant(c, "ag_dispute", "ag_branch")
    await grant(c, "ag_dispute", "ag_fraud")
    thread = (await start(c, VIEWER))["id"]
    # The asked agent asks one not on the chain, which answers: nothing but the path refuses the call back below.
    await say(c, thread, ask("ag_dispute", ask("ag_fraud", "Is this card blocked?")), VIEWER)
    assert await called(rt) == ["ag_branch>ag_dispute", "ag_dispute>ag_fraud"]
    # The asked agent told to ask the one that asked it: not offered, so it is not called.
    await say(c, thread, ask("ag_dispute", ask("ag_branch", "And you?")), VIEWER)
    assert sorted(await called(rt)) == ["ag_branch>ag_dispute", "ag_branch>ag_dispute", "ag_dispute>ag_fraud"]
    assert rt.graph_store is not None
    threads = [
        (str(t["id"]), cast(dict[str, Any], t["meta"] or {}))
        for t in [r.model_dump() for r in await rt.graph_store.thread_rows("agent_wrapper")]
    ]
    deepest = next(m for _, m in threads if m.get("calledBy") == "ag_dispute")["chain"]
    assert ([s.split("@")[0] for s in deepest["path"]], deepest["depth"], deepest["rootThreadId"]) == (
        ["ag_branch", "ag_dispute", "ag_fraud"],
        2,
        thread,
    ), deepest
    # A model that names the tool it was not offered is refused by the same rule, and told why.
    second = next(tid for tid, m in threads if m.get("calledBy") == "ag_branch")
    with tenant_scope(TENANT), acting_for(viewer()):
        looped = await AgentCalls(rt).run(
            asker=live(rt, "ag_dispute"),
            agent="ag_branch",
            arguments={"question": "x"},
            key="k-loop",
            parent_thread_id=second,
            parent_run_id=None,
        )
    assert not looped.ok and looped.output["code"] == "agent_on_path", looped.output


async def test_an_asked_agent_asks_no_one_at_the_default_depth(stack: Stack) -> None:
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    # Granted, in the person's team and not on the path: only the chain's depth keeps the asked agent from asking it.
    await grant(c, "ag_dispute", "ag_fraud")
    thread = (await start(c, VIEWER))["id"]
    await say(c, thread, ask("ag_dispute", ask("ag_fraud", "Is this card blocked?")), VIEWER)
    assert await called(rt) == ["ag_branch>ag_dispute"], "a chain went deeper than one call"
    assert rt.graph_store is not None
    (asked,) = [r.id for r in await rt.graph_store.thread_rows("agent_wrapper") if r.meta_object().get("calledBy")]
    with tenant_scope(TENANT), acting_for(viewer()):
        deeper = await AgentCalls(rt).run(
            asker=live(rt, "ag_dispute"),
            agent="ag_fraud",
            arguments={"question": "x"},
            key="k-deep",
            parent_thread_id=asked,
            parent_run_id=None,
        )
    assert not deeper.ok and deeper.output["code"] == "chain_too_deep", deeper.output


async def test_a_guarded_agent_asked_at_the_cap_makes_no_model_call_for_its_guardrail_check(
    budget_stack: Stack,
) -> None:
    c, rt = budget_stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    rule = {"name": "No investment advice", "topics": ["investment advice"], "message": "I can't advise on that."}
    made = await c.post("/v1/guardrails", json=rule, headers=ADMIN)
    assert made.status_code == 201, made.text
    gid = made.json()["data"]["id"]
    live = await c.post(f"/v1/guardrails/{gid}/publish-requests", json={"version": 1}, headers=ADMIN)
    assert live.status_code == 201, live.text
    pins = {"guardrails": [{"id": gid, "version": 1}]}
    saved = await save_agent(c, "ag_dispute", pins, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    body = {"version": saved.json()["data"]["version"], "note": "go"}
    assert (await c.post("/v1/agents/ag_dispute/publish-requests", json=body, headers=ADMIN)).status_code == 201
    thread = (await start(c, VIEWER))["id"]
    assert rt.usage is not None
    with tenant_scope(TENANT):
        await rt.usage.set_budget(thread, Budget(max_calls=1))
    events = await say(c, thread, ASK_DISPUTE, VIEWER)
    (asked,) = [e["call"]["output"] for e in events if e.get("type") == "tool_end"]
    with tenant_scope(TENANT):
        spent = (await rt.usage.totals(asked["threadId"])).calls
    # Its first model call is the check of the question against its guardrail, which is not streamed: refused at the
    # cap like any other, and the turn ends for the budget, not as a guardrail outage.
    assert (asked["status"], asked.get("code"), spent) == ("budget_reached", "chain_budget_reached", 0), asked


async def test_an_asked_agents_chain_is_the_same_after_an_approval_pause(budget_stack: Stack) -> None:
    c, rt = budget_stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    events = await say(c, thread, ask("ag_fraud", "Place a 24-hour hold on wire W-88213"), VIEWER)
    (asked,) = [e["call"]["output"] for e in events if e.get("type") == "tool_end"]
    assert asked["status"] == "awaiting_approval", asked
    # The asking turn pauses on the helper's review; its interrupt names the helper's thread.
    _, graph = await resolve(rt, thread)
    (waiting,) = pending(await graph.aget_state(config(thread)))
    asked = {"threadId": cast(dict[str, Any], waiting["payload"])["nested"]["threadId"]}
    assert rt.graph_store is not None and rt.usage is not None
    with tenant_scope(TENANT):
        before = await rt.graph_store.thread_row(asked["threadId"])
        spent = (await rt.usage.totals(thread)).calls
    assert before is not None
    decision = {"decision": "rejected", "reason": "Not this wire."}
    ran = await c.post(f"/reviews/{asked['threadId']}/decision", json=decision, headers=REVIEWER)
    assert ran.status_code == 200, ran.text
    with tenant_scope(TENANT):
        after = await rt.graph_store.thread_row(asked["threadId"])
        chain = cast(dict[str, Any], after.meta_object()["chain"]) if after is not None else {}
        assert chain == before.meta_object()["chain"] and chain["rootThreadId"] == thread, chain
        # The resumed turn's model call is spent from the conversation the chain started on.
        assert (await rt.usage.totals(thread)).calls > spent
        with acting_for(viewer()):
            assert await AgentCalls(rt).offers_in(live(rt, "ag_fraud"), asked["threadId"]) == []


async def test_a_run_with_no_person_reaches_only_its_own_teams_agents_and_workflows(stack: Stack) -> None:
    c, rt = stack

    async def scheduled(key: str, asked: str) -> str:
        """A scheduled run of Branch Concierge told to ask `asked`; its thread."""
        body = {"key": key, "message": ask(asked, "Anything held?")}
        made = await c.post("/v1/agents/ag_branch/jobs", json=body, headers=ADMIN)
        assert made.status_code == 201, made.text
        return str(made.json()["data"]["threadId"])

    # The team's default agent, which a person's chat lets ask every specialist: a run with no person does not.
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    await grant(c, "ag_branch", "ag_dispute")
    await scheduled("nightly", "ag_dispute")
    await scheduled("monthly", "ag_fraud")  # in its own team, and never granted to it
    await grant(c, "ag_branch", "ag_fraud")
    await move(rt, "ag_fraud", "team_fraud")
    job = {"threadId": await scheduled("weekly", "ag_fraud")}  # granted, and now another team's
    # A scheduled run acts as its agent: it asks the agent it was granted in its own team, and no other.
    assert await called(rt) == ["ag_branch>ag_dispute"]
    assert rt.graph_store is not None
    rows = [r.model_dump() for r in await rt.graph_store.thread_rows("agent_wrapper")]
    (asked_row,) = [t for t in rows if cast(dict[str, Any], t["meta"] or {}).get("calledBy")]
    asked_meta = cast(dict[str, Any], asked_row["meta"])
    assert asked_meta["chain"]["startedFor"] == "agent:ag_branch", asked_meta
    # The asked agent acts as the run that asked it, not as a chat that lost its person, whose calls are refused.
    assert person_of_thread(asked_row) is None
    with tenant_scope(TENANT):
        events = await EventLog(rt.graph_store.engine).for_threads([job["threadId"]])
        refused = [e.data for e in events if e.type == "agent_call_refused"]
        assert refused == [{"agentId": "ag_branch", "withheld": ["ag_fraud"], "code": "other_team"}], refused
        # The same rule for a workflow it starts: its own team's, never another team's.
        runs = ChildRuns(rt)
        mine = await runs.run(
            workflow="dispute_email", arguments=EMAIL, key="k-own", parent_thread_id=job["threadId"], parent_run_id=None
        )
        assert mine.ok, mine.output
        async with rt.db.begin() as conn:
            await conn.execute(registry_workflows.update().values(team_id="team_fraud"))
        theirs = await runs.run(
            workflow="dispute_email",
            arguments=EMAIL,
            key="k-other",
            parent_thread_id=job["threadId"],
            parent_run_id=None,
        )
        assert not theirs.ok and theirs.output["code"] == "other_team", theirs.output
        # A person's chat turn resumed with no person known still asks no one.
        chat = await c.post("/v1/chat/threads", json={"agentId": "ag_branch", "kbIds": []}, headers=VIEWER)
        assert chat.status_code == 201, chat.text
        assert await AgentCalls(rt).offers_in(live(rt, "ag_branch"), chat.json()["data"]["id"]) == []


async def test_a_service_identity_is_offered_only_the_agents_its_scopes_reach(stack: Stack) -> None:
    c, rt = stack
    await grant_dispute(c)
    await move(rt, "ag_dispute", "")  # an agent with no team, which every team of the tenant may use
    chat = await c.post("/v1/chat/threads", json={"agentId": "ag_branch", "kbIds": []}, headers=VIEWER)
    assert chat.status_code == 201, chat.text
    thread = chat.json()["data"]["id"]

    def service(scopes: list[str]) -> Principal:
        token = Caller(
            kind="service",
            sub="scheduler",
            email="",
            name="scheduler",
            tenant_id=TENANT,
            team_id="team_ops",
            team_ids=[],
            roles={},
            scopes=scopes,
            auth_method="service",
        )
        return Principal(name="scheduler", email="", team_id="team_ops", tenant_id=TENANT, identity=token)

    calls_ = AgentCalls(rt)
    with tenant_scope(TENANT):
        with acting_for(service([])):
            assert await calls_.offers_in(live(rt, "ag_branch"), thread) == [], (
                "a service without chat:run asked a specialist"
            )
        with acting_for(service(["chat:run"])):
            offered = [g.name for g in await calls_.offers_in(live(rt, "ag_branch"), thread)]
    assert offered == ["agent__ag_dispute"], offered


async def test_a_specialist_spends_the_callers_budget_and_stops_when_it_is_spent(budget_stack: Stack) -> None:
    c, rt = budget_stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    assert rt.usage is not None
    with tenant_scope(TENANT):
        await rt.usage.set_budget(thread, Budget(max_calls=3))
    events = await say(c, thread, ASK_DISPUTE, VIEWER)
    (first,) = [e["call"]["output"] for e in events if e.get("type") == "tool_end"]
    with tenant_scope(TENANT):
        spent = (await rt.usage.totals(thread)).calls
        # The caller's two model calls and the specialist's one, counted once, on the caller's thread.
        assert (first["status"], spent) == ("answered", 3), (first, spent)
        # The same call replayed once the budget is spent returns the answer its specialist already gave.
        assert rt.graph_store is not None
        asked = await rt.graph_store.thread_row(first["threadId"])
        assert asked is not None and asked.external_key is not None
        with acting_for(viewer()):
            again = (
                await AgentCalls(rt).run(
                    asker=live(rt, "ag_branch"),
                    agent="ag_dispute",
                    arguments={"question": "x"},
                    key=asked.external_key.removeprefix("tool:"),
                    parent_thread_id=thread,
                    parent_run_id=None,
                )
            ).output
        assert (again["status"], again.get("threadId")) == ("answered", first["threadId"]), again
        # A second agent asked once the chain's budget is spent makes no model call; the caller is told and goes on.
        with acting_for(viewer()):
            second = (
                await AgentCalls(rt).run(
                    asker=live(rt, "ag_branch"),
                    agent="ag_dispute",
                    arguments={"question": "x"},
                    key="k-2",
                    parent_thread_id=thread,
                    parent_run_id=None,
                )
            ).output
        assert (second["status"], second["code"]) == ("budget_reached", "chain_budget_reached"), second
        assert [step.split("@")[0] for step in second["path"]] == ["ag_branch", "ag_dispute"], second
        assert (await rt.usage.totals(thread)).calls == 3, "the stopped specialist spent from the chain"
    # The chain is the thread's team's: another team reads none of its spend.
    with scope(TENANT, "team_fraud"):
        assert (await rt.usage.totals(thread)).calls == 0, "another team read this team's chain"
    # No request body links a thread to this one: the field is refused, a copy in the metadata is dropped, and the
    # thread a caller makes spends its own budget, never this thread's.
    forged = {"calledBy": "ag_branch", "parentThreadId": thread}
    body = {"graph": "agent:ag_dispute", "externalKey": "linked", "metadata": forged}
    refused = await c.post("/v1/threads", json=body | {"parentThreadId": thread}, headers=ADMIN)
    assert refused.status_code == 400, refused.text
    made = await c.post("/v1/threads", json=body, headers=ADMIN)
    assert made.status_code == 201, made.text
    linked = made.json()["data"]["threadId"]
    ran = await c.post(f"/v1/threads/{linked}/runs/stream", json={"input": {"message": "Hello"}}, headers=ADMIN)
    assert ran.status_code == 200, ran.text
    assert rt.graph_store is not None
    with tenant_scope(TENANT):
        row = await rt.graph_store.thread_row(linked)
        assert row is not None and row.parent_thread_id is None and not set(forged) & set(row.meta_object()), row
        own, chain = (await rt.usage.totals(linked)).calls, (await rt.usage.totals(thread)).calls
    assert own > 0 and chain == 3, (own, chain)
    # The caller is held by the same total: its next turn waits on the budget card its person answers.
    await say(c, thread, "And the deadline?", VIEWER)
    waiting: dict[str, Any] = (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"]["messages"][-1]
    card: dict[str, Any] = waiting.get("budget") or {}
    assert card.get("state") == "waiting", waiting


async def test_a_specialist_makes_no_model_call_past_the_chains_budget_and_the_asking_agent_closes_once(
    budget_stack: Stack,
) -> None:
    c, rt = budget_stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    assert rt.usage is not None
    with tenant_scope(TENANT):
        # Spent by the asking agent's first model call, before the specialist it asks has made one.
        await rt.usage.set_budget(thread, Budget(max_calls=1))
    events = await say(c, thread, ASK_DISPUTE, VIEWER)
    (asked,) = [e["call"]["output"] for e in events if e.get("type") == "tool_end"]
    with tenant_scope(TENANT):
        specialist, whole = (await rt.usage.totals(asked["threadId"])).calls, (await rt.usage.totals(thread)).calls
    assert (asked["status"], asked.get("code"), specialist) == ("budget_reached", "chain_budget_reached", 0), asked
    # One call past the cap, on the thread the chain started on: the asking agent's closing answer.
    assert whole == 2, whole
    url = f"/v1/chat/threads/{thread}"
    closing: dict[str, Any] = (await c.get(url, headers=VIEWER)).json()["data"]["messages"][-1]
    assert closing["role"] == "assistant" and closing["content"] and "budget" not in closing["content"], closing
    # Its next turn waits on the budget card, which its person answers.
    await say(c, thread, "And the deadline?", VIEWER)
    waiting: dict[str, Any] = (await c.get(url, headers=VIEWER)).json()["data"]["messages"][-1]
    card: dict[str, Any] = waiting.get("budget") or {}
    assert card.get("state") == "waiting", waiting
    with tenant_scope(TENANT):
        assert (await rt.usage.totals(thread)).calls == 2, "a model call ran while the thread waited on its budget"


async def test_a_chain_record_sent_by_a_caller_is_not_the_threads_chain(stack: Stack) -> None:
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    forged = {"startedFor": "someone@else.example", "rootThreadId": "th_x", "path": ["ag_dispute@v1"], "depth": 1}
    sent = {"chain": forged, "calledBy": "ag_dispute", "calledByName": "Someone", "toolsAllowed": ["place_wire_hold"]}
    made = await c.post("/v1/threads", json={"graph": "agent:ag_branch", "metadata": sent}, headers=ADMIN)
    assert made.status_code == 201, made.text
    thread = made.json()["data"]["threadId"]
    assert rt.graph_store is not None
    with tenant_scope(TENANT):
        kept = await rt.graph_store.thread_row(thread)
    assert kept is not None
    assert not set(sent) & set(kept.meta_object()), kept.meta_object()
    ran = await c.post(f"/v1/threads/{thread}/runs/stream", json={"input": {"message": ASK_DISPUTE}}, headers=ADMIN)
    assert ran.status_code == 200, ran.text
    assert rt.graph_store is not None
    chains = [
        cast(dict[str, Any], cast(dict[str, Any], t["meta"])["chain"])
        for t in [r.model_dump() for r in await rt.graph_store.thread_rows("agent_wrapper")]
        if cast(dict[str, Any], t["meta"] or {}).get("calledBy")
    ]
    # Asked, though the forged record names the specialist as already on the path, and recorded from the turn itself.
    assert [(x["rootThreadId"], x["depth"], x["startedFor"] != forged["startedFor"]) for x in chains] == [
        (thread, 1, True)
    ], chains


async def test_a_handover_is_checked_like_a_start_and_back_restores_the_start_agent(stack: Stack) -> None:
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    url = f"/v1/chat/threads/{thread}"
    await move(rt, "ag_fraud", "team_fraud")
    refused = await c.patch(url, json={"agentId": "ag_fraud"}, headers=VIEWER)
    assert refused.status_code == 403, refused.text
    gone = await c.patch(url, json={"agentId": "ag_missing"}, headers=VIEWER)
    assert gone.status_code == 404 and gone.json()["error"]["code"] == "not_found", gone.text
    moved = (await c.patch(url, json={"agentId": "ag_dispute"}, headers=VIEWER)).json()["data"]
    assert (moved["agentId"], moved["startAgentId"]) == ("ag_dispute", "ag_branch"), moved
    await say(c, thread, "Hello", VIEWER)
    back = (await c.patch(url, json={"agentId": "ag_branch"}, headers=VIEWER)).json()["data"]
    assert (back["agentId"], back.get("startAgentId")) == ("ag_branch", None), back
    await say(c, thread, "Hello again", VIEWER)
    reloaded = (await c.get(url, headers=VIEWER)).json()["data"]["messages"]
    answered = [m["agentName"] for m in reloaded if m["role"] == "assistant"]
    assert answered == ["Card Dispute Resolver", "Branch Concierge"], "each reply credits the agent that wrote it"
    assert (await c.patch(url, json={"agentId": "ag_dispute"}, headers=OUTSIDER)).status_code == 404, "not theirs"


async def test_a_helpers_steps_open_only_for_a_reader_who_may_view_its_agent(stack: Stack) -> None:
    """The helper block links to the helper's own run while the reader may open it, and names why not otherwise; the
    trace route answers 404 for that run, so the link never points at a refusal (k-console.html, test 5)."""
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    question = ask("ag_dispute", "Can I dispute a card charge?")
    for who, opens in ((VIEWER, True), (person("vic", "team_ops", "viewer", unticked=(("agents", "view"),)), False)):
        thread = (await start(c, who))["id"]
        frames = [e for e in await say(c, thread, question, who) if e.get("type") == "agent_asked"]
        done = frames[-1]
        reloaded = (await c.get(f"/v1/chat/threads/{thread}", headers=who)).json()["data"]["messages"][-1]
        [kept] = reloaded["turn"]["helpers"]
        assert {k: kept.get(k) for k in ("threadId", "runId", "stepsHidden")} == {
            k: done.get(k) for k in ("threadId", "runId", "stepsHidden")
        }, (kept, done)
        assert kept["question"] == "Can I dispute a card charge?" and kept["summary"], kept
        if opens:
            assert done["threadId"] and done["runId"] and not done.get("stepsHidden"), done
            trace = await c.get(f"/v1/threads/{done['threadId']}/runs/{done['runId']}/trace", headers=who)
            assert trace.status_code == 200, trace.text
        else:
            assert done.get("threadId") is None and done.get("runId") is None and done["stepsHidden"] is True, done
            assert done["teamId"] == "team_ops", done
            # The helper's own run, read from the store: the person's own thread, so only the agents.view cell refuses.
            assert rt.graph_store is not None
            [helper] = [
                r
                for r in await rt.graph_store.thread_rows("agent_wrapper")
                if r.meta_object().get("startedFor") == "vic@harborpine.example"
            ]
            [run] = await rt.graph_store.runs(helper.id)
            hidden = await c.get(f"/v1/threads/{helper.id}/runs/{run.id}/trace", headers=who)
            assert hidden.status_code == 404, hidden.text


async def test_a_citation_offers_its_document_only_to_a_reader_who_may_search_knowledge(stack: Stack) -> None:
    """A chat user (no knowledge.view) reads the cited passage, but the document route refuses them as search does, so
    the citation says it does not open, on the live reply, its done frame and a reload; a viewer's citation opens.
    Each searches the agent's own bases: a chat user may not choose them."""
    c, _ = stack
    for who, opens in ((VIEWER, True), (person("lena", "team_ops", "chat_user"), False)):
        made = await c.post("/v1/chat/threads", json={"agentId": "ag_fraud", "kbIds": []}, headers=who)
        assert made.status_code == 201, made.text
        thread = made.json()["data"]["id"]
        frames = await say(c, thread, "What is the daily wire limit for a personal account?", who)
        [cited] = [e["citations"] for e in frames if e.get("type") == "citations"]
        [done] = [e["message"]["citations"] for e in frames if e.get("type") == "done"]
        reloaded = (await c.get(f"/v1/chat/threads/{thread}", headers=who)).json()["data"]["messages"][-1]
        assert cited and done and reloaded["citations"], (cited, done, reloaded)
        assert {x.get("mayOpenDocument") for x in cited} == {opens}, cited
        assert {x.get("mayOpenDocument") for x in done} == {opens}, done
        assert {x.get("mayOpenDocument") for x in reloaded["citations"]} == {opens}, reloaded["citations"]


async def test_a_chat_user_may_not_choose_or_list_an_agents_knowledge_bases(stack: Stack) -> None:
    """Choosing bases is a reader's: a chat user is refused kbIds on a new thread and on a change, before any base is
    named, and the agent list gives them no base ids or names. A viewer chooses as before."""
    c, _ = stack
    lena = person("lena", "team_ops", "chat_user")
    for body in ({"agentId": "ag_fraud", "kbIds": ["kb_people"]}, {"agentId": "ag_fraud", "kbIds": ["kb_nobody"]}):
        refused = await c.post("/v1/chat/threads", json=body, headers=lena)
        assert refused.status_code == 403 and "kb_" not in refused.text, refused.text
    thread = (await c.post("/v1/chat/threads", json={"agentId": "ag_fraud", "kbIds": []}, headers=lena)).json()["data"][
        "id"
    ]
    changed = await c.patch(f"/v1/chat/threads/{thread}", json={"kbIds": ["kb_people"]}, headers=lena)
    assert changed.status_code == 403, changed.text
    [fraud] = [a for a in (await c.get("/v1/chat/agents", headers=lena)).json()["data"] if a["id"] == "ag_fraud"]
    assert not fraud.get("kbs") and not fraud.get("defaultKbIds"), fraud
    chosen = await c.post("/v1/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]}, headers=VIEWER)
    assert chosen.status_code == 201, chosen.text


KbCall = Callable[[AsyncClient, dict[str, str], list[str]], Awaitable[list[Response]]]
WIRE_LIMIT = "What is the daily wire limit for a personal account?"


class KbRoute(NamedTuple):
    """A route that chooses or names an agent's bases. `ok` is the statuses of its calls for someone who holds
    knowledge.view; `refused` that a chat user is refused it; `shows` that its reply names the agent's bases to that
    reader, by id and by name unless `ids_only` (a run's state and its stream carry ids); `kept` what must still
    come back for a chat user, so a blanket refusal or an emptied reply cannot pass; `narrowed` whether a filter on
    bases changed the reply, which it does for a knowledge reader and not for a chat user."""

    call: KbCall
    ok: tuple[int, ...]
    refused: bool = False
    shows: bool = False
    kept: Callable[[list[Response]], bool] | None = None
    ids_only: bool = False
    narrowed: Callable[[list[Response]], bool] | None = None


async def _fraud_thread(c: AsyncClient, who: dict[str, str]) -> str:
    made = await c.post("/v1/chat/threads", json={"agentId": "ag_fraud", "kbIds": []}, headers=who)
    assert made.status_code == 201, made.text
    return made.json()["data"]["id"]


async def _read_settings(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = await _fraud_thread(c, who)
    return [await c.get(f"/v1/chat/threads/{thread}/settings", headers=who)]


async def _choose_in_settings(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = await _fraud_thread(c, who)
    return [await c.patch(f"/v1/chat/threads/{thread}/settings", json={"knowledgeBaseIds": ids}, headers=who)]


async def _switch_a_tool_off(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = await _fraud_thread(c, who)
    return [await c.patch(f"/v1/chat/threads/{thread}/settings", json={"toolsOff": ["place_wire_hold"]}, headers=who)]


async def _start_with_overrides(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    body: dict[str, Any] = {"agentId": "ag_fraud", "kbIds": [], "overrides": {"knowledgeBaseIds": ids}}
    return [await c.post("/v1/chat/threads", json=body, headers=who)]


async def _choose_for_one_turn(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = await _fraud_thread(c, who)
    body = {"content": WIRE_LIMIT, "overrides": {"knowledgeBaseIds": ids}}
    return [await c.post(f"/v1/chat/threads/{thread}/messages", json=body, headers=who)]


async def _hand_over_to_fraud(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = (await start(c, who))["id"]
    moved = await c.patch(f"/v1/chat/threads/{thread}", json={"agentId": "ag_fraud"}, headers=who)
    return [moved, await c.get(f"/v1/chat/threads/{thread}", headers=who)]


async def _choose_no_bases(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = await _fraud_thread(c, who)
    return [await c.patch(f"/v1/chat/threads/{thread}", json={"kbIds": []}, headers=who)]


async def _read_run_state(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    # Handed over, the thread holds the agent's bases as its own, so the run's state carries them as `kb_ids` too.
    thread = (await start(c, who))["id"]
    moved = await c.patch(f"/v1/chat/threads/{thread}", json={"agentId": "ag_fraud"}, headers=who)
    assert moved.status_code == 200, moved.text
    turn = await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": WIRE_LIMIT}, headers=who)
    assert turn.status_code == 200, turn.text[:300]
    return [await c.get(f"/v1/threads/{thread}/state", headers=who)]


async def _stream_a_turn(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = await _fraud_thread(c, who)
    return [await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": WIRE_LIMIT}, headers=who)]


async def _list_threads(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    thread = (await start(c, who))["id"]
    moved = await c.patch(f"/v1/chat/threads/{thread}", json={"agentId": "ag_fraud"}, headers=who)
    assert moved.status_code == 200, moved.text
    return [await c.get("/v1/chat/threads", headers=who)]


async def _filter_the_list_by_a_base(c: AsyncClient, who: dict[str, str], ids: list[str]) -> list[Response]:
    await start(c, who)  # a chat on no bases, which a filter by a base leaves out
    thread = (await start(c, who))["id"]
    moved = await c.patch(f"/v1/chat/threads/{thread}", json={"agentId": "ag_fraud"}, headers=who)
    assert moved.status_code == 200, moved.text
    return [
        await c.get("/v1/chat/threads", params={"kbIds": "kb_people"}, headers=who),
        await c.get("/v1/chat/threads", headers=who),
    ]


def _listed(response: Response) -> list[str]:
    return [t["id"] for t in response.json()["data"]["data"]]


def _lists_both_chats(got: list[Response]) -> bool:
    return len(_listed(got[1])) == 2


def _filter_left_chats_out(got: list[Response]) -> bool:
    return _listed(got[0]) != _listed(got[1])


def _has_values(got: list[Response]) -> bool:
    return bool(got[0].json()["data"]["values"])


def _ends_with_done(got: list[Response]) -> bool:
    return sse_events(got[0].text)[-1]["type"] == "done"


def _lists_the_chat(got: list[Response]) -> bool:
    return got[0].json()["data"]["facets"]["agentId"] == {"ag_fraud": 1}


def _offers_the_tools(got: list[Response]) -> bool:
    return bool(got[0].json()["data"]["limits"]["switchableTools"])


def _tool_is_off(got: list[Response]) -> bool:
    return got[0].json()["data"]["effective"]["toolsOff"] == ["place_wire_hold"]


def _is_on_fraud(got: list[Response]) -> bool:
    return [r.json()["data"]["agentId"] for r in got] == ["ag_fraud", "ag_fraud"]


def _has_no_bases(got: list[Response]) -> bool:
    return got[0].json()["data"]["kbIds"] == []


KB_ROUTES = {
    "read-settings": KbRoute(_read_settings, (200,), shows=True, kept=_offers_the_tools),
    "choose-in-settings": KbRoute(_choose_in_settings, (200,), refused=True, shows=True),
    "switch-a-tool-off": KbRoute(_switch_a_tool_off, (200,), shows=True, kept=_tool_is_off),
    "start-with-overrides": KbRoute(_start_with_overrides, (201,), refused=True),
    "choose-for-one-turn": KbRoute(_choose_for_one_turn, (200,), refused=True),
    "hand-over": KbRoute(_hand_over_to_fraud, (200, 200), shows=True, kept=_is_on_fraud),
    "choose-no-bases": KbRoute(_choose_no_bases, (200,), kept=_has_no_bases),
    "read-run-state": KbRoute(_read_run_state, (200,), shows=True, kept=_has_values, ids_only=True),
    "stream-a-turn": KbRoute(_stream_a_turn, (200,), shows=True, kept=_ends_with_done, ids_only=True),
    "list-threads": KbRoute(_list_threads, (200,), shows=True, kept=_lists_the_chat),
    "filter-list-by-base": KbRoute(
        _filter_the_list_by_a_base, (200, 200), shows=True, kept=_lists_both_chats, narrowed=_filter_left_chats_out
    ),
}
KB_READERS = {"lena": person("lena", "team_ops", "chat_user"), "viewer": VIEWER}


@pytest.mark.parametrize(
    ("route", "reader"),
    [pytest.param(route, reader, id=f"{reader}-{name}") for name, route in KB_ROUTES.items() for reader in KB_READERS],
)
async def test_every_route_that_chooses_or_names_an_agents_bases_asks_for_knowledge_view(
    stack: Stack, route: KbRoute, reader: str
) -> None:
    """A chat user (no knowledge.view) is refused each way of choosing an agent's bases, before any base is named, and
    is shown none of the agent's base ids or names by the replies that list them; their own changes and a handover
    still work, and choosing no bases is allowed. A viewer is the control: the same call succeeds and names them."""
    c, rt = stack
    fraud = rt.catalog.agent("ag_fraud")
    assert fraud is not None
    named = {k.id: k.name for k in await rt.kbs().bases()}
    shown = [*fraud.default_kb_ids, *(named[k] for k in fraud.default_kb_ids)]
    chat_user = reader == "lena"
    refused = chat_user and route.refused
    # An unknown base is refused the same as a known one, so a refusal does not reveal which bases exist.
    for ids in [["kb_people"], ["kb_nobody"]] if refused else [["kb_people"]]:
        got = await route.call(c, KB_READERS[reader], ids)
        text = "".join(r.text for r in got)
        if refused:
            [r] = got
            assert r.status_code == 403, r.text[:300]
            assert r.json()["error"]["code"] == "role_required", r.text
            assert "kb_" not in r.text, r.text
            continue
        assert tuple(r.status_code for r in got) == route.ok, text[:300]
        assert route.kept is None or route.kept(got), text[:300]
        if route.narrowed is not None:
            # A filter on bases is for a knowledge reader; a chat user's is ignored, so it lists what no filter does.
            assert route.narrowed(got) == (not chat_user), text[:600]
        if chat_user:
            assert [s for s in shown if s in text] == [], text[:600]
        elif route.shows:
            wanted = fraud.default_kb_ids if route.ids_only else shown
            assert [s for s in wanted if s not in text] == [], text[:600]
