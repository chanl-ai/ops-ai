"""The service events a tool module's reviews are reported with (on the outbox): each starts the system
workflow that waits for a person in Human Tasks and then applies the decision through the gateway. tools-service
never opens a review in agents-service itself.

The payload carries everything the reviewer's sheet draws, fixed when the request is made, so a module edited
afterwards does not change what was asked."""

from __future__ import annotations

from datetime import datetime
from typing import TypedDict

from ops_access.platform_events import POLICY_CHANGED

from ..store.modules import Module, Operation, ServiceEvent

ACCESS_REQUESTED = "tool_access.requested"
# An open request taken back: agents-service closes the task that waits for its decision.
ACCESS_REVOKED = "tool_access.revoked"
# The platform tool the access request's system workflow applies its decision with, run in this gateway (tools.py).
APPLY_ACCESS = "apply_tool_access"
# The platform tool the risk_review system workflow hands an AI Risk review's decision back with (tools.py), to
# platform-service's decision route.
APPLY_RISK_REVIEW = "apply_risk_review"
# Each system-only tool and the one system workflow that may call it: a team's own workflow, even one whose review a
# person approved, is refused, so no workflow but the platform's grants access, publishes a version or decides an
# AI Risk review.
SYSTEM_TOOLS: dict[str, str] = {APPLY_ACCESS: "tool_access_request", APPLY_RISK_REVIEW: "risk_review"}


class AccessModule(TypedDict):
    id: str
    tenant_id: str
    display_name: str


class AccessRequest(TypedDict):
    """The columns of an approval an access request event reads."""

    id: str
    workflow_id: str
    workflow_name: str
    operations: list[str]
    environment: str
    expires_at: datetime | None
    justification: str
    decider_team: str | None
    requested_by: str
    requested_by_email: str | None


def access_event(m: AccessModule, a: AccessRequest) -> ServiceEvent:
    """A workflow's request for the module's operations, for the team that decides it. The asker may be in no such team,
    so the event names no actor: its run would ask for a token for them there. The payload says who asked."""
    expires = a.get("expires_at")
    return {
        "tenant_id": m["tenant_id"],
        "team_id": a["decider_team"],
        "name": ACCESS_REQUESTED,
        "key": a["id"],
        "actor": None,
        "payload": {
            "moduleId": m["id"],
            "moduleName": m["display_name"],
            "approvalId": a["id"],
            "workflowId": a["workflow_id"],
            "workflowName": a["workflow_name"],
            "operations": list(a["operations"]),
            "environment": a["environment"],
            "expiresAt": expires.isoformat() if expires is not None else None,
            "justification": a["justification"],
            "deciderTeam": a["decider_team"],
            "requestedBy": a["requested_by"],
            # The review step reads it as who requested (requestedBy) and refuses them as decider, like the apply step.
            "requestedByEmail": a.get("requested_by_email"),
        },
    }


def access_revoked_event(m: AccessModule, a: AccessRequest) -> ServiceEvent:
    """The request's task is for no one any more. Keyed like the request, for the team it waits in."""
    return {
        "tenant_id": m["tenant_id"],
        "team_id": a["decider_team"],
        "name": ACCESS_REVOKED,
        "key": a["id"],
        "actor": None,
        "payload": {"moduleId": m["id"], "approvalId": a["id"]},
    }


def policy_changed_event(m: Module, o: Operation, team_id: str, actor: str | None) -> ServiceEvent:
    """A tool's own approval answer changed, for the team that edited it. agents-service keeps each team's tool list
    for up to 30 s and the list carries every write's answer, so it drops the list when it hears this, as it does for
    a team's appChanges (platform-service sends that one). The key repeats for a retry of the same save only."""
    return {
        "tenant_id": m["tenant_id"],
        "team_id": team_id,
        "name": POLICY_CHANGED,
        "key": f"tool:{o['name']}:{m['id']}:{m['revision']}",
        "actor": actor,
        "payload": {"key": f"tool:{o['name']}"},
    }
