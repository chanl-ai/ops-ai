"""Sync runs and rebuilds as background jobs (`GET /v1/jobs`), read from `kb_runs`: a page newest first, and the counts
of every run the list covers, both from the database. Reading a run as a job changes nothing about it, and its stored
errors and log are never read."""

from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, get_args

import sqlalchemy as sa
from pydantic import BeforeValidator

from ops_service_kit.http import Out, page_window
from ops_service_kit.ids import now_iso
from ops_service_kit.jobs import JobKind, JobsParams, JobState
from ops_store import isolation
from ops_store.rows import one, rows
from ops_store.search import contains
from ops_store.team_scope import any_team, team_visible

from .knowledge import (
    WAITING,
    KnowledgeStore,
    RunStatus,
    _whole_counts,  # pyright: ignore[reportPrivateUsage] - the one reading of a run's stored counts
    kb_runs,
    kb_sources,
)

# Why the list reads past the acting team; the route checked activity.view in every team first.
JOBS_EVERY_TEAM = "a person who reads activity in every team lists every team's jobs"
SYNC: JobKind = "knowledge_sync"
REBUILD: JobKind = "knowledge_rebuild"
# The trigger (`kb_runs.trigger`) a rebuild is recorded with; every other one is a sync's.
REBUILD_TRIGGER = "settings"
RUNNING, PARTIAL, FAILED, SKIPPED = "running", "partial", "failed", "skipped"
# Each status of a run (`kb_runs.status`) as a job's state. A partial run finished and left documents out; a skipped
# one found its app off and had nothing to read.
STATE_OF: dict[RunStatus, JobState] = {
    "queued": "waiting",
    RUNNING: "running",
    "success": "done",
    PARTIAL: "done",
    SKIPPED: "done",
    FAILED: "failed",
    "cancelled": "cancelled",
}
if missing := set(get_args(RunStatus)) - set(STATE_OF):
    raise RuntimeError(f"no job state for the run status {sorted(missing)}")


class JobRun(Out):
    """What a job says of its run."""

    id: str
    team_id: str
    source_id: str
    source_name: str
    trigger: str
    status: RunStatus
    counts: Annotated[dict[str, int], BeforeValidator(_whole_counts)]
    started_by: str
    started_at: datetime
    duration_sec: float
    finished_at: datetime | None
    cancelled_by: str | None
    next_try_at: datetime | None

    @property
    def kind(self) -> JobKind:
        return _kind(self.trigger)

    @property
    def ended_at(self) -> datetime | None:
        """When it ended: a sync is written once, at its end, with how long it took and no finish time."""
        if self.status in WAITING:
            return None
        return self.finished_at or self.started_at + timedelta(seconds=self.duration_sec)


@dataclass(frozen=True)
class JobRuns:
    rows: list[JobRun]
    total: int
    page: int
    by_state: dict[str, int]
    by_kind: dict[str, int]


async def job_page(store: KnowledgeStore, tenant: str, q: JobsParams, *, every_team: bool = False) -> JobRuns:
    """The acting team's runs (`every_team`: the tenant's; the caller checked the right to it). An unfinished one is
    always listed, a finished one from `since` on. The counts leave the state and kind filters out; `total` counts
    under all of them."""
    r, s = kb_runs, kb_sources
    # A sync keeps no finish time, so it is held to its start, the earlier of the two by its own duration.
    ended = sa.func.coalesce(r.c.finished_at, r.c.started_at)
    where = [
        r.c.tenant_id == tenant,
        any_team(r, JOBS_EVERY_TEAM) if every_team else team_visible(r),
        any_team(s, JOBS_EVERY_TEAM) if every_team else team_visible(s),
        sa.or_(r.c.status.in_(WAITING), ended >= datetime.fromisoformat(q.finished_since(now_iso()))),
    ]
    if words := (q.search or "").strip():
        where.append(sa.or_(contains(s.c.name, words), contains(r.c.id, words)))
    counted = (
        sa.select(r.c.status, r.c.trigger, sa.func.count())
        .select_from(_named())
        .where(*where)
        .group_by(r.c.status, r.c.trigger)
    )
    states = [status for status, state in STATE_OF.items() if not q.state or state in q.state]
    kinds = [kind for kind in (SYNC, REBUILD) if not q.kind or kind in q.kind]
    wanted: list[sa.ColumnElement[bool]] = [r.c.status.in_(states)]
    if len(kinds) == 1:
        wanted.append(r.c.trigger == REBUILD_TRIGGER if kinds == [REBUILD] else r.c.trigger != REBUILD_TRIGGER)
    by_state: Counter[str] = Counter()
    by_kind: Counter[str] = Counter()
    total = 0
    with isolation.tenant_wide(JOBS_EVERY_TEAM) if every_team else nullcontext():
        async with store.tx() as c:
            for status, trigger, n in (await c.execute(counted)).all():
                by_state[STATE_OF[status]] += n
                by_kind[_kind(trigger)] += n
                if status in states and _kind(trigger) in kinds:
                    total += n
            page, offset = page_window(total, q.page, q.page_size)
            listed = (
                _columns()
                .where(*where, *wanted)
                .order_by(r.c.started_at.desc(), r.c.id.desc())
                .limit(q.page_size)
                .offset(offset)
            )
            found = await rows(c, listed, JobRun) if total else []
    return JobRuns(found, total, page, dict(by_state), dict(by_kind))


async def job_run(store: KnowledgeStore, tenant: str, run_id: str) -> JobRun | None:
    """The run, when the acting team may see it."""
    r, s = kb_runs, kb_sources
    async with store.tx() as c:
        return await one(
            c, _columns().where(r.c.tenant_id == tenant, r.c.id == run_id, team_visible(r), team_visible(s)), JobRun
        )


def _kind(trigger: str) -> JobKind:
    return REBUILD if trigger == REBUILD_TRIGGER else SYNC


def _named() -> sa.Join:
    r, s = kb_runs, kb_sources
    return sa.join(r, s, sa.and_(s.c.tenant_id == r.c.tenant_id, s.c.id == r.c.source_id))


# JobRun's columns.
_COLUMNS = (
    *(kb_runs.c[name] for name in JobRun.model_fields if name != "source_name"),
    kb_sources.c.name.label("source_name"),
)


def _columns() -> sa.Select[*tuple[Any, ...]]:
    return sa.select(*_COLUMNS).select_from(_named())
