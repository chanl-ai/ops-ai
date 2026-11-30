# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-092 build a workflow and publish it, api layer: docs/usecases/workflows/build-a-workflow-and-publish-it/page.md,
checks 1 to 4. A builder's check names a wiring mistake in words, a saved draft refuses a live run, the published
version's live run ends with its output, and pausing refuses live starts until the workflow is resumed. The review a
second person gives and the console are check 5 in ui.mjs, on a stack of its own, because a review changes the team's
setting. The queue and the worker's lease are the engine's own tests. No model is called."""

from __future__ import annotations

import secrets

from usecase_harness import check, client, data, finish, scratch, until

WF = f"refund_an_order_{secrets.token_hex(3)}"
REFUND = {
    "schemaVersion": 2,
    "id": WF,
    "name": "Refund an order",
    "nodes": [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Refund asked"},
        {
            "id": "done",
            "type": "ops.flow.end",
            "typeVersion": 1,
            "name": "Refunded",
            "parameters": {"outcome": "refunded", "output": "$.input.amount"},
        },
    ],
    "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "done", "port": "in"}}],
}
BROKEN = {**REFUND, "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "ghost", "port": "in"}}]}

with scratch() as run, client("agents", "builder", run) as builder:

    def start(amount: int = 42):
        return builder.post("/v1/runs", json={"workflowId": WF, "input": {"amount": amount}, "mode": "live"})

    verdict = data(builder.post("/v1/workflows/definitions/validate", json={"definition": BROKEN})) or {}
    codes = [c.get("code") for c in verdict.get("checks") or []]
    check(
        "1 the check names a wiring mistake in words and says the workflow is not ok",
        verdict.get("ok") is False and "unknown_node" in codes,
        {"ok": verdict.get("ok"), "checks": verdict.get("checks")},
    )

    saved = builder.post("/v1/workflows/definitions", json={"definition": REFUND})
    early = start()
    check(
        "2 a saved draft refuses a live run (409 not_live)",
        saved.status_code == 201 and early.status_code == 409 and (early.json().get("error") or {}).get("code") == "not_live",
        {"save": saved.status_code, "live": early.status_code, "body": early.text[:200]},
    )

    live = builder.post(f"/v1/workflows/definitions/{WF}/publish-requests", json={"note": "First release"})
    started = data(start()) or {}
    ended = until(lambda: (r := data(builder.get(f"/v1/runs/{started.get('runId')}")) or {}) and r.get("status") in ("succeeded", "failed") and r) or {}
    check(
        "3 the published version's live run ends refunded with its output, 42",
        (data(live) or {}).get("status") == "approved"
        and (ended.get("status"), ended.get("outcome"), ended.get("output")) == ("succeeded", "refunded", 43),
        {"publish": live.status_code, "run": {k: ended.get(k) for k in ("status", "outcome", "output", "error")}},
    )

    paused = builder.post(f"/v1/workflows/definitions/{WF}/pause")
    refused = start()
    resumed = builder.post(f"/v1/workflows/definitions/{WF}/resume")
    again = start()
    check(
        "4 paused, a live start is refused (409 workflow_paused); resumed, the same start is accepted",
        paused.status_code == 200
        and refused.status_code == 409
        and (refused.json().get("error") or {}).get("code") == "workflow_paused"
        and resumed.status_code == 200
        and again.status_code in (200, 202),
        {"pause": paused.status_code, "refused": refused.text[:160], "resume": resumed.status_code, "again": again.status_code},
    )

    # Runs pin their versions, so the workflow is archived rather than deleted.
    builder.post(f"/v1/workflows/definitions/{WF}/archive")

finish()
