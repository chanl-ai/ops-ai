"""Saved AI Risk projects (`risk_projects`), each owned by one team.

Every transaction is `team_tx(tenant, team)`, so the team policy on both databases shows and accepts only the acting
team's rows, and every query also carries `team_visible`. A project's create and its audit entry land in one
transaction; the insert runs in a savepoint, so a unique conflict (a name, a subject or an id another request saved
first) is answered as `ProjectConflict` and the request's connection stays usable.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, JsonValue
from sqlalchemy.exc import IntegrityError

from ops_service_kit.ids import now_iso
from ops_service_kit.listing import ListParams
from ops_store.listing import ListPage, list_page
from ops_store.rows import one
from ops_store.team_scope import team_visible

from .audit import record
from .tables import audit_entries, risk_projects, users
from .tenancy import TenantDb

# The audit action an AI Risk question writes; the per-person limit counts these.
ASK = "risk.ask"


class ProjectConflict(Exception):
    """Another row already holds this project's id, name or subject. `held` says which: "id" (the key, held in any team,
    or the base id), "name", "subject", or None when the refusal names no rule of this table."""

    def __init__(self, project_id: str, held: str | None) -> None:
        super().__init__(project_id)
        self.held = held


# A value an edit writes to one of a project's columns.
ColumnValue = str | bool | None


class StaleRevision(Exception):
    """The project was saved since the revision the edit was made on; `saved` is the revision it holds now."""

    def __init__(self, saved: int) -> None:
        super().__init__(saved)
        self.saved = saved


# The rule each constraint enforces, found by name in the driver's message; PostgreSQL and SQL Server both name it.
_HELD_BY = {
    "risk_projects_pkey": "id",
    "uq_risk_projects_kb": "id",
    "uq_risk_projects_name": "name",
    "ux_risk_projects_subject": "subject",
}


def _held_by(e: IntegrityError) -> str | None:
    said = str(e.orig)
    return next((held for name, held in _HELD_BY.items() if name in said), None)


@dataclass(frozen=True)
class RiskProjectRecord:
    id: str
    team_id: str
    name: str
    kind: str | None
    subject_kind: str | None
    subject_id: str | None
    business_line: str | None
    owner_user_id: str
    uses_ai: bool
    status: str
    residual: str | None
    kb_id: str
    revision: int
    created_by: str
    created_at: str
    updated_at: str
    # The AI inventory's fields; None when not given, and on every project saved before them.
    provider: str | None = None
    model: str | None = None
    version: str | None = None
    # Set by a sign-off request and by its approval; a change that reopens the project keeps the last approval time.
    sign_off_requested_at: str | None = None
    approved_at: str | None = None
    # Read with the row, never saved: the owner's name, or None once the person is no longer in the workspace.
    owner_name: str | None = None


_COLUMNS = [risk_projects.c[f] for f in RiskProjectRecord.__dataclass_fields__ if f != "owner_name"]
# The owner's name comes from the same statement; a person removed from the workspace has no row and reads None.
_WITH_OWNER = risk_projects.outerjoin(
    users, sa.and_(users.c.tenant_id == risk_projects.c.tenant_id, users.c.id == risk_projects.c.owner_user_id)
)


def _record(row: sa.Row[tuple[object, ...]]) -> RiskProjectRecord:
    return RiskProjectRecord(*row)  # pyright: ignore[reportArgumentType] - columns in the dataclass field order


@dataclass(frozen=True)
class Taken:
    """What already holds a new project's name or subject in the team: the project's name, or None."""

    name: str | None
    subject: str | None
    # The id of the project holding the subject, so a refusal can link to it.
    subject_project: str | None = None


_P = risk_projects.c
# The inventory's two derived values: a project with no residual is not rated yet (the Not assessed view), and one
# standing for an agent or workflow of this install was built here; any other was added by hand.
_LEVEL = sa.func.coalesce(_P.residual, "not_rated")
_SOURCE = sa.case((_P.subject_id.isnot(None), "built_here"), else_="added")
# Sorting by risk level puts critical first and a project with no level last.
_LEVEL_RANK = sa.case(
    (_P.residual == "critical", 0),
    (_P.residual == "high", 1),
    (_P.residual == "medium", 2),
    (_P.residual == "low", 3),
    else_=4,
)


class InventoryRow(BaseModel):
    """One inventory entry as the store reads it; `risk_level` is `not_rated` for a project with no residual."""

    id: str
    name: str
    kind: str | None
    source: str
    owner_user_id: str
    # None once the owner is no longer in the workspace.
    owner: str | None
    business_line: str | None
    provider: str | None
    model: str | None
    version: str | None
    risk_level: str
    status: str
    uses_ai: bool
    subject_kind: str | None
    subject_id: str | None
    created_at: str


class RiskProjects(TenantDb):
    def _inventory(self, tenant_id: str, team_id: str) -> sa.Select[*tuple[Any, ...]]:
        return (
            sa.select(
                _P.id,
                _P.name,
                _P.kind,
                _SOURCE.label("source"),
                _P.owner_user_id,
                users.c.name.label("owner"),
                _P.business_line,
                _P.provider,
                _P.model,
                _P.version,
                _LEVEL.label("risk_level"),
                _P.status,
                _P.uses_ai,
                _P.subject_kind,
                _P.subject_id,
                _P.created_at,
            )
            .select_from(_WITH_OWNER)
            .where(_P.tenant_id == tenant_id, _P.team_id == team_id, team_visible(risk_projects))
        )

    async def inventory(self, tenant_id: str, team_id: str, params: ListParams) -> ListPage[InventoryRow]:
        """The team's projects as AI inventory entries on the shared list contract: searched by name, filtered and
        counted by kind, provider, risk level (`not_rated` for none) and source, by name unless sorted by name or
        risk level."""
        async with self.team_tx(tenant_id, team_id) as c:
            page = await list_page(
                c,
                self._inventory(tenant_id, team_id),
                params,
                search=[_P.name],
                sortable={"name": _P.name_key, "riskLevel": _LEVEL_RANK},
                default_sort=_P.name_key.asc(),
                filters={"kind": _P.kind, "provider": _P.provider, "riskLevel": _LEVEL, "source": _SOURCE},
                facets={"kind": _P.kind, "provider": _P.provider, "riskLevel": _LEVEL, "source": _SOURCE},
            )
        return {**page, "data": [InventoryRow.model_validate(r) for r in page["data"]]}

    async def inventory_entry(self, tenant_id: str, team_id: str, project_id: str) -> InventoryRow | None:
        async with self.team_tx(tenant_id, team_id) as c:
            return await one(c, self._inventory(tenant_id, team_id).where(_P.id == project_id), InventoryRow)

    async def providers(
        self, tenant_id: str, team_id: str, *, search: str | None, ids: list[str], offset: int, limit: int
    ) -> list[str]:
        """Each provider the team's projects name, once, in order; `search` matches any part in any case."""
        q = (
            sa.select(_P.provider)
            .distinct()
            .where(
                _P.tenant_id == tenant_id,
                _P.team_id == team_id,
                team_visible(risk_projects),
                _P.provider.isnot(None),
            )
            .order_by(_P.provider)
        )
        if ids:
            q = q.where(_P.provider.in_(ids))
        elif search:
            q = q.where(sa.func.lower(_P.provider).like(f"%{search.strip().lower()}%"))
        async with self.team_tx(tenant_id, team_id) as c:
            return [str(r[0]) for r in await c.execute(q.offset(offset).limit(limit))]

    async def one(self, tenant_id: str, team_id: str, project_id: str) -> RiskProjectRecord | None:
        async with self.team_tx(tenant_id, team_id) as c:
            row = (
                await c.execute(
                    sa.select(*_COLUMNS, users.c.name)
                    .select_from(_WITH_OWNER)
                    .where(
                        risk_projects.c.tenant_id == tenant_id,
                        risk_projects.c.team_id == team_id,
                        risk_projects.c.id == project_id,
                        team_visible(risk_projects),
                    )
                )
            ).first()
        return _record(row) if row is not None else None

    async def of_team(self, tenant_id: str, team_id: str) -> list[RiskProjectRecord]:
        """Every project of the team, in one statement; the portfolio orders them."""
        async with self.team_tx(tenant_id, team_id) as c:
            found = await c.execute(
                sa.select(*_COLUMNS, users.c.name)
                .select_from(_WITH_OWNER)
                .where(
                    risk_projects.c.tenant_id == tenant_id,
                    risk_projects.c.team_id == team_id,
                    team_visible(risk_projects),
                )
                .order_by(risk_projects.c.name_key)
            )
            return [_record(r) for r in found]

    async def taken(
        self, tenant_id: str, team_id: str, name: str, subject: tuple[str, str] | None, *, other_than: str | None = None
    ) -> Taken:
        """The projects already holding `name` (any case) or `subject` in the team, in one statement; an edit passes
        its own project as `other_than`, so a project never clashes with itself."""
        held = risk_projects.c.name_key == name.lower()
        if subject is not None:
            held = sa.or_(
                held, sa.and_(risk_projects.c.subject_kind == subject[0], risk_projects.c.subject_id == subject[1])
            )
        async with self.team_tx(tenant_id, team_id) as c:
            found = (
                await c.execute(
                    sa.select(
                        risk_projects.c.id,
                        risk_projects.c.name,
                        risk_projects.c.name_key,
                        risk_projects.c.subject_kind,
                        risk_projects.c.subject_id,
                    ).where(
                        risk_projects.c.tenant_id == tenant_id,
                        risk_projects.c.team_id == team_id,
                        team_visible(risk_projects),
                        held,
                        *([risk_projects.c.id != other_than] if other_than is not None else []),
                    )
                )
            ).all()
        by_name = next((str(r.name) for r in found if r.name_key == name.lower()), None)
        holder = next((r for r in found if subject is not None and (r.subject_kind, r.subject_id) == subject), None)
        return Taken(by_name, str(holder.name) if holder else None, str(holder.id) if holder else None)

    async def holding(
        self, tenant_id: str, team_id: str, subjects: list[tuple[str, str]]
    ) -> dict[tuple[str, str], tuple[str, str]]:
        """Each (kind, id) of `subjects` already a project in the team, with that project's id and name."""
        if not subjects:
            return {}
        # One OR of pairs, not a row IN: SQL Server has no row-value IN. A page holds at most 50 subjects.
        pairs = sa.or_(
            *(sa.and_(risk_projects.c.subject_kind == k, risk_projects.c.subject_id == i) for k, i in subjects)
        )
        async with self.team_tx(tenant_id, team_id) as c:
            found = await c.execute(
                sa.select(
                    risk_projects.c.subject_kind, risk_projects.c.subject_id, risk_projects.c.id, risk_projects.c.name
                ).where(
                    risk_projects.c.tenant_id == tenant_id,
                    risk_projects.c.team_id == team_id,
                    team_visible(risk_projects),
                    pairs,
                )
            )
            return {(str(r.subject_kind), str(r.subject_id)): (str(r.id), str(r.name)) for r in found}

    async def update(
        self,
        tenant_id: str,
        team_id: str,
        project_id: str,
        changes: Mapping[str, ColumnValue],
        *,
        revision: int,
        actor: str,
        request_id: str,
        detail: Mapping[str, JsonValue],
    ) -> RiskProjectRecord | None:
        """Saves `changes` (column to value) on the project at `revision` and its audit entry together, and answers the
        project as saved; None when the team has no such project. StaleRevision when it was saved since `revision`,
        ProjectConflict when another project holds the new name or subject."""
        values = dict(changes)
        if "name" in values:
            values["name_key"] = str(values["name"]).lower()
        at = (
            risk_projects.c.tenant_id == tenant_id,
            risk_projects.c.team_id == team_id,
            risk_projects.c.id == project_id,
            team_visible(risk_projects),
        )
        async with self.team_tx(tenant_id, team_id) as c:
            try:
                async with self.attempt(c):
                    done = await c.execute(
                        risk_projects.update()
                        .where(*at, risk_projects.c.revision == revision)
                        .values(**values, revision=revision + 1, updated_at=now_iso())
                    )
            except IntegrityError as e:
                held = _held_by(e)
                if held is None:
                    raise
                raise ProjectConflict(project_id, held) from e
            if done.rowcount == 0:
                saved = (await c.execute(sa.select(risk_projects.c.revision).where(*at))).scalar()
                if saved is None:
                    return None
                raise StaleRevision(int(saved))
            await record(
                c,
                tenant_id=tenant_id,
                team_id=team_id,
                actor=actor,
                action="risk_project.updated",
                target_kind="risk_project",
                target_id=project_id,
                request_id=request_id,
                detail=detail,
            )
        return await self.one(tenant_id, team_id, project_id)

    async def note_ask(
        self,
        tenant_id: str,
        team_id: str,
        *,
        actor: str,
        target: tuple[str, str],
        since: str,
        most: int,
        request_id: str,
        count: int = 1,
    ) -> str | None:
        """Writes `count` `risk.ask` entries for `target` (kind, id), one per question, unless that would take the
        person past `most` since `since`; then returns the oldest of their entries' times (or `since` when they have
        none), which says when the next one is allowed. The count and the writes share one transaction; two Asks at
        the same moment may both pass, one over the limit."""
        e = audit_entries.c
        async with self.team_tx(tenant_id, team_id) as c:
            recent = (
                await c.execute(
                    sa.select(e.at)
                    .where(e.tenant_id == tenant_id, e.at >= since, e.actor == actor, e.action == ASK)
                    .order_by(e.at)
                    .limit(most)
                )
            ).all()
            if len(recent) + count > most:
                return str(recent[0][0]) if recent else since
            for _ in range(count):
                await record(
                    c,
                    tenant_id=tenant_id,
                    team_id=team_id,
                    actor=actor,
                    action=ASK,
                    target_kind=target[0],
                    target_id=target[1],
                    request_id=request_id,
                    detail={},
                )
        return None

    async def delete(self, tenant_id: str, team_id: str, project_id: str, *, actor: str, request_id: str) -> bool:
        """Removes the team's project and writes its audit entry together; False when the team holds no such project."""
        key = (
            risk_projects.c.tenant_id == tenant_id,
            risk_projects.c.team_id == team_id,
            risk_projects.c.id == project_id,
            team_visible(risk_projects),
        )
        async with self.team_tx(tenant_id, team_id) as c:
            # Read, then deleted only while it is still there: two deletes at once write one entry.
            gone = (await c.execute(sa.select(risk_projects.c.name, risk_projects.c.kb_id).where(*key))).first()
            if gone is None or (await c.execute(risk_projects.delete().where(*key))).rowcount != 1:
                return False
            await record(
                c,
                tenant_id=tenant_id,
                team_id=team_id,
                actor=actor,
                action="risk_project.deleted",
                target_kind="risk_project",
                target_id=project_id,
                request_id=request_id,
                detail={"name": gone[0], "kbId": gone[1]},
            )
        return True

    async def insert(self, tenant_id: str, p: RiskProjectRecord, *, actor: str, request_id: str) -> None:
        """Saves `p` and its audit entry together. ProjectConflict when a row already holds its id, name or subject."""
        async with self.team_tx(tenant_id, p.team_id) as c:
            try:
                async with self.attempt(c):
                    await c.execute(
                        risk_projects.insert().values(
                            tenant_id=tenant_id,
                            name_key=p.name.lower(),
                            **{k: v for k, v in p.__dict__.items() if k != "owner_name"},
                        )
                    )
            except IntegrityError as e:
                held = _held_by(e)
                if held is None:
                    # A rule this table does not own (the team row gone mid-request): not a clash the person can fix.
                    raise
                raise ProjectConflict(p.id, held) from e
            await record(
                c,
                tenant_id=tenant_id,
                team_id=p.team_id,
                actor=actor,
                action="risk_project.created",
                target_kind="risk_project",
                target_id=p.id,
                request_id=request_id,
                detail={"name": p.name, "kind": p.kind, "kbId": p.kb_id},
            )
