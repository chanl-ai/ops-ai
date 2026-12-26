"""A tool access request runs as the tool_access_request event workflow, through the real event route, worker,
Human Tasks and gateway. By failure mode: the request opens no review; the sheet loses what the reviewer decides on;
the requester decides their own request; the decision never reaches the module, or reaches it under nobody or
without its reason; a team's own workflow, built like the handler, grants access through the same tool; and a
request from a person outside the deciding team is decided there and never applied."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.activities.tool_directory import OperationRef
from ops_agents.api.acting_for import CallPeople
from ops_engine.worker import Worker
from ops_identity import ActingForTokens, dev_service_signer, mint_service_token
from ops_identity.acting_for import refused
from ops_identity.testing import TEST_TOKEN_TTL_S

from ..conftest import signed_in
from .conftest import Gateway
from .test_engine_reviewed_write import (  # noqa: F401
    REVIEWER,  # pyright: ignore[reportUnusedImport]
    STARTER,  # pyright: ignore[reportUnusedImport]
    finish,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
)

TEAM = {"X-Team-Id": "team_ops"}


def tools_service() -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service="tools",
        audience="agents",
        tenant_id="local",
        scopes=["events:emit"],
        team_id="team_ops",  # the event's team, as tools-service's relay mints it
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


def payload(approval_id: str) -> dict[str, Any]:
    return {
        "moduleId": "mod_core_banking",
        "moduleName": "Core banking",
        "approvalId": approval_id,
        "workflowId": "wf_dispute",
        "workflowName": "Dispute email",
        "operations": ["get_customer_profile"],
        "environment": "production",
        "expiresAt": "2026-11-17T00:00:00+00:00",
        "justification": "Holds during a dispute",
        "deciderTeam": "team_ops",
        "requestedBy": "James Richardson",
    }


async def requested(client: httpx.AsyncClient, worker: Worker) -> tuple[str, str]:
    """tools-service reports a request by James; the run waits at its review. Returns (run id, run key)."""
    key = f"apr_{uuid4().hex[:10]}"
    body = {
        "name": "tool_access.requested",
        "key": key,
        "teamId": "team_ops",
        "actor": STARTER["X-Dev-User"],
        "payload": payload(key),
    }
    r = await client.post("/v1/events", json=body, headers=tools_service())
    assert r.status_code == 202 and r.json()["data"]["status"] == "started", r.text
    [run_id] = r.json()["data"]["runIds"]
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    return run_id, f"tool_access.requested:{key}"


async def test_the_request_waits_in_human_tasks_and_an_approval_grants_it(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
) -> None:
    client, worker = stack
    run_id, run_key = await requested(client, worker)
    sheet = await client.get(f"/reviews/by-run-key/{run_key}", headers=REVIEWER | TEAM)
    assert sheet.status_code == 200, sheet.text
    review = sheet.json()["data"]
    assert review["title"] == "Let Dispute email use Core banking?", review["title"]
    # The row reads from the task and the step's requestedBy, as every typed review's does (no per-workflow sheet).
    assert review["reasoning"] == ["Holds during a dispute"], review["reasoning"]
    # The tool_access_request task type draws the same question, with the actions it declares.
    task = review["task"]
    assert task["type"]["id"] == "tool_access_request", task["type"]
    assert task["regions"][0]["data"] == {"title": "Let Dispute email use Core banking?"}, task["regions"]
    assert [a["label"] for a in task["actions"]] == ["Grant", "Refuse"], task["actions"]
    # Round 4: the asker may be an agent, Refuse says what it does, and the grant's call is not listed as history.
    facts = next(r["data"]["facts"] for r in task["regions"] if r["region"] == "facts")
    assert facts[0]["label"] == "Used by", facts
    assert task["actions"][1]["consequence"] == "Nothing changes, and your reason is kept with the request."
    assert review["evidence"] == [], review["evidence"]
    # The asker signed in as a Reviewer, without Approvals decide, does not decide it.
    mine = signed_in(STARTER["X-Dev-User"])
    own = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=mine)
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_request"), own.text
    ok = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=REVIEWER | TEAM)
    assert ok.status_code == 200, ok.text
    done = await finish(worker, client, run_id)
    assert done["outcome"] == "granted", done
    [applied] = gateway.decisions.applied
    assert (applied["approval_id"], applied["decision"], applied["by"], applied["team_id"]) == (
        run_key.split(":", 1)[1],
        "approved",
        REVIEWER["X-Dev-User"],
        "team_ops",
    ), applied


async def test_a_rejection_reaches_the_module_with_its_reason(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
) -> None:
    client, worker = stack
    run_id, _ = await requested(client, worker)
    body = {"decision": "reject", "inputs": {"reason": "Use the read-only module"}}
    r = await client.post(f"/reviews/{run_id}/decision", json=body, headers=REVIEWER | TEAM)
    assert r.status_code == 200, r.text
    assert (await finish(worker, client, run_id))["outcome"] == "refused"
    [applied] = gateway.decisions.applied
    assert (applied["decision"], applied["reason"]) == ("rejected", "Use the read-only module"), applied


class _Offering:
    """The team's tool directory with apply_tool_access added, as a list no tools-service would answer."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def operations(self) -> list[OperationRef]:
        grant = OperationRef("apply_tool_access", "Apply a decision", "write", {}, True, None, "Platform")
        return [*await self.inner.operations(), grant]


