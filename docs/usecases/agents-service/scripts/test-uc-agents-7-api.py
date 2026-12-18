# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-7 a Salesforce write waiting for approval is masked for a viewer and real for its approver, api layer.

Doc: docs/usecases/agents-service/a-crm-write-is-masked-for-a-viewer.md. The agents service on the target, with its
workflow worker. A builder opens a write approval whose call carries Salesforce custom fields; an approver and a
viewer read it as the inbox does. No model is called. Tasks have no delete route, so the approver rejects the write
at the end and nothing is left waiting."""

from __future__ import annotations

import json
from typing import Any

import httpx
from usecase_harness import check, client, data, finish, scratch, until

TAX_ID = "98-7654321"
ACCOUNT_NUMBER = "001300000000ACM"
CASE_NUMBER = "00045120"
# A real Account record id (18 characters, valid checksum): the next call needs it as it is.
ACCOUNT_RECORD = "001300000000ACMAA2"
SECRET = (TAX_ID, ACCOUNT_NUMBER)
KEPT = (CASE_NUMBER, ACCOUNT_RECORD, "Levy notice")


def call(run: Any) -> dict[str, Any]:
    fields = {"Tax_ID__c": TAX_ID, "Account_Number__c": ACCOUNT_NUMBER, "Case_Number__c": CASE_NUMBER}
    fields |= {"Account__c": ACCOUNT_RECORD, "Subject": "Levy notice"}
    return {"title": run.name("Update the levy case"), "call": {"tool": "update_case", "input": fields}}


def pending(who: httpx.Client, task_id: str) -> dict[str, Any] | None:
    """The review as the inbox reads it, once the worker has it waiting."""
    res = who.get(f"/reviews/{task_id}")
    return data(res) if res.status_code == 200 and data(res).get("status") == "pending" else None


with (
    scratch() as run,
    client("agents", "builder") as james,
    client("agents", "approver", run) as maya,
    client("agents", "viewer", run) as rohan,
):
    opened = james.post("/v1/tasks", json={"type": "write_approval", "params": call(run)})
    check("0 James opens a write approval through the tasks API (201)", opened.status_code == 201, opened.text[:300])
    task_id = str(data(opened).get("id") if opened.status_code == 201 else "")
    try:
        real = json.dumps(until(lambda: pending(maya, task_id)) or {})
        check(
            "1 Maya, who may approve it, reads the tax id and account number as written",
            all(v in real for v in SECRET + KEPT),
            real[:900],
        )

        # Non-vacuous: step 1 shows the stored call holds both values, so a masked read here is the masking at work.
        seen = json.dumps(pending(rohan, task_id) or {})
        check(
            "2 Rohan, a viewer, reads the tax id and account number masked",
            seen != "{}" and not any(v in seen for v in SECRET) and "[tax ID]" in seen and "[account]" in seen,
            seen[:900],
        )
        check(
            "3 Rohan still reads the case number, the Account record id and the subject",
            all(v in seen for v in KEPT),
            seen[:900],
        )
    finally:
        if task_id:
            maya.post(f"/reviews/{task_id}/decision", json={"decision": "rejected", "reason": "uc-agents-7 cleanup"})

finish()
