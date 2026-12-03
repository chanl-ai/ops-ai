# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-988 sort a support email and draft the reply, sdk layer:
docs/usecases/workflows/sort-a-support-email-and-draft-the-reply.md. The target stack, its team model: a test run
calls the model, so what each AI step wrote is checked, not only that the run ended."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, finish
from workflow_ai_fixture import BILLING_EMAIL, sort_and_draft
from workflow_ai_session import builder_sdk

with builder_sdk() as (ops, prefix):
    wid = f"sort_support_{prefix}"
    ops.workflows.apply(sort_and_draft(wid))
    try:
        # A test run calls the model but reaches no real system, so nothing is sent to the customer.
        run = ops.workflows.run(wid, input=BILLING_EMAIL, mode="test", wait=True)
        steps: dict[str, Any] = {s["nodeId"]: s for s in ops.workflows.trace(str(run.get("id") or run.get("runId")))["steps"]}
        sort, draft = steps.get("sort") or {}, steps.get("draft") or {}
        check(
            "3 the sort step succeeds and chooses billing",
            (sort.get("output") or {}).get("category") == "billing" and sort.get("port") == "billing",
            {"port": sort.get("port"), "output": sort.get("output"), "failure": run.get("failure")},
        )
        check(
            "4 the run ends at drafted and the draft names invoice INV-5521",
            run.get("outcome") == "drafted" and "INV-5521" in str((draft.get("output") or {}).get("body", "")),
            {"outcome": run.get("outcome"), "draft": draft.get("output"), "port": draft.get("port")},
        )
    finally:
        ops.workflows.archive(wid)

finish()
