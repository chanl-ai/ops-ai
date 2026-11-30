# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-623 test-run a workflow and read why it failed, api layer:
docs/usecases/workflows/test-run-a-workflow-and-read-why-it-failed/page.md, checks 1 to 5. A builder checks and saves a
workflow, test-runs a request and is refused one without its email by the field's name, then test-runs a workflow whose
step finds no email and reads why it failed: kind, code, whether a retry helps, the step, the sentence an end user may
read and the End it stopped at. What the engine does between those (queue, lease, retry) is its own tests. No model is
called."""

from __future__ import annotations

import secrets
from typing import Any

from failed_run_walk import DETAILS, END_NAME, EXPECTED, INPUT, STEP, STEP_NAME, USER_MESSAGE, definition, leaks
from usecase_harness import check, client, data, finish, scratch, until

TAG = secrets.token_hex(3)
NORMALIZE = f"normalize_support_request_{TAG}"
REPLY = f"reply_to_a_request_{TAG}"
NORMALIZE_DEFINITION = {
    "schemaVersion": 2,
    "id": NORMALIZE,
    "name": "Normalize a support request",
    "nodes": [
        {
            "id": "start",
            "type": "ops.trigger.request",
            "typeVersion": 1,
            "parameters": {"inputSchema": {"type": "object", "required": ["customerEmail", "subject", "message"]}},
        },
        {
            "id": "map",
            "type": "ops.data.set",
            "typeVersion": 1,
            "parameters": {
                "values": {"customer.email": "$.input.customerEmail", "title": "$.input.subject", "body": "$.input.message"}
            },
        },
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "accepted"}},
    ],
    "connections": [
        {"from": {"node": "start", "port": "payload"}, "to": {"node": "map", "port": "in"}},
        {"from": {"node": "map", "port": "out"}, "to": {"node": "done", "port": "in"}},
    ],
}

with scratch() as run, client("agents", "builder", run) as builder:

    def ended(run_id: str) -> dict[str, Any]:
        return (
            until(lambda: (r := data(builder.get(f"/v1/runs/{run_id}")) or {}) and r.get("status") in ("succeeded", "failed") and r)
            or {}
        )

    checked = data(builder.post("/v1/workflows/definitions/validate", json={"definition": NORMALIZE_DEFINITION})) or {}
    saved = builder.post("/v1/workflows/definitions", json={"definition": NORMALIZE_DEFINITION})
    check(
        "1 the workflow checks clean and saves as a draft",
        checked.get("ok") is True and saved.status_code == 201,
        {"ok": checked.get("ok"), "checks": checked.get("checks"), "save": saved.status_code, "body": saved.text[:200]},
    )

    request = {"customerEmail": "ada@example.test", "subject": "Invoice 4471", "message": "I was charged twice."}
    started = data(builder.post("/v1/runs", json={"workflowId": NORMALIZE, "input": request, "mode": "test"})) or {}
    done = ended(str(started.get("runId")))
    check(
        "2 a test run of a full request succeeds with the outcome accepted",
        (done.get("status"), done.get("outcome")) == ("succeeded", "accepted"),
        {"status": done.get("status"), "outcome": done.get("outcome"), "error": done.get("error")},
    )

    refused = builder.post(
        "/v1/runs", json={"workflowId": NORMALIZE, "input": {"subject": "Invoice 4471", "message": "?"}, "mode": "test"}
    )
    error = (refused.json().get("error") or {}) if refused.status_code >= 400 else {}
    check(
        "3 a request without an email is refused by the field's name and starts no run",
        refused.status_code in (400, 422) and error.get("code") == "invalid_input" and "customerEmail" in str(error),
        {"http": refused.status_code, "error": error},
    )

    reply = builder.post("/v1/workflows/definitions", json={"definition": definition(REPLY)})
    failed_start = data(builder.post("/v1/runs", json={"workflowId": REPLY, "input": INPUT, "mode": "test"})) or {}
    failed = ended(str(failed_start.get("runId")))
    failure: dict[str, Any] = failed.get("failure") or {}
    check(
        "4 a test run that stops at its own failed End says its kind, code, whether a retry helps and which step",
        reply.status_code == 201
        and failed.get("status") == "failed"
        and END_NAME in str(failed.get("error"))
        and {k: failure.get(k) for k in EXPECTED} == EXPECTED
        and (failure.get("nodeId"), failure.get("nodeName")) == (STEP, STEP_NAME),
        {"status": failed.get("status"), "error": failed.get("error"), "failure": failure},
    )
    said = str(failure.get("userMessage") or "")
    check(
        "5 the sentence for an end user has no step id, code or exception text, and the details name the End",
        said == USER_MESSAGE and not leaks(said) and failure.get("details") == DETAILS,
        {"userMessage": said, "leaks": leaks(said), "details": failure.get("details")},
    )

    # Runs pin their versions, so the workflows are archived rather than deleted.
    for wid in (NORMALIZE, REPLY):
        builder.post(f"/v1/workflows/definitions/{wid}/archive")

finish()
