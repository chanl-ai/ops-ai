"""A tool access request revoked while its task waits, by failure mode: the task stays in the decider's queue; a
decision after the revoke is taken as if it granted something; a decision that read the task just before the revoke
is taken too; a request event delivered after its revoke opens a task for a request that is gone. Real routes and
engine worker on PostgreSQL and SQL Server; the engine's gateway is faked at its HTTP edge and records every call."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from structlog.testing import capture_logs

from ops_agents.activities.gateway import GatewayClient
from ops_agents.api import engine_reviews, service_events
from ops_agents.api.acting_for import CallPeople
from ops_agents.api.app import create_app
from ops_agents.api.engine_host import ApprovalMinter, GatewayTools, RunEvents, RunReviews, ThreadLeases
from ops_agents.api.worker import enter_run
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.leases import Leases
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.service_events import ServiceEvents
from ops_agents.store.tenancy import current_team, tenant_scope
from ops_engine import default_registry
from ops_engine.ports import EnginePorts
from ops_engine.store import RunStore
from ops_engine.worker import Worker, WorkerHost
from ops_identity import ActingForTokens, ServiceClient, dev_service_signer
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.approval_minter import MAX_AGE_S
from tests.conftest import SEED, FakeGraphModels, emptied, fixture_knowledge, scripted_model, with_sign_in

DECIDER = {"X-Dev-User": "m.okafor@harborpine.example", "X-Team-Id": "team_ops"}
REFUSAL = "This request was revoked, so there is nothing left to decide. No access was granted."


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@dataclass
class Stack:
    client: httpx.AsyncClient
    worker: Worker
    runs: RunStore
    gateway_calls: list[str]
    engine: AsyncEngine

    async def send(self, name: str, key: str, payload: dict[str, Any]) -> Any:
        """One tool_access event as tools-service's relay posts it."""
        token = service_token(
            dev_service_signer(),
            service="tools",
            audience="agents",
            tenant_id="local",
            scopes=["events:emit"],
            team_id="team_ops",
            ttl_s=TEST_TOKEN_TTL_S,
        )
        body = {"name": name, "key": key, "teamId": "team_ops", "payload": payload}
        r = await self.client.post("/v1/events", json=body, headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 202, r.text
        return r.json()["data"]

    async def work(self) -> None:
        for _ in range(50):
            if not await self.worker.work_once():
                return

    async def requested(self) -> tuple[str, str]:
        """A request whose run waits at its review: (approval id, run id)."""
        key = f"apr_{uuid4().hex[:10]}"
        [run_id] = (await self.send("tool_access.requested", key, asked(key)))["runIds"]
        await self.work()
        assert (await self.run(run_id))["status"] == "waiting"
        return key, run_id

    async def revoke(self, key: str) -> None:
        await self.send("tool_access.revoked", key, {"moduleId": "mod_core_banking", "approvalId": key})

    async def run(self, run_id: str) -> Any:
        return (await self.client.get(f"/v1/runs/{run_id}", headers=DECIDER)).json()["data"]

    async def queued(self, run_id: str) -> bool:
        r = await self.client.get("/reviews?status=pending&pageSize=100", headers=DECIDER)
        assert r.status_code == 200, r.text
        return run_id in r.text

    async def approve(self, run_id: str) -> httpx.Response:
        return await self.client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=DECIDER)


def asked(key: str) -> dict[str, Any]:
    return {
        "moduleId": "mod_core_banking",
        "moduleName": "Core banking",
        "approvalId": key,
        "workflowId": "wf_dispute",
        "workflowName": "Dispute email",
        "operations": ["get_customer_profile"],
        "environment": "production",
        "expiresAt": None,
        "justification": "Holds during a dispute",
        "deciderTeam": "team_ops",
        "requestedBy": "Astrid Lindqvist",
        "requestedByEmail": "a.lindqvist@harborpine.example",
    }


@pytest.fixture
async def stack(url: str) -> AsyncIterator[Stack]:
    engine = create_async_engine(url)
    if engine.dialect.name == "postgresql":
        # `work` stops after 50 rows and the oldest go first, so runs other tests left queued would use them up.
        await emptied(engine)
    settings = Settings(database_url=url, seed_dir=SEED, review_key=SecretStr("test-review-key"))
    calls: list[str] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "none"}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(gateway), base_url="http://gateway")
    app = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
        auth=with_sign_in(settings),
    )
    owner = f"test-{uuid4().hex[:6]}"
    tools = GatewayClient(
        ServiceClient(
            http, dev_service_signer(), "agents", "tools", ["tools:view"], tenant=lambda: "local", team=current_team
        )
    )
    tools.people = CallPeople.on(ActingForTokens.for_dev(dev_service_signer(), service="agents"), engine)
    host = WorkerHost(
        tx=EngineTransactions(engine),
        registry=default_registry(),
        ports=EnginePorts(tools=GatewayTools(tools, ApprovalMinter(engine, tools, MAX_AGE_S)), reviews=RunReviews()),
        leases=ThreadLeases(Leases(engine, owner=owner, ttl=6.0)),
        events=RunEvents(EventLog(engine)),
        checkpointer=InMemorySaver(),
        run_scope=tenant_scope,
        owner=owner,
        enter_run=enter_run,
    )
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as c,
        ):
            yield Stack(c, Worker(host), RunStore(EngineTransactions(engine)), calls, engine)
    finally:
        await http.aclose()
        await engine.dispose()


