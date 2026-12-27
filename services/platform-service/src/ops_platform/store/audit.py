"""Audit entries written in the same transaction as the change they record (I7).

`record` is what every platform write calls inside its own `tenant_tx`, so the entry and the change commit together or
not at all. `TeamNameAudit` is that mechanism behind ops_store's `AuditPort`, so the shared audit suite can prove it:
renaming a team is the change, and an entry the store refuses (None) fails the rename too.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_service_kit.http import Out
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListParams
from ops_store import Guarantee
from ops_store.listing import ListPage, list_page

from .tables import api_keys, audit_entries, members, sessions, teams, tenants, users
from .tenancy import TenantDb

# The console's action word for each platform action; the page filters and labels by these.
KIND = {
    "member.invite": "invited",
    "member.accept": "joined",
    "member.role": "role_changed",
    "member.remove": "deleted",
    "member.reinvite": "invited",
    "member.reinvite_accept": "joined",
    "signin.link": "created",
    "signin.unlink": "revoked",
    "key.create": "created",
    "key.revoke": "revoked",
    "auth.sign_in": "login",
    "auth.sign_out": "login",
    "auth.step_up": "login",
    "auth.refresh_reuse": "revoked",
    "auth.refresh_grace": "login",
    "auth.refresh_refused": "login",
    "team.rename": "edited",
    "team.create": "created",
    "team.archive": "edited",
    "team.restore": "edited",
    "team.leave": "deleted",
    "team.delete": "deleted",
    "workspace.rename": "edited",
    "workspace.teams": "edited",
    "workspace.transfer": "role_changed",
    "workspace.leave": "deleted",
    "workspace.close": "deleted",
    "workspace.restore": "edited",
    "workspace.purge": "deleted",
    "policy.set": "edited",
    "policy.reset": "edited",
    "access.check": "checked",
    "audit.export": "checked",
    "role.edit": "edited",
    "role.self_approval": "edited",
    "role.reset": "edited",
    "role.install_right": "edited",
    "role.create": "created",
    "role.rename": "edited",
    "role.delete": "deleted",
    "role.grant": "role_changed",
    "role.ungrant": "role_changed",
    "group.create": "created",
    "group.member_add": "role_changed",
    "group.member_remove": "role_changed",
    "group.delete": "deleted",
    "signin_secret.save": "edited",
    "signin_secret.delete": "deleted",
    "risk_project.created": "created",
    "risk_project.deleted": "deleted",
    "risk_project.evidence_exported": "checked",
    "risk_project.assessed": "edited",
    "risk_project.risk_level_set": "edited",
    # A question asked of AI Risk, counted for the per-person limit; the entry names the base asked, not the question.
    "risk.ask": "checked",
    # documents-service's entries, delivered by its relay with their own summary.
    "document.read": "read",
    "document.corrected": "edited",
    "document.confirmed": "approved",
    # Written by agents-service with each publish and each step of its request.
    "publish.requested": "requested",
    "publish.approved": "approved",
    "publish.rejected": "rejected",
    "publish.returned": "returned",
    "publish.withdrawn": "withdrawn",
    "publish.published": "published",
}

# Every route that changes a workspace or a team, and the audit action it writes in the same transaction. The
# route-table walk in tests/test_workspace_lifecycle.py fails on a changing route missing here or an action missing
# from KIND, so a new route says what it records before it ships.
ROUTE_ACTIONS: dict[tuple[str, str], str] = {
    ("POST", "/v1/settings/teams"): "team.create",
    ("PATCH", "/v1/settings/teams/{team_id}"): "team.rename",
    ("POST", "/v1/settings/teams/{team_id}/archive"): "team.archive",
    ("POST", "/v1/settings/teams/{team_id}/restore"): "team.restore",
    ("PATCH", "/v1/settings/workspace"): "workspace.rename",
    ("PUT", "/v1/settings/workspace-teams"): "workspace.teams",
    ("POST", "/v1/settings/members/invite"): "member.invite",
    ("POST", "/v1/settings/members/role"): "member.role",
    ("POST", "/v1/settings/members/delete"): "member.remove",
    ("POST", "/v1/settings/members/reinvite"): "member.reinvite",
    ("POST", "/v1/settings/members/unlink"): "signin.unlink",
    ("POST", "/v1/workspace/transfer"): "workspace.transfer",
    ("POST", "/v1/workspace/leave"): "workspace.leave",
    ("POST", "/v1/workspace/close"): "workspace.close",
    ("POST", "/v1/workspace/restore"): "workspace.restore",
    ("POST", "/v1/settings/teams/{team_id}/leave"): "team.leave",
    ("DELETE", "/v1/settings/teams/{team_id}"): "team.delete",
    ("PUT", "/v1/roles/{role_id}/permissions"): "role.edit",
    ("POST", "/v1/roles/{role_id}/reset"): "role.reset",
    ("POST", "/v1/roles"): "role.create",
    ("PATCH", "/v1/roles/{role_id}"): "role.rename",
    ("DELETE", "/v1/roles/{role_id}"): "role.delete",
    ("POST", "/v1/people/{person_id}/role-grants"): "role.grant",
    ("DELETE", "/v1/people/{person_id}/role-grants/{grant_id}"): "role.ungrant",
    ("PUT", "/v1/settings/sign-in/secrets/{name}"): "signin_secret.save",
    ("DELETE", "/v1/settings/sign-in/secrets/{name}"): "signin_secret.delete",
}

# Sign-ins, sign-outs and step-ups: most of an account's entries, so they have a view of their own and are left out of
# Changes, the page's first view, where the edits a person looks for would otherwise sit behind pages of them.
SIGN_INS = frozenset(a for a, k in KIND.items() if k == "login")

# The audit page's views, as the platform actions each holds. A view in EVERYTHING_BUT holds every action except the
# ones named.
EVERYTHING_BUT: dict[str, frozenset[str]] = {"changes": SIGN_INS | {"document.read"}}
VIEWS: dict[str, frozenset[str]] = {
    "sign_ins": SIGN_INS,
    "access": frozenset(a for a in KIND if a.startswith(("member.", "key.", "role."))),
    "deletions": frozenset(
        {
            "member.remove",
            "key.revoke",
            "team.delete",
            "workspace.close",
            "workspace.purge",
            "workspace.leave",
            "role.delete",
            "risk_project.deleted",
        }
    ),
    "publishes": frozenset(a for a in KIND if a.startswith("publish.")),
}


async def record(
    c: AsyncConnection,
    *,
    tenant_id: str,
    team_id: str | None,
    actor: str,
    action: str,
    target_kind: str,
    target_id: str,
    request_id: str,
    detail: Mapping[str, JsonValue] | None,
) -> None:
    """One entry, on the caller's connection so it shares the caller's transaction. `detail` must not be None: the
    column refuses null, so a write that cannot say what it did fails as a whole."""
    await c.execute(
        audit_entries.insert().values(
            id=new_id("aud"),
            tenant_id=tenant_id,
            team_id=team_id,
            actor=actor,
            action=action,
            target_kind=target_kind,
            target_id=target_id,
            request_id=request_id,
            at=now_iso(),
            detail=detail,
        )
    )


async def record_grants_ending(
    c: AsyncConnection,
    *,
    tenant_id: str,
    user_id: str,
    actor: str,
    by: str,
    request_id: str,
    team_id: str | None = None,
) -> None:
    """One `oauth.grant_ended` entry, in the grant's own team, for each assistant connection of the person still live,
    written before a caller ends those sessions. `by` says why: `admin` (removed from the team), `person` (left the
    workspace), `password_reset` or `group` (company sign-in removed them from a team). With `team_id`, only that
    team's connections, for a caller that ends only those."""
    where = [sessions.c.user_id == user_id, sessions.c.kind == "mcp", sessions.c.revoked_at.is_(None)]
    if team_id is not None:
        where.append(sessions.c.team_id == team_id)
    live = (await c.execute(sa.select(sessions.c.id, sessions.c.team_id, sessions.c.client_id).where(*where))).all()
    for sid, team, client in live:
        await record(
            c, tenant_id=tenant_id, team_id=team, actor=actor, action="oauth.grant_ended", target_kind="session",
            target_id=sid, request_id=request_id, detail={"by": by, "clientId": client},
        )  # fmt: skip


