# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1321 every publish decision is in the audit log, api layer:
docs/usecases/agents-service/every-publish-decision-is-in-the.md, steps 1 to 5. A builder asks to publish two agents; a
reviewer approves one and rejects the other with a reason; a team admin reads who did what in the audit log's Publishes
view. Decisions that were refused, and one that came second, are not in it. No model is called."""

from __future__ import annotations

from publish_trail import VIEW, WHY, expected, settled, two_agents_to_review
from usecase_harness import check, client, data, finish, scratch

with (
    scratch() as run,
    two_agents_to_review(run) as asked,
    client("agents", "builder") as james,
    client("agents", "approver") as maya,
    client("platform", "admin") as priya,
    client("platform", "viewer") as ravi,
):
    sent = [james.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}) for aid, _ in (asked.approved, asked.rejected)]
    waiting = [(data(r) or {}) for r in sent]
    check("1 both requests wait for a reviewer", [w.get("status") for w in waiting] == ["pending"] * 2, waiting)
    yes, no = (f"/v1/publish-requests/{w.get('id')}/decision" for w in waiting)

    own = james.post(yes, json={"decision": "approved"})
    bare = maya.post(no, json={"decision": "rejected"})
    check(
        "2 the builder's own approval is refused (403) and so is a rejection with no reason (400)",
        (own.status_code, bare.status_code) == (403, 400),
        (own.text[:200], bare.text[:200]),
    )
    decided = [
        maya.post(yes, json={"decision": "approved"}),
        maya.post(no, json={"decision": "rejected", "reason": WHY}),
        maya.post(no, json={"decision": "approved"}),
    ]
    check(
        "3 the reviewer approves one and rejects one, and a second decision on it is refused (409)",
        [r.status_code for r in decided] == [200, 200, 409],
        [r.text[:200] for r in decided],
    )

    def log() -> list[dict]:
        return data(priya.get("/v1/audit", params={"view": VIEW, "pageSize": 200}))["data"]

    seen = settled(asked, log)
    check("4 the Publishes view holds one line per step, who took it and why, and nothing refused", seen == expected(asked), seen)
    rows = [r for r in log() if r["targetId"] in (asked.approved[0], asked.rejected[0])]
    live = next((r["detail"] for r in rows if r["action"] == "publish.published"), {})
    check(
        "4 each line names its agent, and the publish says it replaced no version",
        {(r["targetKind"], r["targetName"]) for r in rows} == {("agent", asked.approved[1]), ("agent", asked.rejected[1])}
        and (live.get("fromVersion"), live.get("toVersion")) == (None, 1),
        rows,
    )
    reasons = {r["action"]: r.get("reason") for r in rows}
    check(
        "4 the rejection gives its reason on its own and the other lines give none",
        reasons.pop("publish.rejected", None) == WHY and set(reasons.values()) == {None},
        {r["action"]: r.get("reason") for r in rows},
    )
    refused = ravi.get("/v1/audit", params={"view": VIEW})
    check("5 a viewer who opens the log is refused (403)", refused.status_code == 403, refused.text[:200])

finish()
