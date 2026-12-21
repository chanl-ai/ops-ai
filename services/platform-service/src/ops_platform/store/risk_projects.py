"""Saved AI Risk projects (`risk_projects`), each owned by one team.

Every transaction is `team_tx(tenant, team)`, so the team policy on both databases shows and accepts only the acting
team's rows, and every query also carries `team_visible`. A project's create and its audit entry land in one
transaction; the insert runs in a savepoint, so a unique conflict (a name, a subject or an id another request saved
first) is answered as `ProjectConflict` and the request's connection stays usable.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError

from ops_service_kit.ids import now_iso
from ops_store.team_scope import team_visible

from .audit import record
from .tables import risk_projects, users
from .tenancy import TenantDb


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


class RiskProjects(TenantDb):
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