async def test_a_team_workflow_built_like_the_handler_grants_nothing(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ops_agents.api.event_workflows import EVENT_WORKFLOWS  # noqa: PLC0415 - the definition copied

    tool_access_request = next(w for w in EVENT_WORKFLOWS if w["id"] == "tool_access_request")

    client, worker = stack
    nodes: list[dict[str, Any]] = list(cast(list[dict[str, Any]], tool_access_request["nodes"]))
    copy: dict[str, Any] = {
        **tool_access_request,
        "id": f"wf_grants_{uuid4().hex[:6]}",
        "nodes": [{**n, "type": "ops.trigger.request", "parameters": {}} if n["id"] == "start" else n for n in nodes],
    }
    # Saved in a team, as every workflow is: its typed steps are checked against that team's task types.
    saved = await client.post("/v1/workflows/definitions", json={"definition": copy}, headers=TEAM)
    assert saved.status_code in (200, 201), saved.text
    url = f"/v1/workflows/definitions/{copy['id']}/publish-requests"
    # apply_tool_access is no team's operation, so the copy is refused at publish first.
    refused = await client.post(url, json={}, headers=TEAM)
    assert refused.json()["error"]["code"] == "tool_not_available", refused.text
    # A team list that offers it anyway: the gateway still refuses the call, since no system token was minted.
    runtime = cast(Any, cast(httpx.ASGITransport, client._transport).app).state.runtime  # pyright: ignore[reportPrivateUsage]
    offering = _Offering(runtime.directory())
    monkeypatch.setattr(runtime, "directory", lambda: offering)
    asked = await client.post(url, json={}, headers=TEAM)
    assert asked.status_code == 201, asked.text
    start = {"workflowId": copy["id"], "input": payload("apr_forged")}
    run_id = str((await client.post("/v1/runs", json=start, headers=STARTER)).json()["data"]["runId"])
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    r = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=REVIEWER)
    assert r.status_code == 200, r.text
    done = await finish(worker, client, run_id)
    assert done["outcome"] == "not_applied" and gateway.decisions.applied == [], done


async def test_the_asker_named_in_the_request_does_not_decide_it_without_approvals_decide(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
) -> None:
    # The step names whoever asked (requestedBy) even when the event names no actor, so the run's creator is the event;
    # signed in without Approvals decide they are refused, as a run's starter is.
    client, worker = stack
    key = f"apr_{uuid4().hex[:10]}"
    body = {
        "name": "tool_access.requested",
        "key": key,
        "teamId": "team_ops",
        "payload": payload(key) | {"requestedByEmail": STARTER["X-Dev-User"]},
    }
    r = await client.post("/v1/events", json=body, headers=tools_service())
    [run_id] = r.json()["data"]["runIds"]
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    mine = signed_in(STARTER["X-Dev-User"])
    own = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=mine)
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_request"), own.text
    assert gateway.decisions.applied == []


# Asks from another team: no member of team_ops, where the request is decided.
ASKER = "a.lindqvist@harborpine.example"
MEMBERS = {("team_ops", REVIEWER["X-Dev-User"]), ("team_ops", STARTER["X-Dev-User"])}