async def record_delivered(
    db: TenantDb, *, tenant_id: str, entry_id: str, team_id: str, actor: str, payload: dict[str, JsonValue]
) -> bool:
    """An entry another service recorded in its outbox (ops_store.audit), kept once by its id: a relay delivers at
    least once, so a second delivery writes nothing. A team this account does not hold (deleted since) is kept in the
    detail, with the entry held to the account. Returns whether it was written now."""
    async with db.tenant_tx(tenant_id) as c:
        if (await c.execute(sa.select(audit_entries.c.id).where(audit_entries.c.id == entry_id))).first():
            return False
        known = (await c.execute(sa.select(teams.c.id).where(teams.c.id == team_id))).first() is not None
        # A service names a person by email; kept as the person, so the page and an export say who.
        named = sa.and_(users.c.tenant_id == tenant_id, sa.func.lower(users.c.email) == actor.lower())
        person = (await c.execute(sa.select(users.c.id).where(named))).scalars().first()
        given = payload.get("detail")
        detail: dict[str, JsonValue] = dict(given) if isinstance(given, dict) else {}
        if not known:
            detail["teamId"] = team_id
        await c.execute(
            audit_entries.insert().values(
                id=entry_id,
                tenant_id=tenant_id,
                team_id=team_id if known else None,
                actor=person or actor,
                action=str(payload["action"]),
                target_kind=str(payload["targetKind"]),
                target_id=str(payload["targetId"]),
                request_id=str(payload.get("requestId") or entry_id),
                at=now_iso(),
                detail=detail,
            )
        )
    return True


