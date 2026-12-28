"""Reading the audit log (I7): admins only, their team's entries, or every entry in the tenant when the team's scope
is `all` (the platform team). Entries are written by each store in the transaction of the write they record."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, replace
from typing import Literal, TypedDict

from pydantic import JsonValue

from ops_access import ANY_TEAM
from ops_access.catalogue import BUILTIN_ROLES, MEMBER_ROLE_TO_BUILTIN
from ops_service_kit.errors import Forbidden, Unprocessable
from ops_service_kit.http import Json, PageJSON
from ops_service_kit.ids import now_iso
from ops_service_kit.listing import ListParams

from .risk_intake import UNRATED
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
        "member.invite": lambda: f"Invited {email} {'again ' if d.get('renewed') else ''}as {role('role')}",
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
        "audit.export": lambda: (
            f"Exported {d.get('rows')} audit entries as " + ("JSON lines" if d.get("format") == "jsonl" else "CSV")
        ),
        "risk_project.evidence_exported": lambda: (
            f"Downloaded the evidence of {d.get('name') or target}: {d.get('rows')} audit entries, "
            + (f"{d.get('documents')} documents" if d.get("documents") is not None else "no documents list")
        ),
        "risk_project.created": lambda: f"Added the risk project {d.get('name') or target}",
        "risk_project.deleted": lambda: f"Deleted the risk project {d.get('name') or target}",
        "risk_project.assessed": lambda: (
            f"Assessed {d.get('name') or target}: {d.get('level')} risk from {d.get('points')} points"
            + (f"; the level set by hand stays {d['keptLevel']}" if d.get("keptLevel") else "")
        ),
        "risk_project.risk_level_set": lambda: (
            f"Set the risk level of {d.get('name') or target} from {d.get('from') or UNRATED[1]} to {d.get('to')}"
            f" by hand: {d.get('reason')}"
        ),
        "risk.ask": lambda: (
            "Asked AI Risk a question about a risk project"
            if row.target_kind == "risk_project"
            else "Asked AI Risk a question of the policy library"
        ),
        "access.check": lambda: (
            f"Checked {target}'s access to {words(d.get('action'))} on {words(d.get('area'))}: "
            + ("allowed" if d.get("allowed") else "refused")
        ),
    }
    line = lines.get(row.action)
    # Another service's entry carries its own line (ops_store.audit), since only that service can word its action.
    return line() if line else str(d.get("summary") or row.action)


# The most entries one export holds; past it the export is refused and the reader narrows the dates.
EXPORT_LIMIT = 50_000
# The columns of every export, in this order: when, who, what they did and to what, and the request to trace it by.
EXPORT_COLUMNS = (
    "at", "actorName", "actorEmail", "summary", "action", "targetKind", "targetName", "team", "requestId", "id",
)  # fmt: skip
ExportFormat = Literal["csv", "jsonl"]


def _cell(value: object) -> str:
    """A CSV cell that a spreadsheet shows as text: one opening with =, +, -, @, a tab or a return would run as a
    formula, so it gains a leading quote. Names and summaries hold what people typed."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


@dataclass(frozen=True)
class AuditExport:
    """One export: the file's name, its media type and its text."""

    filename: str
    media_type: str
    body: str


class AuditPage(TypedDict):
    """One page of the Audit page's entries, with its facets and the count of each view."""

    data: list[Json]
    pagination: PageJSON
    facets: dict[str, dict[str, int]]
    viewCounts: dict[str, int]


def _target_name(row: AuditEntryRow) -> str | None:
    """The target's name read here, else the one the service that wrote the entry gave with it."""
    given = row.detail.get("name")
    return row.target_name or (given if isinstance(given, str) else None)


def _reason(row: AuditEntryRow) -> str | None:
    """The reason the entry holds in its detail, which the same readers get, so it widens nobody's view."""
    given = row.detail.get("reason")
    return given if isinstance(given, str) and given else None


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
        "reason": _reason(row),
        "targetKind": row.target_kind,
        "targetId": "" if withheld else row.target_id,
        "targetName": (row.actor_name or row.actor_email or row.actor) if withheld else _target_name(row),
        "requestId": row.request_id,
        "at": row.at,
        "detail": row.detail,
    }


def _too_many() -> Unprocessable:
    return Unprocessable(
        f"That is too many entries to export at once. The limit is {EXPORT_LIMIT:,}. Narrow the date range and try "
        "again.",
        code="export_too_large",
        details={"limit": EXPORT_LIMIT},
    )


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

    async def export(self, actor: Actor, filters: dict[str, str | None], fmt: ExportFormat) -> AuditExport:
        """Every entry the page's filters let through, as one file; 422 `export_too_large` past EXPORT_LIMIT."""
        await self.members.require_admin(actor, "audit", "view")
        account = await self._account_admin(actor)
        rows = await self.log.export(
            actor.tenant_id, actor.team_id, account=account, filters=filters, limit=EXPORT_LIMIT
        )
        if rows is None:
            raise _too_many()
        # Every export is itself audited, as rivals do: who took the log out, which part and how much of it.
        chosen: dict[str, JsonValue] = {k: v for k, v in filters.items() if v and not (k == "view" and v == "all")}
        detail: dict[str, JsonValue] = {"format": fmt, "rows": len(rows), "filters": chosen}
        await self.log.record_export(
            actor.tenant_id, actor.team_id, actor=actor.user_id, request_id=actor.request_id, detail=detail
        )
        entries = [shown(r) for r in rows]
        name = f"audit-log-{now_iso()[:10]}.{fmt}"
        if fmt == "jsonl":
            body = "".join(json.dumps({k: e[k] for k in EXPORT_COLUMNS}, ensure_ascii=False) + "\n" for e in entries)
            return AuditExport(name, "application/x-ndjson", body)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(EXPORT_COLUMNS)
        writer.writerows([_cell(e[k]) for k in EXPORT_COLUMNS] for e in entries)
        return AuditExport(name, "text/csv", out.getvalue())

    async def require_view(self, actor: Actor) -> None:
        """403 `admin_required` without audit view in the acting team, as the Audit page refuses."""
        await self.members.require_admin(actor, "audit", "view")

    async def about(self, actor: Actor, kind: str, target_id: str) -> list[Json]:
        """Every entry of the acting team about one record, newest first, as the Audit page shows them. Only the
        team's own, even for an account admin: entries no team holds include ones kept from a deleted team. Audit
        view, as for the page; 422 `export_too_large` past EXPORT_LIMIT. Writes no entry: `record_about` does,
        after the caller's file is read."""
        await self.require_view(actor)
        filters: dict[str, str | None] = {"target_kind": kind, "target_id": target_id}
        rows = await self.log.export(actor.tenant_id, actor.team_id, account=False, filters=filters, limit=EXPORT_LIMIT)
        if rows is None:
            raise Unprocessable(
                f"This record has more than {EXPORT_LIMIT:,} audit entries, too many for one evidence file. Export "
                "them from Audit log with a date range.",
                code="export_too_large",
                details={"limit": EXPORT_LIMIT},
            )
        return [shown(r) for r in rows]

    async def record_about(
        self, actor: Actor, action: str, kind: str, target_id: str, detail: dict[str, JsonValue]
    ) -> None:
        await self.log.record_export(
            actor.tenant_id,
            actor.team_id,
            actor=actor.user_id,
            request_id=actor.request_id,
            detail=detail,
            action=action,
            target=(kind, target_id),
        )
