# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Tries of an unpublished document type version at rest: `document_type_tries` holds the draft a person tried, and
`document_type_try_files` one row per file with the values the draft read from it. The values stand apart from the
files' reads: nothing here is an extraction, a correction or a version.

A file's values are a row of their own, so a deleted file's leave by deleting that row (`purge`), and a result that
arrives later finds no row to write to. A draft and its values are JSON kept as text and never queried."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ops_documents.store.columns import JSON_TEXT
from ops_documents.store.extractions import READ_ACTION, service_outbox
from ops_documents.store.jobs import Held, documents_jobs, drop_jobs, job_state, jobs_for, queue_job
from ops_documents.store.metadata import ROLE, metadata
from ops_service_kit.http import Json, Out
from ops_store import isolation
from ops_store.audit import record as record_audit
from ops_store.jobs import DONE
from ops_store.rows import one, rows
from ops_store.schema import TENANT_SCOPED, team_owned
from ops_store.store import Store
from ops_store.team_scope import team_visible

# A try's two rows in documents_jobs, each with the try's id as its key: the one that reads the files, and the one that
# deletes the try when its time is up. Their own rows, so a try whose reading was given up is deleted all the same.
TRY = "type_try"
TRY_OVER = "type_try_over"
# How long a try is kept after it was asked for.
KEPT = timedelta(days=30)

TryStatus = Literal["running", "done"]
TryFileStatus = Literal["queued", "done", "failed", "unreadable"]
RUNNING: TryStatus = "running"
ENDED: TryStatus = "done"
WAITING: TryFileStatus = "queued"

