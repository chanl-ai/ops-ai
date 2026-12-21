"""An AI Risk review runs as the risk_review event workflow, through the real event route, worker, Human Tasks and
gateway; AI Risk (platform-service) is faked at its HTTP edge. By failure mode: the decision never reaches AI Risk, or
reaches it under someone other than the person who decided; the requester decides their own review when the event
names no actor; AI Risk being unavailable fails the run instead of being retried; and a refusal is retried, or leads
back to the old review, so the next request AI Risk reports does not open a fresh item.

Pinned here, because the plan does not fix them: the event `risk_review.requested` (key = review id, reported by the
`platform` service, payload as platform-service's `_requested` writes it); the review's options `approve` and
`reject`; the system tool `apply_risk_review`, which the gateway runs through its `runner.platform` client with the
call `POST /v1/risk/reviews/{reviewId}/decision` and the body `{projectId, assessmentId, decision, decider}`; and the
end outcome `not_applied` for a refused hand-back, as tool_access_request names it."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.activities.catalog import load_catalog
from ops_email import MemorySender
from ops_engine.worker import Worker
from ops_identity import ServiceClient, dev_service_signer, mint_service_token
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings
from ops_tools.app import create_gateway_app
from ops_tools.modules.policy import OwnRequests
from ops_tools.opa import OpaClient
from ops_tools.registry import ToolRegistry
from ops_tools.tools import LocalToolRunner

from ..conftest import signed_in
from .conftest import (
    OPA_URL,
    REVIEW_KEY,
    SEED,
    Clock,
    Decisions,
    EveryoneDecides,
    Gateway,
    RecordedApprovals,
    ServiceAuthHeader,
    TenantReadLog,
    write_approvals,
)
from .test_engine_reviewed_write import (  # noqa: F401
    REVIEWER,  # pyright: ignore[reportUnusedImport]
    STARTER,  # pyright: ignore[reportUnusedImport]
    finish,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
)

TEAM = {"X-Team-Id": "team_ops"}
PROJECT, ASSESSMENT = "rp_1a2b3c4d5e6f", "as_6f5e4d3c2b1a"
APPLIED = (200, {"outcome": "applied", "status": "approved"})
OPEN = ("pending", "in_review")


class AiRisk:
    """AI Risk's decision route: records each call and answers from `script`, the last answer repeating."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.script: list[tuple[int, dict[str, Any]]] = [APPLIED]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append({"path": request.url.path, "body": json.loads(request.content)})
        status, data = self.script[min(len(self.calls), len(self.script)) - 1]
        return httpx.Response(status, json={"success": status < 400, "data" if status < 400 else "error": data})

    def client(self) -> ServiceClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self), base_url="http://platform")
        return ServiceClient(
            http, dev_service_signer(), "tools", "platform", Settings().service_scopes.get("tools", [])
        )


@pytest.fixture
def risk() -> AiRisk:
    return AiRisk()


@pytest.fixture
async def gateway(engine: AsyncEngine, risk: AiRisk) -> AsyncIterator[Gateway]:
    """The conftest gateway with AI Risk behind its tools; `stack` builds on the fixture of this name."""
    async with httpx.AsyncClient(base_url=OPA_URL) as opa_http:
        log, clock, mail, decisions = TenantReadLog(engine), Clock(), MemorySender(), Decisions()
        reviews = RecordedApprovals(engine)
        runner = LocalToolRunner(load_catalog(SEED), mail, decisions=decisions)
        runner.platform = risk.client()  # pyright: ignore[reportAttributeAccessIssue]
        app = create_gateway_app(
            clock=clock.read,
            opa=OpaClient(opa_http),
            registry=ToolRegistry(load_catalog(SEED)),
            log=log,
            runner=runner,
            review_key=REVIEW_KEY,
            write_approvals=write_approvals(),
            review_approvals=reviews,
            own_requests=OwnRequests(cast(Any, EveryoneDecides())),
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://gateway", auth=ServiceAuthHeader()
            ) as client,
        ):
            yield Gateway(client, log, new_id("gth"), clock, mail, decisions, reviews)


def platform_service() -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service="platform",
        audience="agents",
        tenant_id="local",
        scopes=["events:emit"],
        team_id="team_ops",  # the event's team, as platform-service's relay mints it
    )
    return {"Authorization": f"Bearer {token}"}