class TeamNameAudit(TenantDb):
    """Conformance adapter: one tenant and team per entity id, renamed with an audited write."""

    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.TRANSACTION, Guarantee.RLS})

    def __init__(self, db: TenantDb, tenant_id: str) -> None:
        super().__init__(db)
        self.tenant_id = tenant_id

    @classmethod
    async def create(cls, url: str) -> TeamNameAudit:
        db = TenantDb.open(url)
        tenant_id = new_id("ten")
        # The tenants policy keys on the row's own id, so the new tenant is written as itself.
        async with db.tenant_tx(tenant_id) as c:
            await c.execute(
                tenants.insert().values(
                    id=tenant_id, name="conformance", status="active", allowed_domains=[], created_at=now_iso()
                )
            )
        return cls(db, tenant_id)

    async def apply(self, entity_id: str, value: str, entry: Mapping[str, JsonValue] | None) -> None:
        async with self.tenant_tx(self.tenant_id) as c:
            updated = await c.execute(
                teams.update().where(teams.c.id == entity_id).values(name=value, name_key=value.lower())
            )
            if updated.rowcount == 0:
                await c.execute(
                    teams.insert().values(
                        id=entity_id,
                        tenant_id=self.tenant_id,
                        name=value,
                        owner_groups=[],
                        scope="all",
                        created_at=now_iso(),
                    )
                )
            await record(
                c,
                tenant_id=self.tenant_id,
                team_id=entity_id,
                actor="conformance",
                action="team.rename",
                target_kind="team",
                target_id=entity_id,
                request_id=new_id("req"),
                detail=entry,
            )

    async def value(self, entity_id: str) -> str | None:
        async with self.tenant_tx(self.tenant_id) as c:
            return (await c.execute(sa.select(teams.c.name).where(teams.c.id == entity_id))).scalar()

    async def entries(self, entity_id: str) -> int:
        q = sa.select(sa.func.count()).select_from(audit_entries).where(audit_entries.c.target_id == entity_id)
        async with self.tenant_tx(self.tenant_id) as c:
            return int((await c.execute(q)).scalar_one())


def _seen(team_id: str, account: bool) -> sa.ColumnElement[bool]:
    """The team's entries, and with `account` the ones no team holds."""
    own = audit_entries.c.team_id == team_id
    if not account:
        return own
    return sa.or_(own, audit_entries.c.team_id.is_(None), audit_entries.c.team_id == "")


class AuditEntryRow(Out):
    """An entry with the names the page shows beside it; a name is None when its person, team or target is gone."""

    id: str
    tenant_id: str
    team_id: str | None
    actor: str
    action: str
    target_kind: str
    target_id: str
    request_id: str
    at: str
    detail: dict[str, JsonValue]
    actor_name: str | None
    actor_email: str | None
    team_name: str | None
    target_name: str | None


