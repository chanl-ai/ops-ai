"""uc-996 a change that makes a tool ask more applies at once, api layer: docs/usecases/tools-service/a-tool-asks-first-at-once.md.
The roles team's builder publishes a module of his own with one write (Security approves its review), then turns on the
write's approval and adds a second approver: both apply without a new version. Going back to one approver is staged for
Security. The stack and the module come from lib/main_chains.py (bank_stack, publish_bank_module), the same as the sdk and
cli layers; the team admin deletes the run's module in a finally, so nothing outlives the run."""

from __future__ import annotations

import time

from main_chains import bank_stack, publish_bank_module
from usecase_harness import as_role, check, data, finish

RUN = int(time.time())

with bank_stack() as s:
    builder, admin = s.who["builder"], as_role(s.accounts, "admin")
    mid, _, write = publish_bank_module(s.gw, RUN, approval=False, team=builder, security=s.who["security"])
    try:
        before = data(s.gw.get(f"/v1/tool-modules/{mid}", headers=builder))
        check("setup: the run's module is published with its write's approval off", before.get("status") == "published", before.get("status"))
        op_id = next((o["id"] for o in before.get("operations") or [] if o["name"] == write), None)
        url = f"/v1/tool-modules/{mid}/operations/{op_id}"

        def lines(detail: dict) -> list[str]:  # type: ignore[type-arg]
            return [c["detail"] for c in detail.get("pendingChanges") or [] if c["operation"] == write]

        # A stricter answer goes to the live tool and its published copy, so nothing waits for a new version.
        on = s.gw.patch(url, json={"requiresApproval": True}, headers=builder)
        after = data(on) if on.status_code == 200 else {}
        op = next((o for o in after.get("operations") or [] if o["id"] == op_id), {})
        check(
            "1 turning the write's approval on applies at once: it asks a reviewer and nothing is staged",
            on.status_code == 200 and op.get("approvalMode") == "reviewer" and not lines(after) and after.get("version") == before.get("version"),
            (on.status_code, op.get("approvalMode"), lines(after), after.get("version"), before.get("version")),
        )

        two = s.gw.patch(url, json={"approvers": 2}, headers=builder)
        after = data(two) if two.status_code == 200 else {}
        op = next((o for o in after.get("operations") or [] if o["id"] == op_id), {})
        check("2 a second approver applies at once", two.status_code == 200 and op.get("approvers") == 2 and not lines(after), (two.status_code, op.get("approvers"), lines(after)))

        published = s.gw.post(f"/v1/tool-modules/{mid}/versions", json={"note": "uc-996"}, headers=builder)
        check(
            "3 there is no version to publish for either change",
            published.status_code == 400 and "There are no changes to publish." in published.text,
            (published.status_code, published.text[:200]),
        )

        # Non-vacuous: the same route stages a looser change, so steps 1 and 2 are the rule, not a route that never stages.
        one = s.gw.patch(url, json={"approvers": 1}, headers=builder)
        after = data(one) if one.status_code == 200 else {}
        check("4 going back to one approver is staged for Security", one.status_code == 200 and "Approvers 2 → 1" in lines(after), (one.status_code, lines(after)))
    finally:
        gone = s.gw.delete(f"/v1/tool-modules/{mid}", headers=admin)
        check("the run's module is deleted on the way out (204)", gone.status_code == 204, gone.text[:200])

finish()
