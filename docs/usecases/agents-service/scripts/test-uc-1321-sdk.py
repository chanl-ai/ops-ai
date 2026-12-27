# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1321 every publish decision is in the audit log, sdk layer:
docs/usecases/agents-service/every-publish-decision-is-in-the.md, steps 6 and 7. The same two publishes asked for,
decided and read back with the Python SDK, by the builder, the reviewer and the team's admin. No model is called."""

from __future__ import annotations

import sys

from publish_trail import VIEW, WHY, expected, settled, two_agents_to_review
from usecase_harness import ROOT, check, finish, scratch

sys.path[:0] = [str(ROOT / "sdk" / "python" / "src"), str(ROOT / "scripts")]
import api_as
from ops_ai import OpsAI


def signed_in(role: str) -> OpsAI:
    urls = api_as.addresses("local")
    email, password = api_as.credentials("local", role)
    team = api_as.token("local", role, urls, fresh=True).get("team")
    return OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=team)


with scratch() as run, two_agents_to_review(run) as asked:
    with signed_in("builder") as james, signed_in("approver") as maya, signed_in("admin") as priya:
        ask = james.raw.agents.agents_request_publish
        yes, no = (ask(aid, {"version": 1}) for aid, _ in (asked.approved, asked.rejected))
        decide = maya.raw.agents.publish_requests_decide
        ended = [
            decide(yes["id"], {"decision": "approved"})["status"],
            decide(no["id"], {"decision": "rejected", "reason": WHY})["status"],
        ]
        check(
            "6 the SDK asks for both publishes, approves one and rejects one",
            [yes["status"], no["status"], *ended] == ["pending", "pending", "approved", "rejected"],
            ended,
        )
        seen = settled(asked, lambda: priya.raw.platform.audit_read(view=VIEW, page_size=200)["data"])
        check("7 the SDK reads every step back, who took it and why", seen == expected(asked), seen)

finish()
