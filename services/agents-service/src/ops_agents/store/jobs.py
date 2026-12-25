"""Workflow runs as background jobs (`GET /v1/jobs`), read from `engine_runs`: a page newest first, and the counts of
every run the list covers, both from the database. Reading a run as a job changes nothing about it."""

from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, ClassVar

import sqlalchemy as sa

from ops_engine.store import RETRY_PREFIX, TERMINAL
from ops_engine.store.tables import engine_definitions, engine_runs, engine_steps, engine_work
from ops_service_kit.http import Json, Out, page_window
from ops_service_kit.ids import now_iso
from ops_service_kit.jobs import JobKind, JobsParams, JobState
from ops_store import Guarantee, isolation
from ops_store.rows import one, rows
from ops_store.search import contains
from ops_store.team_scope import any_team, team_visible

from .tenancy import JOBS_EVERY_TEAM, RuntimeStore, current_tenant

# Why the list reads past the acting team; the route checked activity.view in every team first.
EVERY_TEAM = "a person who reads activity in every team lists every team's jobs"
KIND: JobKind = "workflow_run"
# Each status of a run (`engine_runs.status`) as a job's state.
STATE_OF: dict[str, JobState] = {
    "queued": "waiting",
    "waiting": "waiting",
    "running": "running",
    "stuck": "stuck",
    "succeeded": "done",
    "failed": "failed",
    "cancelled": "cancelled",
}


class JobRun(Out):
    """What a job says of its run: no input, output or error text is read."""

    id: str
    team_id: str
    workflow_id: str
    # None when the version has no name or is gone.
    workflow_name: str | None
    status: str
    waiting: Json | None
    failure: Json | None
    created_by: str
    started_via: str | None
    created_at: str
    # When its first step started; None while no worker has taken it.
    started_at: str | None
    finished_at: str | None
    # How often it was tried again (Retry or Redrive).
    retries: int


@dataclass(frozen=True)
class JobRuns:
    rows: list[JobRun]
    total: int
    page: int
    by_state: dict[str, int]


class JobRunStore(RuntimeStore):
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.TRANSACTION, Guarantee.RLS})

    async def page(self, q: JobsParams, *, workflow_id: str | None = None, every_team: bool = False) -> JobRuns:
        """The acting team's runs (`every_team`: the tenant's; the caller checked the right to it), only
        `workflow_id`'s when given. An unfinished run is always listed, a finished one from `since` on. `by_state`
        leaves the state and kind filters out; `total` counts under all of them."""
        r, d = engine_runs, engine_definitions
        # A run that ended before finish times were kept has only the time it last changed.
        ended = sa.func.coalesce(r.c.finished_at, r.c.updated_at)
        where = [
            r.c.tenant_id == current_tenant(),
            any_team(r, EVERY_TEAM) if every_team else team_visible(r),
            sa.or_(r.c.status.not_in(TERMINAL), ended >= q.finished_since(now_iso())),
        ]
        if workflow_id is not None:
            where.append(r.c.workflow_id == workflow_id)
        if words := (q.search or "").strip():
            where.append(sa.or_(contains(d.c.name, words), contains(r.c.id, words)))
        counted = sa.select(r.c.status, sa.func.count()).select_from(_named(r)).where(*where).group_by(r.c.status)
        wanted = [s for s, state in STATE_OF.items() if not q.state or state in q.state]
        if q.kind and KIND not in q.kind:
            wanted = []
        with isolation.tenant_wide(JOBS_EVERY_TEAM) if every_team else nullcontext():
            async with self.tx() as c:
                by_status = {str(s): int(n) for s, n in (await c.execute(counted)).all()}
                total = sum(n for s, n in by_status.items() if s in wanted)
                page, offset = page_window(total, q.page, q.page_size)
                listed = (
                    _columns(r)
                    .where(*where, r.c.status.in_(wanted))
                    .order_by(r.c.created_at.desc(), r.c.id.desc())
                    .limit(q.page_size)
                    .offset(offset)
                )
                found = await rows(c, listed, JobRun) if total else []
        by_state: Counter[str] = Counter()
        for status, n in by_status.items():
            by_state[STATE_OF[status]] += n
        return JobRuns(found, total, page, dict(by_state))

    async def one(self, run_id: str) -> JobRun | None:
        """The run, when the acting team may see it."""
        r = engine_runs
        q = _columns(r).where(r.c.tenant_id == current_tenant(), r.c.id == run_id, team_visible(r))
        async with self.tx() as c:
            return await one(c, q, JobRun)


def _named(runs: sa.Table) -> sa.Join:
    d = engine_definitions
    version = (
        d.c.tenant_id == runs.c.tenant_id,
        d.c.workflow_id == runs.c.workflow_id,
        d.c.version == runs.c.version,
    )
    return runs.outerjoin(d, sa.and_(*version))


def _columns(runs: sa.Table) -> sa.Select[*tuple[Any, ...]]:
    """JobRun's columns. The first step's start and the count of tries are read by run id for the page's rows only."""
    s, w = engine_steps, engine_work
    started = sa.select(sa.func.min(s.c.started_at)).where(s.c.tenant_id == runs.c.tenant_id, s.c.run_id == runs.c.id)
    retries = sa.select(sa.func.count()).where(
        w.c.tenant_id == runs.c.tenant_id,
        w.c.run_id == runs.c.id,
        w.c.dedupe_key.startswith(RETRY_PREFIX, autoescape=True),
    )
    return sa.select(
        runs.c.id,
        runs.c.team_id,
        runs.c.workflow_id,
        engine_definitions.c.name.label("workflow_name"),
        runs.c.status,
        runs.c.waiting,
        runs.c.failure,
        runs.c.created_by,
        runs.c.started_via,
        runs.c.created_at,
        started.correlate(runs).scalar_subquery().label("started_at"),
        runs.c.finished_at,
        retries.correlate(runs).scalar_subquery().label("retries"),
    ).select_from(_named(runs))
