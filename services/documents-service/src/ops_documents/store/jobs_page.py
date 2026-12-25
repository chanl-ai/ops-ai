# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Readings, extractions and packet splits as background jobs (`GET /v1/jobs`): one page over the three tables, newest
first, and the counts of every job the list covers, both made by the database from one UNION ALL. Reading them as jobs
changes nothing about them, and no stored error text, request or answer is read, only the error's code."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from ops_documents.store.extractions import IN_CHUNK, extractions
from ops_documents.store.jobs import EXTRACTION, READING, documents_jobs
from ops_documents.store.metadata import ROLE
from ops_documents.store.readings import documents_readings
from ops_documents.store.splits import file_splits
from ops_service_kit.http import Out, page_window
from ops_service_kit.ids import now_iso
from ops_service_kit.jobs import JobKind, JobsParams, JobState
from ops_store import isolation
from ops_store.rows import one, rows
from ops_store.search import contains
from ops_store.store import Store
from ops_store.team_scope import any_team, team_visible

# Why the list reads past the acting team; the route checked activity.view in every team first.
JOBS_EVERY_TEAM = "a person who reads activity in every team lists every team's jobs"
SPLIT = "split"
# The word each kind of work has in a job's id. The first two are the kinds of its `documents_jobs` row too.
KIND_OF: dict[str, JobKind] = {
    READING: "document_reading",
    EXTRACTION: "document_extraction",
    SPLIT: "packet_split",
}
# Each status of the three tables as a job's state; a status two tables share means the same in both. A file no reader
# opens ends its extraction `unreadable`.
STATE_OF: dict[str, JobState] = {
    "queued": "waiting",
    "reading": "running",
    "running": "running",
    "done": "done",
    "failed": "failed",
    "unreadable": "failed",
}
UNFINISHED = [status for status, state in STATE_OF.items() if state in ("waiting", "running")]
# A file's Markdown is kept as a reading of its own, under a settings key that names its version third
# (ops_documents.readings.markdown_key). Nobody asked for it, so it is no job.
MARKDOWN = "%:md%:%"


class WorkRow(Out):
    """What a job says of its reading, extraction or split."""

    # The word in the job's id, and the rest of the id: a reading's `job_key`, else the row's own id.
    work: str
    key: str
    status: str
    team: str
    file_id: str
    asked_by: str
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    attempts: int
    error_code: str | None
    # A reading's only.
    pages_done: int | None
    pages_total: int | None
    settings: str | None


class DueRow(Out):
    """When a job that is not claimed is due (Unix seconds)."""

    kind: str
    key: str
    available_at: float


@dataclass(frozen=True)
class WorkPage:
    rows: list[WorkRow]
    total: int
    page: int
    by_state: dict[str, int]
    by_kind: dict[str, int]


def _readings(*, every_team: bool = False) -> sa.Select[*tuple[Any, ...]]:
    t = documents_readings
    settings = sa.func.coalesce(t.c.settings_full, t.c.settings_key)
    return sa.select(
        sa.literal(READING).label("work"),
        # store.readings.job_key, written in SQL.
        (t.c.team + ":" + t.c.file_digest + ":" + t.c.reader_version + ":" + t.c.settings_key).label("key"),
        t.c.status, t.c.team, t.c.file_id, t.c.actor.label("asked_by"), t.c.created_at.label("queued_at"),
        t.c.started_at, t.c.finished_at, t.c.attempts, t.c.error_code, t.c.pages_done, t.c.pages_total,
        settings.label("settings"),
    ).where(
        t.c.tenant_id == isolation.tenant(),
        any_team(t, JOBS_EVERY_TEAM) if every_team else team_visible(t),
        settings.not_like(MARKDOWN),
    )  # fmt: skip


def _extractions(*, every_team: bool = False) -> sa.Select[*tuple[Any, ...]]:
    t = extractions
    return sa.select(
        sa.literal(EXTRACTION).label("work"), t.c.id.label("key"),
        t.c.status, t.c.team, t.c.file_id, t.c.asked_by, t.c.asked_at.label("queued_at"),
        t.c.started_at, t.c.finished_at, t.c.attempts, t.c.error_code, *_no_pages(),
    ).where(
        t.c.tenant_id == isolation.tenant(),
        any_team(t, JOBS_EVERY_TEAM) if every_team else team_visible(t),
    )  # fmt: skip


def _splits(*, every_team: bool = False) -> sa.Select[*tuple[Any, ...]]:
    t = file_splits
    return sa.select(
        sa.literal(SPLIT).label("work"), t.c.id.label("key"),
        t.c.status, t.c.team, t.c.file_id, t.c.asked_by, t.c.asked_at.label("queued_at"),
        # A split keeps neither when it started nor its tries.
        sa.cast(sa.null(), sa.DateTime(timezone=True)).label("started_at"), t.c.finished_at,
        sa.cast(1, sa.Integer).label("attempts"), t.c.error_code, *_no_pages(),
    ).where(
        t.c.tenant_id == isolation.tenant(),
        any_team(t, JOBS_EVERY_TEAM) if every_team else team_visible(t),
    )  # fmt: skip


