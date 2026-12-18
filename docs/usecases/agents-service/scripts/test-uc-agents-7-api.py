"""uc-agents-7 a Salesforce write waiting for approval is masked for a viewer and real for its approver, api layer.

Doc: docs/usecases/agents-service/a-crm-write-is-masked-for-a-viewer.md. platform-service signs the seeded people in
and agents-service verifies their tokens, as the console runs them; a workflow worker runs the task. James (builder)
opens a write approval whose call carries Salesforce custom fields; Maya (approver) and Rohan (viewer) read it as the
inbox does. No model is called.
"""

from __future__ import annotations

import json
from typing import Any

from usecase_harness import as_role, check, data, engine_worker, finish, people_stack, until

TAX_ID = "98-7654321"
ACCOUNT_NUMBER = "001300000000ACM"
CASE_NUMBER = "00045120"
# A real Account record id (18 characters, valid checksum): the next call needs it as it is.
ACCOUNT_RECORD = "001300000000ACMAA2"
INPUT = {
    "Tax_ID__c": TAX_ID,
    "Account_Number__c": ACCOUNT_NUMBER,
    "Case_Number__c": CASE_NUMBER,
    "Account__c": ACCOUNT_RECORD,
    "Subject": "Levy notice",
}
CALL = {"tool": "update_case", "input": INPUT}
SECRET = (TAX_ID, ACCOUNT_NUMBER)
KEPT = (CASE_NUMBER, ACCOUNT_RECORD, "Levy notice")

with people_stack() as (api, agents), engine_worker("ucagents7"):
    james, maya, rohan = as_role(api, "builder"), as_role(api, "approver"), as_role(api, "viewer")
    params = {"title": "Update the levy case", "call": CALL}
    opened = agents.post("/v1/tasks", json={"type": "write_approval", "params": params}, headers=james)
    check("0 James opens a write approval through the tasks API (201)", opened.status_code == 201, opened.text[:300])
    task_id = str(data(opened).get("id") if opened.status_code == 201 else "")

    def read(who: dict[str, str]) -> dict[str, Any] | None:
        res = agents.get(f"/reviews/{task_id}", headers=who)
        return data(res) if res.status_code == 200 and data(res).get("status") == "pending" else None

    real = json.dumps(until(lambda: read(maya)) or {})
    check(
        "1 Maya, who may approve it, reads the tax id and account number as written",
        all(v in real for v in SECRET + KEPT),
        real[:900],
    )

    seen = json.dumps(read(rohan) or {})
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

finish()