document_type_tries = sa.Table(
    "document_type_tries",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("type_id", sa.String(64), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    # The version tried, as a read uses it (extraction.ResolvedVersion): it is saved nowhere else.
    sa.Column("draft", sa.Text, nullable=False),
    # How many files were asked for; fewer rows are left once one of them is deleted.
    sa.Column("files", sa.Integer, nullable=False),
    sa.Column("asked_by", sa.String(320), nullable=False),
    sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Index("ix_document_type_tries_type", "tenant_id", "type_id"),
    info={**TENANT_SCOPED, **team_owned("team")},
)
_IS_RUNNING = sa.text("status = 'running'")
# One running try per type, held by the database, so two starts at once give one try.
sa.Index(
    "uq_document_type_tries_running",
    document_type_tries.c.tenant_id,
    document_type_tries.c.team,
    document_type_tries.c.type_id,
    unique=True,
    postgresql_where=_IS_RUNNING,
    mssql_where=_IS_RUNNING,
)

document_type_try_files = sa.Table(
    "document_type_try_files",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("try_id", sa.String(64), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("file_id", sa.String(64), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    # [{key: value}], one per record, once read.
    sa.Column("records", sa.Text),
    sa.Column("error_code", sa.String(64)),
    sa.Column("error", sa.Text),
    sa.Index("ix_document_type_try_files_try", "tenant_id", "try_id"),
    sa.Index("ix_document_type_try_files_file", "tenant_id", "file_id"),
    info={**TENANT_SCOPED, **team_owned("team")},
)


class TryRunningError(Exception):
    """The type has a running try already."""


class TryRow(Out):
    id: str
    tenant_id: str
    team: str
    type_id: str
    status: TryStatus
    draft: Annotated[Json, JSON_TEXT]
    files: int
    asked_by: str
    asked_at: datetime
    finished_at: datetime | None


class TryFileRow(Out):
    id: str
    ordinal: int
    file_id: str
    status: TryFileStatus
    records: Annotated[list[Json] | None, JSON_TEXT]
    error_code: str | None
    error: str | None


_FILE = tuple(document_type_try_files.c[name] for name in TryFileRow.model_fields)


class TriesStore(Store):
    role = ROLE

    async def start(self, new: TryRow, files: Sequence[TryFileRow]) -> None:
        """The try, its files and its two jobs in one transaction. TryRunningError when the type has one running."""
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    values = {**new.model_dump(), "draft": json.dumps(new.draft)}
                    await c.execute(sa.insert(document_type_tries).values(**values))
            except IntegrityError as e:
                raise TryRunningError(new.type_id) from e
            for f in files:
                row = {**f.model_dump(), "tenant_id": new.tenant_id, "team": new.team, "try_id": new.id}
                await c.execute(sa.insert(document_type_try_files).values(**row))
            jobs, j = jobs_for(self.engine, "documents:asker"), documents_jobs
            for kind in (TRY, TRY_OVER):
                await queue_job(c, jobs, team=new.team, kind=kind, key=new.id)
            await c.execute(
                sa.update(j)
                .where(j.c.tenant_id == new.tenant_id, j.c.kind == TRY_OVER, j.c.key == new.id)
                .values(available_at=j.c.available_at + KEPT.total_seconds())
            )

    async def get(self, try_id: str) -> TryRow | None:
        return await self._one(document_type_tries.c.id == try_id)

    async def running(self, team: str, type_id: str) -> TryRow | None:
        t = document_type_tries.c
        return await self._one(t.team == team, t.type_id == type_id, t.status == RUNNING)

    async def _one(self, *where: sa.ColumnElement[bool]) -> TryRow | None:
        t = document_type_tries
        q = sa.select(t).where(t.c.tenant_id == isolation.tenant(), *where, team_visible(t))
        async with self.tx() as c:
            return await one(c, q, TryRow)

    async def files(self, try_id: str) -> list[TryFileRow]:
        """The try's files in the order they were asked for, without those deleted since."""
        f = document_type_try_files
        q = (
            sa.select(*_FILE)
            .where(f.c.tenant_id == isolation.tenant(), f.c.try_id == try_id, team_visible(f))
            .order_by(f.c.ordinal)
        )
        async with self.tx() as c:
            return await rows(c, q, TryFileRow)

    async def lost(self, try_id: str) -> str | None:
        """Why the try's job failed (its worker was lost too often), else None."""
        async with self.tx() as c:
            state = await job_state(c, kind=TRY, key=try_id)
        return (state[1] or "failed") if state is not None and state[0] == "failed" else None

    async def save(self, held: Held, tried: TryRow, read: TryFileRow) -> None:
        """What the draft read from a file, while the job is this worker's. A file deleted meanwhile has no row, so
        nothing of it is written. The file's read is on the audit log as every read is, and names no value."""
        f = document_type_try_files
        async with self.tx() as c:
            await held.fence(c)
            done = await c.execute(
                sa.update(f)
                .where(f.c.tenant_id == tried.tenant_id, f.c.id == read.id, f.c.status == WAITING)
                .values(
                    status=read.status,
                    records=None if read.records is None else json.dumps(read.records),
                    error_code=read.error_code,
                    error=read.error,
                )
            )
            if done.rowcount != 1:
                return
            said = "Read" if read.status == "done" else "Could not read"
            await record_audit(
                c, service_outbox, tenant_id=tried.tenant_id, team_id=tried.team, actor=tried.asked_by,
                action=READ_ACTION, target_kind="file", target_id=read.file_id,
                summary=f"{said} the fields of file {read.file_id} to try a document type",
                detail={
                    "tryId": tried.id, "documentType": tried.type_id, "status": read.status,
                    "errorCode": read.error_code,
                },
            )  # fmt: skip

    async def end(self, held: Held, try_id: str, at: datetime) -> None:
        """The try is over once its files are, and its job with it, while the job is this worker's."""
        async with self.tx() as c:
            await c.execute(_ended(try_id, at))
            await held.finish(c, DONE)

    async def give_up(self, tried: TryRow, at: datetime, code: str, words: str) -> None:
        """Ends a try whose job failed: its files not read yet end failed, and those read keep their values."""
        f = document_type_try_files
        async with self.tx() as c:
            await c.execute(
                sa.update(f)
                .where(f.c.tenant_id == isolation.tenant(), f.c.try_id == tried.id, f.c.status == WAITING)
                .values(status="failed", error_code=code, error=words)
            )
            await c.execute(_ended(tried.id, at))

    async def delete(self, held: Held, try_id: str) -> None:
        """The try, its values and the job that read them removed, and the job that does it (`held`) ended."""
        async with self.tx() as c:
            await _drop(c, [try_id])
            await drop_jobs(c, TRY, documents_jobs.c.key == try_id)
            await held.finish(c, DONE)

    async def drop_type(self, team: str, type_id: str) -> None:
        """The tries of a deleted type, with their jobs: a worker still reading for one writes nothing more."""
        t = document_type_tries
        q = sa.select(t.c.id).where(
            t.c.tenant_id == isolation.tenant(), t.c.team == team, t.c.type_id == type_id, team_visible(t)
        )
        async with self.tx() as c:
            ids = [str(i) for i in (await c.execute(q)).scalars()]
            if ids:
                await _drop(c, ids)
                for kind in (TRY, TRY_OVER):
                    await drop_jobs(c, kind, documents_jobs.c.key.in_(ids))

    async def purge(self, team: str, file_id: str) -> None:
        """What the team's tries read from a deleted file."""
        f = document_type_try_files
        async with self.tx() as c:
            await c.execute(
                sa.delete(f).where(f.c.tenant_id == isolation.tenant(), f.c.team == team, f.c.file_id == file_id)
            )


def _ended(try_id: str, at: datetime) -> sa.Update:
    t = document_type_tries
    return (
        sa.update(t)
        .where(t.c.tenant_id == isolation.tenant(), t.c.id == try_id, t.c.status == RUNNING)
        .values(status=ENDED, finished_at=at)
    )


async def _drop(c: Any, ids: Sequence[str]) -> None:
    f, t = document_type_try_files, document_type_tries
    await c.execute(sa.delete(f).where(f.c.tenant_id == isolation.tenant(), f.c.try_id.in_(ids)))
    await c.execute(sa.delete(t).where(t.c.tenant_id == isolation.tenant(), t.c.id.in_(ids)))