async def test_a_revoke_takes_the_task_out_of_the_deciders_queue(stack: Stack) -> None:
    key, run_id = await stack.requested()
    assert await stack.queued(run_id)
    await stack.revoke(key)
    assert not await stack.queued(run_id)
    assert (await stack.run(run_id))["status"] == "cancelled"


async def test_a_decision_after_the_revoke_is_refused_and_says_why(stack: Stack) -> None:
    key, run_id = await stack.requested()
    await stack.revoke(key)
    before = list(stack.gateway_calls)
    r = await stack.approve(run_id)
    await stack.work()
    assert (r.status_code, r.json().get("error", {}).get("message")) == (409, REFUSAL), r.text
    assert (await stack.run(run_id))["status"] == "cancelled" and stack.gateway_calls == before


async def test_a_revoke_that_lands_while_a_decision_is_being_taken_refuses_it(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, run_id = await stack.requested()
    queue_decision = engine_reviews.enqueue_resume

    async def revoked_first(*args: Any) -> Any:
        await stack.revoke(key)
        return await queue_decision(*args)

    monkeypatch.setattr(engine_reviews, "enqueue_resume", revoked_first)
    r = await stack.client.post(
        f"/reviews/{run_id}/decision", json={"decision": "reject", "reason": "Not now"}, headers=DECIDER
    )
    assert r.status_code == 409, f"the decision answered {r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["message"] == REFUSAL, r.text
    await stack.work()
    assert (await stack.run(run_id))["status"] == "cancelled"


@pytest.mark.parametrize("revoke_lands", ["after the first is recorded", "before the first is recorded"])
async def test_the_second_of_two_approvals_is_told_of_a_revoke_between_them(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, revoke_lands: str
) -> None:
    key, run_id = await stack.requested()
    queue_decision = engine_reviews.enqueue_resume
    arrivals: list[str] = []

    async def other_approval_first(*args: Any) -> Any:
        arrivals.append("approve")
        if len(arrivals) == 1:  # the second approval, held here while the first one and the revoke go through
            await stack.approve(run_id)
            if revoke_lands == "after the first is recorded":
                await stack.revoke(key)
        elif revoke_lands == "before the first is recorded":
            await stack.revoke(key)
        return await queue_decision(*args)

    monkeypatch.setattr(engine_reviews, "enqueue_resume", other_approval_first)
    r = await stack.approve(run_id)
    assert (r.status_code, r.json().get("error", {}).get("message")) == (409, REFUSAL), r.text
    await stack.work()
    assert (await stack.run(run_id))["status"] == "cancelled"


async def test_a_request_delivered_after_its_revoke_opens_no_task(stack: Stack) -> None:
    key = f"apr_{uuid4().hex[:10]}"
    await stack.revoke(key)
    assert (await stack.send("tool_access.requested", key, asked(key)))["runIds"] == []


async def test_a_revoke_that_lands_while_the_request_is_being_delivered_leaves_no_task(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = f"apr_{uuid4().hex[:10]}"
    start = service_events.start_run

    async def revoked_first(*args: Any, **kwargs: Any) -> Any:
        await stack.revoke(key)
        return await start(*args, **kwargs)

    monkeypatch.setattr(service_events, "start_run", revoked_first)
    [run_id] = (await stack.send("tool_access.requested", key, asked(key)))["runIds"]
    await stack.work()
    assert not await stack.queued(run_id)
    assert (await stack.run(run_id))["status"] == "cancelled"


async def test_a_refused_decision_leaves_no_approval_on_record(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    key, run_id = await stack.requested()
    queue_decision = engine_reviews.enqueue_resume

    async def revoked_first(*args: Any) -> Any:
        await stack.revoke(key)
        return await queue_decision(*args)

    monkeypatch.setattr(engine_reviews, "enqueue_resume", revoked_first)
    assert (await stack.approve(run_id)).status_code == 409
    r = await stack.client.get(f"/reviews/{run_id}", headers=DECIDER)
    assert r.status_code == 404, f"the review still reads: {r.text[:300]}"
    with tenant_scope("local"):
        approvals = await ReviewStore(stack.engine).approvals_by_step(run_id)
        held = [w["payload"] for w in await stack.runs.work(run_id) if "resume" in (w["payload"] or {})]
    assert (approvals, [p["resume"] for p in held if p["resume"].get("by")]) == ({}, [])


async def test_the_run_says_it_was_cancelled_because_the_request_was_revoked(stack: Stack) -> None:
    key, run_id = await stack.requested()
    await stack.revoke(key)
    assert (await stack.run(run_id))["outcomeText"] == "Cancelled because the request was revoked"


async def test_a_repeated_delivery_keeps_what_the_first_recorded(stack: Stack) -> None:
    key, run_id = await stack.requested()
    await stack.revoke(key)
    with capture_logs() as logged:
        again = await stack.send("tool_access.revoked", key, {"moduleId": "mod_core_banking", "approvalId": key})
    warned = [line["event"] for line in logged if line["log_level"] == "warning"]
    assert (again["status"], warned) == ("resumed", [])
    repeated = await stack.send("tool_access.requested", key, asked(key))
    assert repeated["runIds"] == [run_id]
    with tenant_scope("local"):
        stored = await ServiceEvents(stack.engine).get("tool_access.requested", key)
    assert stored is not None and stored.run_ids == [run_id]
