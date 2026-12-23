"""A risk project's register (`risk_entries`), owned by the project's team.

Each write checks the project in the same transaction and writes its audit entry there too, so the register, the
project's status and the audit log never disagree. A write to an approved project moves it to `changes_needed`: the
approval covered the register as it stood. The client names each new risk's id, so a retried create finds the risk it
saved instead of adding a second one.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_service_kit.http import ListPage
from ops_service_kit.listing import ListParams
from ops_store.dialect import locked
from ops_store.listing import list_page
from ops_store.team_scope import team_visible

from .audit import record
from .tables import risk_entries, risk_projects
from .tenancy import TenantDb

_P = risk_projects.c
_E = risk_entries.c


@dataclass(frozen=True)
class EntryRecord:
    id: str
    project_id: str
    title: str
    category: str
    likelihood: int
    impact: int
    residual_likelihood: int | None
    residual_impact: int | None
    inherent_score: int
    residual_score: int | None
    owner_user_id: str | None
    mitigation: str | None
    due_on: str | None
    status: str
    cause: str | None
    consequence: str | None
    origin: str
    draft_item_id: str | None
    revision: int
    created_by: str
    created_at: str
    updated_at: str
    closed_at: str | None = None
    closed_by: str | None = None


# What a create compares to decide whether a repeat is the same risk: everything the client sent.
_SENT = ("title", "category", "likelihood", "impact", "residual_likelihood", "residual_impact", "owner_user_id",
         "mitigation", "due_on", "cause", "consequence", "origin")  # fmt: skip
_COLUMNS = [getattr(_E, f.name) for f in fields(EntryRecord)]

Created = Literal["created", "same", "changed", "no_project"]
Changed = Literal["changed", "stale", "missing"]
# One column value a register change writes: text, a score, or null to clear it.
Column = str | int | None


@dataclass(frozen=True)
class OpenEntry:
    """An open risk as the portfolio counts it."""

    project_id: str
    category: str
    origin: str
    score: int
    due_on: str | None
    id: str = ""
    title: str = ""
    mitigation: str | None = None


@dataclass(frozen=True)
class Movement:
    """When one risk was opened and, if it has been, closed: the Portfolio's weekly trend reads these."""

    created_at: str
    closed_at: str | None


@dataclass(frozen=True)
class TeamEntry:
    """A risk on the team-wide register, with the name of the project it belongs to."""

    entry: EntryRecord
    project_name: str


_ON_PROJECT = sa.and_(_P.tenant_id == _E.tenant_id, _P.team_id == _E.team_id, _P.id == _E.project_id)
# The register scores and places a risk by its residual rating when both residual values are given, else by the
# inherent one; the band bounds match risk_register.BANDS.
_SCORE = sa.func.coalesce(_E.residual_score, _E.inherent_score)
_BAND = sa.case((_SCORE >= 15, "high"), (_SCORE >= 5, "medium"), else_="low")
_CELL = sa.func.concat(
    sa.cast(sa.func.coalesce(_E.residual_likelihood, _E.likelihood), sa.String(1)),
    "x",
    sa.cast(sa.func.coalesce(_E.residual_impact, _E.impact), sa.String(1)),
)
_TEAM_KEYS: dict[str, sa.ColumnElement[Any]] = {
    "projectId": _E.project_id,
    "category": _E.category,
    "origin": _E.origin,
    "status": _E.status,
    "band": _BAND,
    "owner": _E.owner_user_id,
    "cell": _CELL,
}


def _project_key(tenant_id: str, team_id: str, project_id: str) -> tuple[Any, ...]:
    return (_P.tenant_id == tenant_id, _P.team_id == team_id, _P.id == project_id, team_visible(risk_projects))


def _entry_key(tenant_id: str, team_id: str, project_id: str, entry_id: str) -> tuple[Any, ...]:
    return (
        _E.tenant_id == tenant_id,
        _E.team_id == team_id,
        _E.project_id == project_id,
        _E.id == entry_id,
        team_visible(risk_entries),
    )