def members_only(worker: Worker, engine: AsyncEngine) -> None:
    """The worker's tokens for a person as platform-service mints them: only for a member of the team named. The dev
    mint signs one for anybody."""
    dev = ActingForTokens.for_dev(dev_service_signer(), service="agents")

    async def mint_one(tenant_id: str, email: str, team_id: str) -> tuple[str, float]:
        if (team_id, email) not in MEMBERS:
            raise refused(f"{email} is not a member of {team_id}")
        return await dev.token(tenant_id=tenant_id, email=email, team_id=team_id), datetime.now(UTC).timestamp() + 60

    cast(Any, worker.host.ports.tools).gateway.people = CallPeople.on(ActingForTokens(mint_one), engine)


async def asked_from_another_team(
    client: httpx.AsyncClient, worker: Worker, access_event: Callable[..., Any]
) -> tuple[str, str]:
    """The event tools-service reports for a request ASKER made, as its own code builds it; the run waits at its
    review. Returns (run id, approval id)."""
    key = f"apr_{uuid4().hex[:10]}"
    event = access_event(
        {"id": "mod_core_banking", "tenant_id": "local", "display_name": "Core banking"},
        {
            "id": key,
            "workflow_id": "wf_dispute",
            "workflow_name": "Dispute email",
            "operations": ["get_customer_profile"],
            "environment": "production",
            "expires_at": datetime(2026, 11, 17, tzinfo=UTC),
            "justification": "Holds during a dispute",
            "decider_team": "team_ops",
            "requested_by": "Astrid Lindqvist",
            "requested_by_email": ASKER,
        },
    )
    body = {"name": event["name"], "key": event["key"], "teamId": event["team_id"], "payload": event["payload"]}
    if event.get("actor"):
        body["actor"] = event["actor"]
    r = await client.post("/v1/events", json=body, headers=tools_service())
    assert r.status_code == 202 and r.json()["data"]["status"] == "started", r.text
    [run_id] = r.json()["data"]["runIds"]
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    return run_id, key


async def test_a_grant_for_an_asker_outside_the_deciding_team_is_applied_once(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    engine: AsyncEngine,
    access_event: Callable[..., Any],
) -> None:
    client, worker = stack
    members_only(worker, engine)
    run_id, approval_id = await asked_from_another_team(client, worker, access_event)
    sheet = await client.get(f"/reviews/{run_id}", headers=REVIEWER | TEAM)
    ok = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=REVIEWER | TEAM)
    assert (sheet.status_code, ok.status_code) == (200, 200), (sheet.text, ok.text)
    # The reviewer still reads who asked, whoever the run is started by.
    assert ASKER in json.dumps(sheet.json()["data"]), sheet.json()["data"]
    done = await finish(worker, client, run_id)
    applied = [(a["approval_id"], a["decision"], a["by"]) for a in gateway.decisions.applied]
    assert (done["outcome"], applied) == ("granted", [(approval_id, "approved", REVIEWER["X-Dev-User"])]), done


async def test_a_refusal_for_an_asker_outside_the_deciding_team_is_applied_once_with_its_reason(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    engine: AsyncEngine,
    access_event: Callable[..., Any],
) -> None:
    client, worker = stack
    members_only(worker, engine)
    run_id, approval_id = await asked_from_another_team(client, worker, access_event)
    body = {"decision": "reject", "inputs": {"reason": "Use the read-only module"}}
    r = await client.post(f"/reviews/{run_id}/decision", json=body, headers=REVIEWER | TEAM)
    assert r.status_code == 200, r.text
    done = await finish(worker, client, run_id)
    applied = [(a["approval_id"], a["decision"], a["reason"]) for a in gateway.decisions.applied]
    assert (done["outcome"], applied) == ("refused", [(approval_id, "rejected", "Use the read-only module")]), done


async def test_an_asker_outside_the_deciding_team_does_not_decide_their_own_request(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    engine: AsyncEngine,
    access_event: Callable[..., Any],
) -> None:
    client, worker = stack
    members_only(worker, engine)
    run_id, _ = await asked_from_another_team(client, worker, access_event)
    own = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=signed_in(ASKER))
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_request"), own.text
    assert (await finish(worker, client, run_id))["status"] == "waiting" and gateway.decisions.applied == []
