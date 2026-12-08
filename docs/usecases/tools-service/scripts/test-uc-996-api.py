"""uc-996 a change that makes a tool ask more applies at once, api layer: docs/usecases/tools-service/a-tool-asks-first-at-once.md.
The roles team's builder makes a module of its own with one write, on the address of the team's test bank module (an
address the workspace already allows), and Security publishes it. The builder turns on the write's approval and adds a
second approver: both apply without a new version. Going back to one approver is staged for Security. The run's module
is deleted by the team admin in a finally, so nothing outlives the run."""

from __future__ import annotations

from urllib.parse import urlparse

from on_staging import rows
from usecase_harness import check, client, data, finish, scratch

with (
    scratch() as run,
    client("tools", "builder") as tools,
    client("tools", "admin") as admin,
    client("agents", "security", run) as security,
):
    modules = rows(tools.get("/v1/tool-modules", params={"pageSize": 100}))
    bank = next((m for m in modules if m.get("system") == "Northfield Core Banking" and m.get("endpoint")), None)
    check("the team has a test bank module whose address the workspace allows", bank is not None, [m.get("displayName") for m in modules][:10])
    host = urlparse(str((bank or {}).get("endpoint"))).hostname
    write, mid = run.name("hold").replace("-", "_"), None
    try:
        made = tools.post("/v1/tool-modules/blank", json={"displayName": run.name("Asks first"), "name": run.name("asks-first"), "type": "http"})
        mid = data(made).get("id") if made.status_code == 201 else None
        added = tools.post(
            f"/v1/tool-modules/{mid}/operations",
            json={"name": write, "description": "Place a hold", "access": "write", "method": "POST", "url": f"https://{host}/v1/holds"},
        )
        asked = tools.post(f"/v1/tool-modules/{mid}/reviews", json={"note": "uc-996"})
        review = next((v.get("reviewId") for v in (data(asked) if asked.status_code == 200 else {}).get("versions") or [] if v.get("status") == "in_review"), None)
        decided = security.post(f"/v1/publish-requests/{review}/decision", json={"decision": "approved"})
        before = data(tools.get(f"/v1/tool-modules/{mid}"))
        check(
            "setup: the run's module is published with its write's approval off",
            added.status_code == 200 and decided.status_code == 200 and before.get("status") == "published",
            (made.status_code, added.status_code, asked.status_code, decided.status_code, before.get("status")),
        )
        op_id = next((o["id"] for o in before.get("operations") or [] if o["name"] == write), None)
        url = f"/v1/tool-modules/{mid}/operations/{op_id}"

        def lines(detail: dict) -> list[str]:  # type: ignore[type-arg]
            return [c["detail"] for c in detail.get("pendingChanges") or [] if c["operation"] == write]

        # A stricter answer goes to the live tool and its published copy, so nothing waits for a new version.
        on = tools.patch(url, json={"requiresApproval": True})
        after = data(on) if on.status_code == 200 else {}
        op = next((o for o in after.get("operations") or [] if o["id"] == op_id), {})
        check(
            "1 turning the write's approval on applies at once: it asks a reviewer and nothing is staged",
            on.status_code == 200 and op.get("approvalMode") == "reviewer" and not lines(after) and after.get("version") == before.get("version"),
            (on.status_code, op.get("approvalMode"), lines(after), after.get("version"), before.get("version")),
        )

        two = tools.patch(url, json={"approvers": 2})
        after = data(two) if two.status_code == 200 else {}
        op = next((o for o in after.get("operations") or [] if o["id"] == op_id), {})
        check("2 a second approver applies at once", two.status_code == 200 and op.get("approvers") == 2 and not lines(after), (two.status_code, op.get("approvers"), lines(after)))

        published = tools.post(f"/v1/tool-modules/{mid}/versions", json={"note": "uc-996"})
        check(
            "3 there is no version to publish for either change",
            published.status_code == 400 and "There are no changes to publish." in published.text,
            (published.status_code, published.text[:200]),
        )

        # Non-vacuous: the same route stages a looser change, so steps 1 and 2 are the rule, not a route that never stages.
        one = tools.patch(url, json={"approvers": 1})
        after = data(one) if one.status_code == 200 else {}
        check("4 going back to one approver is staged for Security", one.status_code == 200 and "Approvers 2 → 1" in lines(after), (one.status_code, lines(after)))
    finally:
        if mid:
            gone = admin.delete(f"/v1/tool-modules/{mid}")
            check("the run's module is deleted on the way out (204)", gone.status_code == 204, gone.text[:200])

finish()