def _no_pages() -> tuple[sa.ColumnElement[Any], ...]:
    """A reading's own columns, empty: typed, since a union takes a column's type from its first select."""
    return (
        sa.cast(sa.null(), sa.Integer).label("pages_done"),
        sa.cast(sa.null(), sa.Integer).label("pages_total"),
        sa.cast(sa.null(), sa.String(200)).label("settings"),
    )


class WorkStore(Store):
    role = ROLE

    async def page(self, q: JobsParams, *, files: Sequence[str] = (), every_team: bool = False) -> WorkPage:
        """The acting team's work (`every_team`: the tenant's; the caller checked the right to it). What has not ended
        is always listed, the rest from `since` on. A search matches an id, or a file among `files`: the ones the
        caller found by name, since files-service keeps the names. The counts leave the state and kind filters out;
        `total` counts under all of them."""
        work = sa.union_all(
            _readings(every_team=every_team), _extractions(every_team=every_team), _splits(every_team=every_team)
        ).subquery("work_rows")
        w = work.c
        since = datetime.fromisoformat(q.finished_since(now_iso()))
        where = [sa.or_(w.status.in_(UNFINISHED), sa.func.coalesce(w.finished_at, w.queued_at) >= since)]
        if words := (q.search or "").strip():
            named = [w.file_id.in_(files)] if files else []
            where.append(sa.or_(contains(w.key, words), contains(w.file_id, words), *named))
        counted = sa.select(w.work, w.status, sa.func.count()).where(*where).group_by(w.work, w.status)
        states = [status for status, state in STATE_OF.items() if not q.state or state in q.state]
        works = [word for word, kind in KIND_OF.items() if not q.kind or kind in q.kind]
        by_state: Counter[str] = Counter()
        by_kind: Counter[str] = Counter()
        total = 0
        with isolation.tenant_wide(JOBS_EVERY_TEAM) if every_team else nullcontext():
            async with self.tx() as c:
                for word, status, n in (await c.execute(counted)).all():
                    by_state[STATE_OF[status]] += n
                    by_kind[KIND_OF[word]] += n
                    if status in states and word in works:
                        total += n
                page, offset = page_window(total, q.page, q.page_size)
                listed = (
                    sa.select(work)
                    .where(*where, w.status.in_(states), w.work.in_(works))
                    # The word and the key are the job's id, so equal times come in the order of the ids.
                    .order_by(w.queued_at.desc(), w.work.desc(), w.key.desc())
                    .limit(q.page_size)
                    .offset(offset)
                )
                found = await rows(c, listed, WorkRow) if total else []
        return WorkPage(found, total, page, dict(by_state), dict(by_kind))

    async def one(self, word: str, key: str) -> WorkRow | None:
        """The work a job's id names, when it is the acting team's."""
        if word == READING:
            t, parts = documents_readings.c, key.split(":", 3)
            if len(parts) != 4:
                return None
            team, digest, version, settings = parts
            query = _readings().where(
                t.team == team, t.file_digest == digest, t.reader_version == version, t.settings_key == settings
            )
        elif word == EXTRACTION:
            query = _extractions().where(extractions.c.id == key)
        elif word == SPLIT:
            query = _splits().where(file_splits.c.id == key)
        else:
            return None
        async with self.tx() as c:
            return await one(c, query, WorkRow)

    async def newest_reading(self, digest: str) -> WorkRow | None:
        """The acting team's reading of these bytes asked for last."""
        t = documents_readings.c
        query = _readings().where(t.file_digest == digest).order_by(t.created_at.desc(), t.settings_key.desc()).limit(1)
        async with self.tx() as c:
            return await one(c, query, WorkRow)

    async def due(self, keys: Sequence[str], *, every_team: bool = False) -> dict[tuple[str, str], float]:
        """When each unclaimed job of the work in `keys` is due, by its kind and key. One that is claimed, ended or
        has no job row is left out."""
        t = documents_jobs
        found: list[DueRow] = []
        with isolation.tenant_wide(JOBS_EVERY_TEAM) if every_team else nullcontext():
            async with self.tx() as c:
                for start in range(0, len(keys), IN_CHUNK):
                    query = sa.select(t.c.kind, t.c.key, t.c.available_at).where(
                        t.c.tenant_id == isolation.tenant(),
                        any_team(t, JOBS_EVERY_TEAM) if every_team else team_visible(t),
                        t.c.kind.in_((READING, EXTRACTION)),
                        t.c.key.in_(keys[start : start + IN_CHUNK]),
                        t.c.status == "queued",
                    )
                    found += await rows(c, query, DueRow)
        return {(row.kind, row.key): row.available_at for row in found}

    async def teams(self) -> list[str]:
        """Every team of the tenant with work here, for a search over every team's files."""
        parts = [_readings(every_team=True), _extractions(every_team=True), _splits(every_team=True)]
        work = sa.union_all(*parts).subquery("work_rows")
        with isolation.tenant_wide(JOBS_EVERY_TEAM):
            async with self.tx() as c:
                return [str(team) for team in (await c.execute(sa.select(work.c.team).distinct())).scalars()]