class AuditLog(TenantDb):
    """Reads one team's entries, newest first, and with `account` the entries no team holds (sign-in, membership: the
    account's own records). Never another team's."""

    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.RLS})

    async def page(
        self,
        tenant_id: str,
        team_id: str,
        *,
        account: bool = False,
        filters: dict[str, str | None],
        params: ListParams,
    ) -> tuple[ListPage, dict[tuple[str, str], int]]:
        """One page of the entries on the shared list contract, newest first then by id, and the entries per
        (action, target kind) the views and facets count, on one transaction. `filters` narrow the page only."""
        stmt, actor = _entries(team_id, account, filters)
        async with self.tenant_tx(tenant_id) as c:
            found = await list_page(
                c,
                stmt,
                params,
                search=[audit_entries.c.action, actor.c.name, actor.c.email],
                sortable={"at": audit_entries.c.at},
                default_sort=audit_entries.c.at.desc(),
            )
            counts = await _counts(c, team_id, account)
        return found, counts

    async def export(
        self, tenant_id: str, team_id: str, *, account: bool = False, filters: dict[str, str | None], limit: int
    ) -> list[AuditEntryRow] | None:
        """Every entry the same filters let through, newest first then by id, as the page orders them; None when
        more than `limit` match, read as `limit + 1` rows so a large log is never loaded to be refused."""
        stmt, _ = _entries(team_id, account, filters)
        stmt = stmt.order_by(audit_entries.c.at.desc(), audit_entries.c.id.desc()).limit(limit + 1)
        async with self.tenant_tx(tenant_id) as c:
            rows = [AuditEntryRow.model_validate(dict(r)) for r in (await c.execute(stmt)).mappings().all()]
        return None if len(rows) > limit else rows

    async def record_export(
        self,
        tenant_id: str,
        team_id: str,
        *,
        actor: str,
        request_id: str,
        detail: Mapping[str, JsonValue],
        action: str = "audit.export",
        target: tuple[str, str] | None = None,
    ) -> None:
        """The entry an export leaves, written after the file is read so the file never holds its own entry. `target`
        (kind, id) names the record a one-record export was about; the whole log's export names the team's log."""
        kind, target_id = target or ("audit_log", team_id)
        async with self.tenant_tx(tenant_id) as c:
            await record(
                c,
                tenant_id=tenant_id,
                team_id=team_id,
                actor=actor,
                action=action,
                target_kind=kind,
                target_id=target_id,
                request_id=request_id,
                detail=detail,
            )


def _entries(team_id: str, account: bool, filters: dict[str, str | None]) -> tuple[sa.Select[Any], Any]:
    """The entries a reader sees with `filters` applied, with the names each shows, and the actor alias a search
    reads. The page and the export use it, so a file holds what the page lists."""
    where: list[Any] = [_seen(team_id, account)]
    for column in ("action", "actor", "target_kind", "target_id"):
        if filters.get(column):
            where.append(audit_entries.c[column] == filters[column])
    if filters.get("view") in VIEWS:
        where.append(audit_entries.c.action.in_(sorted(VIEWS[str(filters["view"])])))
    if filters.get("view") in EVERYTHING_BUT:
        where.append(audit_entries.c.action.not_in(sorted(EVERYTHING_BUT[str(filters["view"])])))
    if filters.get("kind"):
        where.append(audit_entries.c.action.in_([a for a, k in KIND.items() if k == filters["kind"]]))
    if filters.get("from"):
        where.append(audit_entries.c.at >= filters["from"])
    if filters.get("to"):
        where.append(audit_entries.c.at < filters["to"])
    # Names are joined here so the page shows people and targets without a second request per row; an actor or
    # target removed since keeps its id and shows no name. audit_entries first: list_page pages by its id.
    actor, person, target = users.alias("actor_user"), users.alias("target_user"), audit_entries.c.target_kind
    # Another service's entry names its person by email, which is unique in the account; this service's own by id.
    named = sa.and_(
        actor.c.tenant_id == audit_entries.c.tenant_id,
        sa.or_(actor.c.id == audit_entries.c.actor, actor.c.email == audit_entries.c.actor),
    )
    joined = (
        audit_entries.outerjoin(actor, named)
        .outerjoin(teams, teams.c.id == audit_entries.c.team_id)
        .outerjoin(members, sa.and_(target == "member", members.c.id == audit_entries.c.target_id))
        .outerjoin(api_keys, sa.and_(target == "api_key", api_keys.c.id == audit_entries.c.target_id))
        # An access check is about a person: their name, so the line reads "Checked Maya Okafor's access".
        .outerjoin(person, sa.and_(target == "person", person.c.id == audit_entries.c.target_id))
    )
    stmt = (
        sa.select(
            audit_entries,
            actor.c.name.label("actor_name"),
            actor.c.email.label("actor_email"),
            teams.c.name.label("team_name"),
            sa.func.coalesce(members.c.email, api_keys.c.name, person.c.name).label("target_name"),
        )
        .select_from(joined)
        .where(*where)
    )
    return stmt, actor


async def _counts(c: AsyncConnection, team_id: str, account: bool) -> dict[tuple[str, str], int]:
    """Entries per (action, target kind): what the audit page's views and filters count."""
    q = (
        sa.select(audit_entries.c.action, audit_entries.c.target_kind, sa.func.count())
        .where(_seen(team_id, account))
        .group_by(audit_entries.c.action, audit_entries.c.target_kind)
    )
    return {(a, k): int(n) for a, k, n in (await c.execute(q)).all()}
