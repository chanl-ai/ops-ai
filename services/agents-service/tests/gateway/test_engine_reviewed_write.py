"""A reviewed write in a v2 workflow goes through the gateway as a v1 one does: the review decision mints
the token bound to the write's exact call, the tool node sends that call with it, and the gateway runs it. By failure
mode: a write sent with no decision behind it, a decision that mints no token or one for another input, a
reviewer's edit that does not reach the call, and a write nobody could decide that a step reads as refused."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.activities.gateway import GatewayClient
from ops_agents.api.acting_for import CallPeople
from ops_agents.api.app import create_app
from ops_agents.api.engine_host import ApprovalMinter, GatewayTools, RunEvents, RunReviews, ThreadLeases
from ops_agents.api.worker import enter_run
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.leases import Leases
from ops_agents.store.tenancy import current_team, tenant_scope
from ops_engine import default_registry
from ops_engine.ports import EnginePorts, ToolResult
from ops_engine.store import RunStore
from ops_engine.worker import Worker, WorkerHost
from ops_identity import ActingForTokens, ServiceCallError, ServiceClient, ServiceUnreachable, dev_service_signer
from ops_service_kit.settings import Settings
from tests.approval_minter import MAX_AGE_S
from tests.conftest import FakeGraphModels, emptied, fixture_knowledge, scripted_model, signed_in, with_sign_in

from .conftest import REVIEW_KEY, SEED, Gateway

STARTER = {"X-Dev-User": "j.richardson@harborpine.example"}
REVIEWER = {"X-Dev-User": "m.okafor@harborpine.example"}


def definition(wid: str, *, reviewed: bool) -> dict[str, Any]:
    note: dict[str, Any] = {
        "id": "note",
        "type": "ops.action.tool",
        "typeVersion": 1,
        "parameters": {
            "operation": "add_customer_note",
            "input": {"customerId": "$.input.customerId", "text": "$.input.text"},
            **({"approvedBy": "review"} if reviewed else {}),
        },
    }
    ends = [
        {"id": e, "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": e}}
        for e in ("noted", "refused", "failed", "rejected")
    ]
    review = {
        "id": "review",
        "type": "ops.flow.humanReview",
        "typeVersion": 1,
        "parameters": {
            "title": "Write the note",
            "options": [
                {
                    "name": "write",
                    "call": {"node": "note"},
                    "inputs": [{"name": "text", "type": "string", "required": True}],
                },
                "reject",
            ],
        },
    }
    nodes = [{"id": "start", "type": "ops.trigger.request", "typeVersion": 1}, *([review] if reviewed else []), note]
    conns = [
        {"from": {"node": "note", "port": p}, "to": {"node": e, "port": "in"}}
        for p, e in (("ok", "noted"), ("refused", "refused"), ("error", "failed"))
    ]
    if reviewed:
        conns += [
            {"from": {"node": "start", "port": "payload"}, "to": {"node": "review", "port": "in"}},
            {"from": {"node": "review", "port": "write"}, "to": {"node": "note", "port": "in"}},
            {"from": {"node": "review", "port": "reject"}, "to": {"node": "rejected", "port": "in"}},
        ]
    else:
        conns.append({"from": {"node": "start", "port": "payload"}, "to": {"node": "note", "port": "in"}})
        ends = [e for e in ends if e["id"] != "rejected"]
    return {"schemaVersion": 2, "id": wid, "nodes": [*nodes, *ends], "connections": conns}


@pytest.fixture
async def stack(engine: AsyncEngine, gateway: Gateway) -> AsyncIterator[tuple[httpx.AsyncClient, Worker]]:
    # `finish` stops after 50 rows and the oldest go first, so runs other tests left queued would use them up.
    await emptied(engine)
    settings = Settings(database_url=str(engine.url), seed_dir=SEED, review_key=SecretStr(REVIEW_KEY))
    app: FastAPI = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        gateway=gateway.client,
        knowledge=fixture_knowledge(),
        auth=with_sign_in(settings),
    )
    owner = f"test-{uuid4().hex[:6]}"
    # The run's calls and its approval asks go to the gateway on one client, as the worker builds it.
    worker_gateway = GatewayClient(
        # The run's team rides in the token, as required_client sets it (app.py).
        ServiceClient(
            gateway.client,
            dev_service_signer(),
            "agents",
            "tools",
            ["tools:view"],
            tenant=lambda: "local",
            team=current_team,
        )
    )
    # Each call, and the mint at the call, acts for the run's starter, found as the worker finds them.
    worker_gateway.people = CallPeople.on(ActingForTokens.for_dev(dev_service_signer(), service="agents"), engine)
    host = WorkerHost(
        tx=EngineTransactions(engine),
        registry=default_registry(),
        ports=EnginePorts(
            tools=GatewayTools(
                worker_gateway,
                ApprovalMinter(engine, worker_gateway, MAX_AGE_S),
            ),
            reviews=RunReviews(),
        ),
        leases=ThreadLeases(Leases(engine, owner=owner, ttl=6.0)),
        events=RunEvents(EventLog(engine)),
        checkpointer=InMemorySaver(),
        run_scope=tenant_scope,
        owner=owner,
        enter_run=enter_run,
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as c,
    ):
        yield c, Worker(host)


async def start(client: httpx.AsyncClient, d: dict[str, Any], text: str) -> str:
    assert (await client.post("/v1/workflows/definitions", json={"definition": d})).status_code in (200, 201)
    # A saved version is a draft; dev auto-approve takes it live, as a reviewer's approval would.
    published = await client.post(f"/v1/workflows/definitions/{d['id']}/publish-requests", json={})
    assert published.status_code == 201, published.text
    body = {"workflowId": d["id"], "input": {"customerId": "CUS-1001", "text": text}}
    res = await client.post("/v1/runs", json=body, headers=STARTER)
    assert res.status_code == 202, res.text
    return str(res.json()["data"]["runId"])


async def finish(worker: Worker, client: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    """Works the queue until it is empty; `stack` started it empty."""
    for _ in range(50):
        if not await worker.work_once():
            break
    return (await client.get(f"/v1/runs/{run_id}")).json()["data"]


def note_step(run: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in run["steps"] if s["nodeId"] == "note")


async def test_a_write_with_no_decision_behind_it_is_refused(
    stack: tuple[httpx.AsyncClient, Worker], gateway: Gateway
) -> None:
    client, worker = stack
    run_id = await start(client, definition(f"wf_{uuid4().hex[:8]}", reviewed=False), "x")
    run = await finish(worker, client, run_id)
    assert note_step(run)["port"] == "refused", note_step(run)
    assert run["outcome"] == "refused"
    logged = await gateway.log.for_thread(run_id, tenant_id="local")
    assert [(r.decision, r.outcome) for r in logged] == [("deny", "refused")], logged


async def test_the_decision_mints_the_token_for_the_edited_call_and_the_write_runs(
    stack: tuple[httpx.AsyncClient, Worker], gateway: Gateway, engine: AsyncEngine
) -> None:
    client, worker = stack
    run_id = await start(client, definition(f"wf_{uuid4().hex[:8]}", reviewed=True), "draft text")
    waiting = await finish(worker, client, run_id)
    assert waiting["status"] == "waiting"
    option = next(o for o in waiting["waiting"]["payload"]["options"] if o["name"] == "write")
    assert option["call"]["step"] == f"{run_id}:note:1:1" and option["call"]["input"]["text"] == "draft text"
    bad = await client.post(
        f"/reviews/{run_id}/decision", json={"decision": "write", "inputs": {"amount": 5}}, headers=REVIEWER
    )
    assert bad.status_code == 400, "an input the option does not declare is refused"
    # The starter signed in as a Reviewer, without Approvals decide, does not decide their own run.
    mine = signed_in(STARTER["X-Dev-User"])
    own = await client.post(f"/reviews/{run_id}/decision", json={"decision": "write"}, headers=mine)
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_request"), own.text
    ok = await client.post(
        f"/reviews/{run_id}/decision", json={"decision": "write", "inputs": {"text": "Reviewed note"}}, headers=REVIEWER
    )
    assert ok.status_code == 200, ok.text
    done = await finish(worker, client, run_id)
    step = note_step(done)
    assert (done["outcome"], step["port"]) == ("noted", "ok"), step
    logged = await gateway.log.for_thread(run_id, tenant_id="local")
    assert [(r.decision, r.outcome) for r in logged] == [("allow", "ok")], logged
    assert logged[0].approval_token_id and logged[0].step == f"{run_id}:note:1:1"
    # The token reached the gateway and nowhere else: not the journal, the run detail, its events or the queue.
    detail = (await client.get(f"/v1/runs/{run_id}")).text
    events = (await client.get(f"/v1/runs/{run_id}/events?follow=false")).text
    with tenant_scope("local"):
        work = json.dumps(await RunStore(EngineTransactions(engine)).work(run_id))
    for text in (detail, events, work):
        assert "approvalToken" not in text and "approval_token" not in text and "eyJ" not in text


@pytest.mark.parametrize("unread", ["policy_engine", "approval_rules"])
async def test_a_write_nobody_could_decide_is_logged_and_read_as_never_run(
    stack: tuple[httpx.AsyncClient, Worker], gateway: Gateway, monkeypatch: pytest.MonkeyPatch, unread: str
) -> None:
    client, worker = stack
    run_id = await start(client, definition(f"wf_{uuid4().hex[:8]}", reviewed=False), "x")
    tools = worker.host.ports.tools
    assert tools is not None

    assert gateway.rules is not None and gateway.rules.platform is not None
    asked, method, error = {
        "policy_engine": (gateway.opa, "_decide", httpx.ConnectError("no answer")),
        "approval_rules": (gateway.rules.platform, "get", ServiceUnreachable("no answer")),
    }[unread]

    async def away(*_: Any, **__: Any) -> Any:
        raise error

    async def sent(key: str) -> ToolResult:
        return await tools.call("add_customer_note", {"customerId": "CUS-1001", "text": "x"}, key, None, None)

    undecided, decided = f"{run_id}:note:1:1", f"{run_id}:note:1:2"
    with tenant_scope("local"):
        with monkeypatch.context() as m:
            m.setattr(asked, method, away)
            with pytest.raises(ServiceCallError):
                await sent(undecided)
        assert (await sent(decided)).refused
        found = [await tools.find(key, "add_customer_note") for key in (undecided, decided)]
    logged = await gateway.log.for_thread(run_id, tenant_id="local")
    assert [r.outcome for r in logged] == ["refused", "refused"], logged
    assert found[0] is None, "a step ends as refused where nobody decided"
    assert found[1] is not None and found[1].refused, found