async def requested(
    client: httpx.AsyncClient, worker: Worker, *, actor: str | None = STARTER["X-Dev-User"]
) -> tuple[str, str]:
    """AI Risk reports a review asked by James under a new review id; the run waits at its review. `actor` is who the
    event names, which starts the run as theirs. Returns (run id, review id)."""
    review_id = f"rr_{uuid4().hex[:12]}"
    body = {
        "name": "risk_review.requested",
        "key": review_id,
        "teamId": "team_ops",
        **({"actor": actor} if actor else {}),
        "payload": {
            "reviewId": review_id,
            "projectId": PROJECT,
            "assessmentId": ASSESSMENT,
            "subKind": "vendor",
            "requester": STARTER["X-Dev-User"],
            "title": "Vendor review: Claims triage assistant",
        },
    }
    r = await client.post("/v1/events", json=body, headers=platform_service())
    assert r.status_code == 202 and r.json()["data"]["status"] == "started", r.text
    [run_id] = r.json()["data"]["runIds"]
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    return run_id, review_id


async def approve(client: httpx.AsyncClient, worker: Worker, run_id: str) -> dict[str, Any]:
    r = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=REVIEWER | TEAM)
    assert r.status_code == 200, r.text
    return await finish(worker, client, run_id)


def trail(run: dict[str, Any]) -> list[tuple[Any, ...]]:
    """The run's steps as (step, status, port, error), so a failed assertion shows how the run went."""
    return [(s["nodeId"], s["status"], s["port"], s.get("error")) for s in run["steps"]]


async def status_of(client: httpx.AsyncClient, run_id: str) -> str:
    r = await client.get(f"/reviews/{run_id}", headers=REVIEWER | TEAM)
    assert r.status_code == 200, r.text
    return str(r.json()["data"]["status"])


async def test_an_approval_reaches_ai_risk_under_the_person_who_decided(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    risk: AiRisk,
) -> None:
    client, worker = stack
    run_id, review_id = await requested(client, worker)
    done = await approve(client, worker, run_id)
    assert done["outcome"] not in (None, "not_applied"), trail(done)
    [call] = risk.calls
    assert call["path"] == f"/v1/risk/reviews/{review_id}/decision", call
    body = call["body"]
    assert (body["projectId"], body["assessmentId"], body["decision"], body["decider"]) == (
        PROJECT,
        ASSESSMENT,
        "approved",
        REVIEWER["X-Dev-User"],
    ), body


async def test_the_requester_does_not_decide_their_own_review_even_when_the_event_names_no_actor(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    risk: AiRisk,
) -> None:
    client, worker = stack
    run_id, _ = await requested(client, worker, actor=None)
    mine = signed_in(STARTER["X-Dev-User"])
    own = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=mine)
    assert own.status_code == 403 and own.json()["error"]["code"] == "own_request", own.text[:200]
    assert risk.calls == []


async def test_ai_risk_being_unavailable_is_retried_until_the_decision_lands(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    risk: AiRisk,
    monkeypatch: pytest.MonkeyPatch,
    gateway: Gateway,
) -> None:
    async def no_wait(_: float) -> None:
        return None

    # The step's backoff before a second attempt is 5 s, jittered; the retry is what is tested, not the wait.
    monkeypatch.setattr("ops_engine.compiler.sleep", no_wait)
    risk.script = [(503, {"code": "unavailable", "message": "AI Risk is restarting."}), APPLIED]
    client, worker = stack
    run_id, review_id = await requested(client, worker)
    done = await approve(client, worker, run_id)
    sent = [(c.step, c.outcome, c.error) for c in await gateway.log.for_thread(run_id, tenant_id="local")]
    assert done["outcome"] not in (None, "not_applied"), (trail(done), sent)
    assert [c["path"] for c in risk.calls] == [f"/v1/risk/reviews/{review_id}/decision"] * 2, risk.calls


async def test_a_refusal_ends_the_run_and_the_next_request_opens_a_fresh_item(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    risk: AiRisk,
) -> None:
    risk.script = [(403, {"code": "decider_lacks_risk", "message": "The decider does not hold AI Risk."})]
    client, worker = stack
    run_id, review_id = await requested(client, worker)
    done = await approve(client, worker, run_id)
    assert done["outcome"] == "not_applied", trail(done)
    assert len(risk.calls) == 1, "a refusal is not retried"
    # AI Risk marks the review asked again and reports it under a new id, which the event route starts as a new run.
    fresh_run, fresh_id = await requested(client, worker)
    assert (fresh_run, fresh_id) != (run_id, review_id)
    assert await status_of(client, fresh_run) in OPEN
    assert await status_of(client, run_id) not in OPEN, "the refused review is open in the queue again"
    assert len(risk.calls) == 1, "the fresh item calls AI Risk only once someone decides it"
