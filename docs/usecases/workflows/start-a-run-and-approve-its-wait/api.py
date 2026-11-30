# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-008 start a run and approve its wait, api layer: docs/usecases/workflows/start-a-run-and-approve-its-wait/page.md,
checks 1 to 5. A builder publishes an invoice approval workflow, starts a run over the limit that waits for a person and
one under it that finishes at once; the approver's decision finishes the first, and a viewer's decision on a second is
refused. What a user sees is checked here: the run's status and outcome in words and the task the approver finds. The
queue, the worker's lease and a killed worker's retry are the engine's own tests. No model is called."""

from __future__ import annotations

import secrets

from usecase_harness import check, client, data, finish, scratch, until

WF = f"invoice_approval_{secrets.token_hex(3)}"
DEFINITION = {
    "schemaVersion": 2,
    "id": WF,
    "name": "Invoice approval",
    "nodes": [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Invoice received"},
        {
            "id": "big",
            "type": "ops.flow.if",
            "typeVersion": 1,
            "name": "Over the limit",
            "parameters": {"conditions": [{"left": "$.input.amount", "op": "gt", "right": 1000}]},
        },
        {
            "id": "review",
            "type": "ops.flow.humanReview",
            "typeVersion": 1,
            "name": "Finance manager decides",
            "parameters": {"title": "Approve an invoice over the limit", "summary": "$.input.invoiceId"},
        },
        {"id": "approved", "type": "ops.flow.end", "typeVersion": 1, "name": "Approved", "parameters": {"outcome": "approved"}},
        {"id": "rejected", "type": "ops.flow.end", "typeVersion": 1, "name": "Rejected", "parameters": {"outcome": "rejected"}},
        {"id": "small", "type": "ops.flow.end", "typeVersion": 1, "name": "Under the limit", "parameters": {"outcome": "auto_approved"}},
    ],
    "connections": [
        {"from": {"node": "start", "port": "payload"}, "to": {"node": "big", "port": "in"}},
        {"from": {"node": "big", "port": "true"}, "to": {"node": "review", "port": "in"}},
        {"from": {"node": "big", "port": "false"}, "to": {"node": "small", "port": "in"}},
        {"from": {"node": "review", "port": "approve"}, "to": {"node": "approved", "port": "in"}},
        {"from": {"node": "review", "port": "reject"}, "to": {"node": "rejected", "port": "in"}},
    ],
}

with (
    scratch() as run,
    client("agents", "builder", run) as builder,
    client("agents", "approver", run) as approver,
    client("agents", "viewer", run) as viewer,
):

    def settled(api, run_id):  # the run once it ended or stopped at a person
        return until(lambda: (r := data(api.get(f"/v1/runs/{run_id}")) or {}) and r.get("status") != "running" and r.get("status") != "queued" and r)

    saved = builder.post("/v1/workflows/definitions", json={"definition": DEFINITION})
    live = builder.post(f"/v1/workflows/definitions/{WF}/publish-requests", json={"note": "First release"})
    check(
        "1 the builder publishes the workflow and it is live",
        saved.status_code == 201 and live.status_code in (200, 201) and (data(live) or {}).get("status") == "approved",
        {"save": saved.status_code, "publish": live.text[:200]},
    )

    big = data(builder.post("/v1/runs", json={"workflowId": WF, "input": {"invoiceId": "INV-2", "amount": 1500}, "mode": "live"})) or {}
    waiting = settled(builder, big.get("runId")) or {}
    task = ((waiting.get("waiting") or {}).get("payload") or {}).get("review_id")
    check(
        "2 a run over the limit waits at the review for a person and names the task to decide",
        waiting.get("status") == "waiting" and (waiting.get("waiting") or {}).get("node") == "review" and bool(task),
        {"status": waiting.get("status"), "waiting": waiting.get("waiting")},
    )

    small = data(builder.post("/v1/runs", json={"workflowId": WF, "input": {"invoiceId": "INV-1", "amount": 400}, "mode": "live"})) or {}
    quick = settled(builder, small.get("runId")) or {}
    check(
        "3 a run under the limit finishes at once with no task",
        quick.get("status") == "succeeded" and quick.get("outcome") == "auto_approved" and not quick.get("waiting"),
        {"status": quick.get("status"), "outcome": quick.get("outcome"), "waiting": quick.get("waiting")},
    )

    decided = approver.post(f"/reviews/{task}/decision", json={"decision": "approve", "reason": "Inside the quarter's budget."})
    after = until(lambda: (r := data(builder.get(f"/v1/runs/{big.get('runId')}")) or {}) and r.get("status") == "succeeded" and r)
    check(
        "4 the approver's decision finishes the run as approved",
        decided.status_code == 200 and bool(after) and after.get("outcome") == "approved",
        {"decision": decided.status_code, "body": decided.text[:200], "run": after},
    )

    other = data(builder.post("/v1/runs", json={"workflowId": WF, "input": {"invoiceId": "INV-3", "amount": 2200}, "mode": "live"})) or {}
    held = settled(builder, other.get("runId")) or {}
    held_task = ((held.get("waiting") or {}).get("payload") or {}).get("review_id")
    refused = viewer.post(f"/reviews/{held_task}/decision", json={"decision": "approve"})
    still = data(builder.get(f"/v1/runs/{other.get('runId')}")) or {}
    check(
        "5 a viewer's decision is refused and the run keeps waiting",
        refused.status_code == 403 and still.get("status") == "waiting",
        {"http": refused.status_code, "run": still.get("status")},
    )

    # Runs pin their versions, so the workflow cannot be deleted; the run left waiting is cancelled and the workflow
    # archived, which takes it out of every list.
    builder.post(f"/v1/runs/{other.get('runId')}/cancel")
    gone = builder.post(f"/v1/workflows/definitions/{WF}/archive")
    check("the workflow is archived and the open run cancelled", gone.status_code in (200, 202, 204), {"http": gone.status_code, "body": gone.text[:200]})

finish()
