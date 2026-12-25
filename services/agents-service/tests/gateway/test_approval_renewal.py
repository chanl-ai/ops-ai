"""An approval token that expires between the decision and the call, by failure mode: the late resume refused for
good although its approvals stand, an old approval renewed forever, and a renewal for a person who has left the team
ending the run instead of asking for a fresh review."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agents.activities.gateway import (
    EXPIRED,
    NEEDS_REVIEW,
    RUN_CONTEXT,
    GatewayClient,
    GatewayRefused,
    RunContext,
)
from ops_agents.api.acting_for import CallPeople
from ops_agents.api.app import create_app
from ops_agents.api.approval_renewal import ApprovalRenewal
from ops_agents.store.base import metadata
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store.tables import metadata as engine_metadata
from ops_identity import ActingForTokens, ServiceClient, dev_service_signer
from ops_policy import input_hash
from ops_service_kit.errors import Forbidden
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, decide, fixture_knowledge, last_run, scripted_model
from tests.gateway.conftest import Gateway
from tests.gateway.test_dispute_e2e import new_thread, paused_dispute


async def app_with(gateway: Gateway, **settings: Any) -> AsyncIterator[tuple[httpx.AsyncClient, FastAPI]]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        # A chat reply is queued as an engine_work turn (api/chat_turns.py).
        await c.run_sync(engine_metadata.create_all)
    # The gateway checks a mint's approvers against this app's review rows.
    assert gateway.reviews is not None
    gateway.reviews.engine = engine
    app = create_app(
        Settings(
            database_url="sqlite+aiosqlite://",
            seed_dir=SEED,
            **settings,
        ),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        gateway=gateway.client,
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as c,
    ):
        yield c, app


async def decided_then_expired(client: httpx.AsyncClient, app: FastAPI, gateway: Gateway) -> str:
    """A decision whose resume found the thread busy, retried after its token's TTL on the gateway's clock."""
    tid, _ = await paused_dispute(client)
    leases = app.state.runtime.leases
    await leases.acquire(tid, "run_busy")
    busy = await client.post(f"/reviews/{tid}/decision", json={"decision": "approved"})
    assert busy.status_code == 409, busy.text
    gateway.clock.at = time.time() + 2 * Settings().review_token_ttl_seconds
    await leases.release(tid, "run_busy")
    await decide(client, tid)
    return tid


@pytest.fixture
async def renewing(gateway: Gateway) -> AsyncIterator[tuple[httpx.AsyncClient, FastAPI]]:
    async for pair in app_with(gateway):
        yield pair


@pytest.fixture
async def strict(gateway: Gateway) -> AsyncIterator[tuple[httpx.AsyncClient, FastAPI]]:
    async for pair in app_with(gateway, approval_renewal_max_age_seconds=0):
        yield pair


async def test_a_late_resume_renews_the_token_from_the_recorded_approvals(
    renewing: tuple[httpx.AsyncClient, FastAPI], gateway: Gateway
) -> None:
    client, app = renewing
    tid = await decided_then_expired(client, app, gateway)
    assert (await last_run(client, tid))["status"] == "done"
    rows = await gateway.log.for_thread(tid, tenant_id="local")
    # The expired token was refused once, then the renewed one sent the reply exactly once.
    assert [(r.decision, r.outcome) for r in rows] == [("deny", "refused"), ("allow", "ok")]


async def test_an_approval_older_than_the_renewal_age_needs_a_fresh_review(
    strict: tuple[httpx.AsyncClient, FastAPI], gateway: Gateway
) -> None:
    client, app = strict
    tid = await decided_then_expired(client, app, gateway)
    assert (await last_run(client, tid))["status"] == "error"
    assert [(r.decision, r.outcome) for r in await gateway.log.for_thread(tid, tenant_id="local")] == [
        ("deny", "refused")
    ]


async def test_a_renewal_for_a_person_who_left_the_team_needs_a_fresh_review(
    renewing: tuple[httpx.AsyncClient, FastAPI],
) -> None:
    client, app = renewing
    rt = app.state.runtime
    thread = await new_thread(client, "complex_workflow")
    reply: dict[str, Any] = {"to": "maria.lopez@example.com", "body": "Your refund is on its way."}
    with tenant_scope("local"):
        await ReviewStore(rt.graph_store.engine).approve(
            thread, "s1", "m.okafor@bank.test", input_hash(reply), distinct=False
        )
    sent: list[str] = []
    minted_for: list[str] = []

    def tools_service(request: httpx.Request) -> httpx.Response:
        # The call's token has expired; an approval would be minted if one were asked for.
        sent.append(request.url.path)
        if request.url.path == "/v1/approvals":
            return httpx.Response(200, json={"success": True, "data": {"token": "renewed"}})
        error = {"code": "gateway_refused", "message": EXPIRED, "details": {"reasons": [EXPIRED]}}
        return httpx.Response(403, json={"success": False, "error": error})

    async def left_the_team(tenant_id: str, email: str, team_id: str) -> tuple[str, float]:
        minted_for.append(email)
        raise Forbidden(f"{email} is no longer a member of this team", code="acting_for_refused")

    http = httpx.AsyncClient(transport=httpx.MockTransport(tools_service), base_url="http://tools")
    tools = ServiceClient(
        http, dev_service_signer(), "agents", "tools", tenant=lambda: "local", team=lambda: "team_ops"
    )
    gateway = GatewayClient(tools)
    gateway.people = CallPeople(ActingForTokens(left_the_team))
    gateway.renewer = ApprovalRenewal(rt, gateway)
    ctx = RUN_CONTEXT.set(RunContext(thread=thread))
    try:
        with tenant_scope("local"), pytest.raises(GatewayRefused) as refused:
            await gateway.call("send_reply", reply, key="s1", approval_token="expired")
    finally:
        RUN_CONTEXT.reset(ctx)
    assert refused.value.reasons == [NEEDS_REVIEW]
    assert len(minted_for) == 1, "the renewal named the person the thread acts for"
    assert sent == ["/v1/calls"], "the call was sent once and no approval was asked for"
