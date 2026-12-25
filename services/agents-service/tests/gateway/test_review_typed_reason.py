"""A review whose Reject option asks for a reason is rejected as the console sends it: the text as the decision's
`reason`, not among the option's inputs. By failure mode: the decision is refused, so the review cannot be rejected
from the console at all. Over the shipped tool access request and a workflow whose typed review's Reject calls a
tool that requires a `reason`."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ops_engine.worker import Worker

from . import test_tool_access_workflow as tool_access
from .conftest import Gateway
from .test_engine_reviewed_write import (  # noqa: F401
    REVIEWER,
    STARTER,
    finish,
    stack,  # pyright: ignore[reportUnusedImport]
)

TEAM = tool_access.TEAM


async def document_requested(client: httpx.AsyncClient, worker: Worker) -> tuple[str, str]:
    """A team's workflow whose Reject asks the customer for another document, with the reviewer's reason. The run
    waits at its review. Returns (run id, workflow id)."""
    wid = f"wf_{uuid4().hex[:8]}"
    nodes: list[dict[str, Any]] = [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1},
        {
            "id": "review",
            "type": "ops.flow.humanReview",
            "typeVersion": 1,
            "parameters": {
                "title": "Accept the receipt",
                "options": [
                    {"name": "approve"},
                    {
                        "name": "reject",
                        "call": {"node": "refuse"},
                        "inputs": [{"name": "reason", "type": "string", "required": True}],
                    },
                ],
                "taskType": {"id": "generic_decision"},
                "params": {"title": "Accept the receipt?"},
            },
        },
        {
            "id": "refuse",
            "type": "ops.action.tool",
            "typeVersion": 1,
            "parameters": {
                "operation": "request_document",
                "approvedBy": "review",
                "input": {"customerId": "$.input.customerId", "document": "receipt"},
            },
        },
        *(
            {"id": e, "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": e}}
            for e in ("accepted", "refused", "failed")
        ),
    ]
    wires = (
        ("start", "payload", "review"),
        ("review", "approve", "accepted"),
        ("review", "reject", "refuse"),
        ("refuse", "ok", "refused"),
        ("refuse", "refused", "failed"),
        ("refuse", "error", "failed"),
    )
    connections = [{"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}} for a, p, b in wires]
    definition = {"schemaVersion": 2, "id": wid, "nodes": nodes, "connections": connections}
    saved = await client.post("/v1/workflows/definitions", json={"definition": definition}, headers=TEAM)
    assert saved.status_code in (200, 201), saved.text
    published = await client.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=TEAM)
    assert published.status_code == 201, published.text
    start = {"workflowId": wid, "input": {"customerId": "CUS-1001"}}
    res = await client.post("/v1/runs", json=start, headers=STARTER | TEAM)
    assert res.status_code == 202, res.text
    run_id = str(res.json()["data"]["runId"])
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    return run_id, wid


Asked = Callable[[httpx.AsyncClient, Worker], Awaitable[tuple[str, str]]]
# Each workflow: what asks for its review, and the reason the service behind it was last called with.
WORKFLOWS: dict[str, tuple[Asked, Callable[[Gateway, list[dict[str, Any]]], Any]]] = {
    "tool_access_request": (tool_access.requested, lambda tools, _: tools.decisions.applied[-1]["reason"]),
    "document_request": (document_requested, lambda _, calls: calls[-1]["input"].get("reason")),
}


@pytest.mark.parametrize("workflow", list(WORKFLOWS))
async def test_a_rejection_with_the_reason_typed_in_the_console_reaches_the_service_with_it(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    workflow: str,
) -> None:
    client, worker = stack
    asked, reached = WORKFLOWS[workflow]
    calls: list[dict[str, Any]] = []

    async def sent(request: httpx.Request) -> None:
        if request.url.path == "/v1/calls":
            calls.append(json.loads(request.content))

    gateway.client.event_hooks = {"request": [sent]}

    async def reject(run_id: str, **more: Any) -> httpx.Response:
        return await client.post(
            f"/reviews/{run_id}/decision", json={"decision": "reject", **more}, headers=REVIEWER | TEAM
        )

    run_id, _ = await asked(client, worker)
    assert (await reject(run_id)).status_code == 400, "a rejection with no reason was taken"
    typed = await reject(run_id, reason="The vendor has no data processing agreement")
    assert typed.status_code == 200, f"the console's rejection answered {typed.status_code}: {typed.text}"
    assert (await finish(worker, client, run_id))["outcome"] == "refused"
    assert reached(gateway, calls) == "The vendor has no data processing agreement"

    # A caller that names the option's input itself is taken at its word.
    other, _ = await asked(client, worker)
    both = await reject(other, reason="typed", inputs={"reason": "Named as the option's input"})
    assert both.status_code == 200, both.text
    assert (await finish(worker, client, other))["outcome"] == "refused"
    assert reached(gateway, calls) == "Named as the option's input"
