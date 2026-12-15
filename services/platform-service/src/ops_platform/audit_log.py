"""Reading the audit log (I7): admins only, their team's entries, or every entry in the tenant when the team's scope
is `all` (the platform team). Entries are written by each store in the transaction of the write they record."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TypedDict

from ops_access import ANY_TEAM
from ops_access.catalogue import BUILTIN_ROLES, MEMBER_ROLE_TO_BUILTIN
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json, PageJSON
from ops_service_kit.listing import ListParams

from .store.audit import EVERYTHING_BUT, KIND, VIEWS, AuditEntryRow, AuditLog
from .store.members import Actor, TeamStore
from .teams import Members

# A stored membership role as people read it: its built-in role's name, so `approver` reads "reviewer" and
# `chat_user` reads "chat user" (roles-and-permissions, open question 1).
_NAMES = {r.id: r.name.lower() for r in BUILTIN_ROLES}
ROLE_LABEL = {member: _NAMES[builtin] for member, builtin in MEMBER_ROLE_TO_BUILTIN.items()}


def words(key: object) -> str:
    """A catalogue key read as words: `api_keys` is "api keys"."""
    return str(key or "").replace("_", " ")


# How a sign-in started (the session's auth_method), as the end of its summary line.
SIGN_IN_HOW = {
    "password": " with a password",
    "oidc": " with single sign-on",
    "saml": " with single sign-on",
    "invite": " from an invitation",
    "dev": " with development sign-in",
}


def summary(row: AuditEntryRow) -> str:
    """One line a person reads, from the action and its detail."""
    d = row.detail
    target = str(row.target_name or row.target_id)
    email = str(d.get("email", target))

    def role(key: str) -> str:
        return ROLE_LABEL.get(str(d.get(key)), str(d.get(key)))

    lines = {
        "member.invite": lambda: f"Invited {email} as {role('role')}",
        "member.accept": lambda: f"{email} accepted the invitation and joined",
        "member.role": lambda: f"Changed {target}'s role from {role('from')} to {role('to')}",
        "member.remove": lambda: f"Removed {target}",
        "key.create": lambda: f"Created API key {target}",
        "key.revoke": lambda: f"Revoked API key {target}",
        "auth.sign_in": lambda: f"Signed in{SIGN_IN_HOW.get(str(d.get('authMethod')), '')}",
        "auth.sign_out": lambda: "Signed out",
        "auth.step_up": lambda: "Signed in again to confirm a decision",
        "auth.refresh_reuse": lambda: "A reused sign-in token ended every session",
        "auth.refresh_grace": lambda: "Renewed the session with the sign-in token it had just replaced",
        "auth.refresh_refused": lambda: "Refused a renewal whose sign-in token was not this session's",
        "team.rename": lambda: f"Renamed the team to {d.get('to', target)}",
        "team.create": lambda: f"Created the team {d.get('name', target)}",
        "team.archive": lambda: f"Archived the team {target}",
        "team.restore": lambda: f"Restored the team {target}",
        "team.leave": lambda: "Left the team",
        "team.delete": lambda: f"Deleted the team {target}",
        "workspace.rename": lambda: f"Renamed the workspace to {d.get('to', target)}",
        "workspace.teams": lambda: "Changed the workspace's security and default teams",
        "workspace.transfer": lambda: "Transferred the workspace to another account admin",
        "workspace.leave": lambda: "Left the workspace",
        "workspace.close": lambda: "Deleted the workspace; it can be restored until its records are removed",
        "workspace.restore": lambda: "Restored the workspace",
        "workspace.purge": lambda: "Removed the closed workspace's records",
        "access.check": lambda: (
            f"Checked {target}'s access to {words(d.get('action'))} on {words(d.get('area'))}: "
            + ("allowed" if d.get("allowed") else "refused")
        ),
    }
    line = lines.get(row.action)
    # Another service's entry carries its own line (ops_store.audit), since only that service can word its action.
    return line() if line else str(d.get("summary") or row.action)


class AuditPage(TypedDict):
    """One page of the Audit page's entries, with its facets and the count of each view."""

    data: list[Json]
    pagination: PageJSON
    facets: dict[str, dict[str, int]]
    viewCounts: dict[str, int]


def shown(row: AuditEntryRow) -> Json:
    # A session id is what a refresh token names its session by, and the audit page is read by people other than the
    # session's owner, so a session entry names its person instead: the console shows `targetName ?? targetId`.
    withheld = row.target_kind == "session"
    return {
        "id": row.id,
        "teamId": row.team_id,
        "team": row.team_name,
        "actor": row.actor,
        "actorName": row.actor_name,
        "actorEmail": row.actor_email,
        "action": row.action,
        "kind": KIND.get(row.action, "edited"),
        "summary": summary(row),
        "targetKind": row.target_kind,
        "targetId": "" if withheld else row.target_id,
        "targetName": (row.actor_name or row.actor_email or row.actor) if withheld else row.target_name,
        "requestId": row.request_id,
        "at": row.at,
        "detail": row.detail,
    }


@dataclass
class AuditReader:
    log: AuditLog
    teams: TeamStore
    members: Members

    async def _account_admin(self, actor: Actor) -> bool:
        try:
            await self.members.require_admin(replace(actor, team_id=ANY_TEAM), "audit", "view")
        except Forbidden:
            return False
        return True

    async def page(self, actor: Actor, filters: dict[str, str | None], params: ListParams) -> AuditPage:
        await self.members.require_admin(actor, "audit", "view")
        # The acting team's entries; the account's own (no team) only for whoever reads audit in every team, the
        # account admin. No team reads another team's.
        account = await self._account_admin(actor)
        found, counts = await self.log.page(
            actor.tenant_id, actor.team_id, account=account, filters=filters, params=params
        )
        kinds: dict[str, int] = {}
        targets: dict[str, int] = {}
        for (action, target), n in counts.items():
            kinds[KIND.get(action, "edited")] = kinds.get(KIND.get(action, "edited"), 0) + n
            targets[target] = targets.get(target, 0) + n
        views = {v: sum(n for (a, _), n in counts.items() if a in actions) for v, actions in VIEWS.items()}
        views |= {v: sum(n for (a, _), n in counts.items() if a not in left) for v, left in EVERYTHING_BUT.items()}
        return {
            "data": [shown(AuditEntryRow.model_validate(r)) for r in found["data"]],
            "pagination": found["pagination"],
            "facets": {"action": kinds, "targetType": targets},
            "viewCounts": {"all": sum(counts.values()), **views},
        }
