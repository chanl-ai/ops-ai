# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-989 read an invoice file into fields, sdk layer: docs/usecases/workflows/read-an-invoice-file-into-fields.md.
The target stack, its team model: the values the extract step read are checked, and a needs_check outcome must name
the field it is unsure of."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, finish
from workflow_ai_fixture import INVOICE, read_invoice
from workflow_ai_session import builder_sdk

FIELDS = ("invoice_number", "supplier", "issued", "total", "due_date")

with builder_sdk() as (ops, prefix):
    wid = f"read_invoice_{prefix}"
    uploaded = ops.upload(f"{prefix}-northwind-inv-2291.txt", INVOICE, mime="text/plain", purpose="case_attachment")
    ops.workflows.apply(read_invoice(wid))
    try:
        # A test run reads the file with the team's model and writes nothing outside the run.
        run = ops.workflows.run(wid, input={"fileId": uploaded["id"]}, mode="test", wait=True)
        steps: dict[str, Any] = {s["nodeId"]: s for s in ops.workflows.trace(str(run.get("id") or run.get("runId")))["steps"]}
        step = steps.get("read") or {}
        out = step.get("output") or {}
        fields = out.get("fields") or out
        total = (fields.get("total") or {}).get("value") if isinstance(fields.get("total"), dict) else fields.get("total")
        if isinstance(total, dict):
            total = total.get("amount")
        check(
            "3 the values read match the invoice",
            run.get("outcome") in ("read", "needs_check")
            and str((fields.get("invoice_number") or {}).get("value", fields.get("invoice_number"))) == "INV-2291"
            and str(total).replace(",", "") in ("1284.5", "1284.50"),
            {"outcome": run.get("outcome"), "port": step.get("port"), "output": out, "failure": run.get("failure")},
        )
        said = str(out.get("reason") or step.get("reason") or "")
        check(
            "4 a needs_check outcome names the field the step is unsure of",
            run.get("outcome") == "read" or any(name in said for name in FIELDS),
            {"outcome": run.get("outcome"), "reason": said},
        )
    finally:
        ops.workflows.archive(wid)

finish()