async def _touch_project(c: AsyncConnection, key: tuple[Any, ...], at: str) -> str | None:
    """Locks the project for this write and moves an approved one to changes_needed; its name, or None when the team
    holds no such project. The approval time is cleared, as a rejection clears it, so a reopened project leaves the
    Portfolio's sign-off time until it is approved again."""
    row = (await c.execute(locked(sa.select(_P.name, _P.status).where(*key), risk_projects))).first()
    if row is None:
        return None
    if row[1] == "approved":
        await c.execute(
            risk_projects.update().where(*key).values(status="changes_needed", approved_at=None, updated_at=at)
        )
    return row[0]


class RiskEntries(TenantDb):
    async def of_project(self, tenant_id: str, team_id: str, project_id: str) -> list[EntryRecord] | None:
        """The project's risks, newest first; None when the team holds no such project."""
        async with self.team_tx(tenant_id, team_id) as c:
            held = (await c.execute(sa.select(_P.id).where(*_project_key(tenant_id, team_id, project_id)))).first()
            if held is None:
                return None
            rows = await c.execute(
                sa.select(*_COLUMNS)
                .where(_E.tenant_id == tenant_id, _E.team_id == team_id, _E.project_id == project_id,
                       team_visible(risk_entries))
                .order_by(_E.created_at.desc(), _E.id.desc())
            )  # fmt: skip
        return [EntryRecord(*r) for r in rows]

    async def page(
        self, tenant_id: str, team_id: str, project_id: str, params: ListParams
    ) -> ListPage[EntryRecord] | None:
        """One page of the project's risks on the shared list contract, newest first, searched by title; sortBy
        `status` descending lists open risks before closed ones, newest first in each. None when the team holds no
        such project."""
        async with self.team_tx(tenant_id, team_id) as c:
            held = (await c.execute(sa.select(_P.id).where(*_project_key(tenant_id, team_id, project_id)))).first()
            if held is None:
                return None
            page = await list_page(
                c,
                sa.select(*_COLUMNS).where(
                    _E.tenant_id == tenant_id, _E.team_id == team_id, _E.project_id == project_id,
                    team_visible(risk_entries),
                ),
                params,
                search=[_E.title],
                sortable={"status": _E.status},
                default_sort=_E.created_at.desc(),
            )  # fmt: skip
        return {**page, "data": [EntryRecord(**r) for r in page["data"]]}

    async def open_of_team(self, tenant_id: str, team_id: str, project_id: str | None = None) -> list[OpenEntry]:
        """Every open risk of the team's projects, or of one project (the hub reads only its own), scored as the
        register shows it: residual when rated, else inherent."""
        where = [_E.tenant_id == tenant_id, _E.team_id == team_id, _E.status == "open", team_visible(risk_entries)]
        if project_id is not None:
            where.append(_E.project_id == project_id)
        async with self.team_tx(tenant_id, team_id) as c:
            rows = await c.execute(
                sa.select(_E.project_id, _E.category, _E.origin,
                          sa.func.coalesce(_E.residual_score, _E.inherent_score), _E.due_on, _E.id, _E.title,
                          _E.mitigation)
                .where(*where)
            )  # fmt: skip
        return [OpenEntry(*r) for r in rows]

    async def movements_since(self, tenant_id: str, team_id: str, since: str) -> list[Movement]:
        """Every team risk opened or closed on or after `since` (an ISO date), for the weekly trend."""
        async with self.team_tx(tenant_id, team_id) as c:
            rows = await c.execute(
                sa.select(_E.created_at, _E.closed_at).where(
                    _E.tenant_id == tenant_id, _E.team_id == team_id, team_visible(risk_entries),
                    sa.or_(_E.created_at >= since, _E.closed_at >= since),
                )
            )  # fmt: skip
        return [Movement(*r) for r in rows]

    async def team_page(self, tenant_id: str, team_id: str, params: ListParams) -> ListPage[TeamEntry]:
        """One page of every risk of the team's projects on the shared list contract, newest first, searched by risk
        title or project name. Filters and facets: `projectId`, `category`, `origin`, `status`, `band`, `owner` and
        `cell` (`<likelihood>x<impact>`, residual when rated else inherent), so one read fills the register, its preset
        counts and its heat map. Sorts: `score` (residual when rated, else inherent), `dueOn`, `title`, `status`."""
        async with self.team_tx(tenant_id, team_id) as c:
            page = await list_page(
                c,
                sa.select(*_COLUMNS, _P.name.label("project_name"))
                .select_from(risk_entries.join(risk_projects, _ON_PROJECT))
                .where(_E.tenant_id == tenant_id, _E.team_id == team_id, team_visible(risk_entries),
                       team_visible(risk_projects)),
                params,
                search=[_E.title, _P.name],
                sortable={"score": _SCORE, "dueOn": _E.due_on, "title": _E.title, "status": _E.status},
                default_sort=_E.created_at.desc(),
                filters=_TEAM_KEYS,
                facets=_TEAM_KEYS,
            )  # fmt: skip
        rows = [TeamEntry(EntryRecord(**{k: v for k, v in r.items() if k != "project_name"}), r["project_name"])
                for r in page["data"]]  # fmt: skip
        return {**page, "data": rows}

    async def open_of_project(self, tenant_id: str, team_id: str, project_id: str) -> list[OpenEntry]:
        """The open risks of one project, read by open_of_team so both score alike."""
        return await self.open_of_team(tenant_id, team_id, project_id)

    async def create(
        self, tenant_id: str, team_id: str, e: EntryRecord, *, actor: str, request_id: str
    ) -> tuple[Created, EntryRecord | None]:
        """Saves the risk and its audit entry. A repeat of the same id answers `same` with the saved risk when every
        field the client sent matches, `changed` when one differs, and saves nothing either way."""
        async with self.team_tx(tenant_id, team_id) as c:
            held = await self._one(c, tenant_id, team_id, e.project_id, e.id)
            if held is not None:
                same = all(getattr(held, f) == getattr(e, f) for f in _SENT)
                return ("same" if same else "changed"), held
            name = await _touch_project(c, _project_key(tenant_id, team_id, e.project_id), e.created_at)
            if name is None:
                return "no_project", None
            await c.execute(risk_entries.insert().values(tenant_id=tenant_id, team_id=team_id, **e.__dict__))
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action="risk_entry.create",
                target_kind="risk_project", target_id=e.project_id, request_id=request_id,
                detail={"name": name, "riskId": e.id, "title": e.title, "origin": e.origin},
            )  # fmt: skip
        return "created", e

    async def change(
        self,
        tenant_id: str,
        team_id: str,
        project_id: str,
        entry_id: str,
        *,
        revision: int,
        values: dict[str, Column],
        at: str,
        actor: str,
        request_id: str,
        action: str = "risk_entry.update",
    ) -> tuple[Changed, EntryRecord | None]:
        """Writes `values` when `revision` is the saved one, with its audit entry; `stale` (with the saved risk) when
        another change came first, `missing` when the team holds no such project or risk."""
        async with self.team_tx(tenant_id, team_id) as c:
            held = await self._one(c, tenant_id, team_id, project_id, entry_id, lock=True)
            if held is None:
                return "missing", None
            if held.revision != revision:
                return "stale", held
            name = await _touch_project(c, _project_key(tenant_id, team_id, project_id), at)
            if name is None:
                return "missing", None
            done = replace(held, **values, revision=held.revision + 1, updated_at=at)
            await c.execute(
                risk_entries.update()
                .where(*_entry_key(tenant_id, team_id, project_id, entry_id))
                .values(**values, revision=done.revision, updated_at=at)
            )
            changed: list[JsonValue] = [*sorted(values)]
            detail: dict[str, JsonValue] = {"name": name, "riskId": entry_id, "fields": changed}
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action=action, target_kind="risk_project",
                target_id=project_id, request_id=request_id, detail=detail,
            )  # fmt: skip
        return "changed", done

    async def _one(
        self, c: AsyncConnection, tenant_id: str, team_id: str, project_id: str, entry_id: str, *, lock: bool = False
    ) -> EntryRecord | None:
        query = sa.select(*_COLUMNS).where(*_entry_key(tenant_id, team_id, project_id, entry_id))
        row = (await c.execute(locked(query, risk_entries) if lock else query)).first()
        return EntryRecord(*row) if row is not None else None  # pyright: ignore[reportArgumentType]
