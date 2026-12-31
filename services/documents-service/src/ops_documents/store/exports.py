# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Download jobs at rest: one row per file a person asked to have made from a version of a written item. The person is
kept by id, with the address the token for them is asked for by. The made file itself is files-service's."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_documents.store.jobs import documents_jobs, drop_jobs, job_state, jobs_for, queue_job
from ops_documents.store.metadata import ROLE, metadata
from ops_service_kit.http import Out
from ops_store import isolation
from ops_store.jobs import FAILED
from ops_store.rows import one, rows
from ops_store.schema import TENANT_SCOPED, team_owned
from ops_store.store import Store
from ops_store.team_scope import team_visible

EXPORT = "export"
ExportState = Literal["preparing", "checking", "failed", "cancelled"]
_MAKING = sa.text("status = 'preparing'")

documents_exports = sa.Table(
    "documents_exports",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("item_id", sa.String(64), nullable=False),
    sa.Column("requested_by", sa.String(320), nullable=False),
    sa.Column("requester_email", sa.String(320), nullable=False),
    sa.Column("format", sa.String(8), nullable=False),
    sa.Column("version", sa.Integer, nullable=False, autoincrement=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("progress", sa.Integer, nullable=False),
    sa.Column("error_code", sa.String(64)),
    sa.Column("error_message", sa.String(500)),
    sa.Column("time_zone", sa.String(64)),
    # The Idempotency-Key hashed; the row's own id when none was sent, so the unique rule never meets a null.
    sa.Column("key_hash", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("tenant_id", "requested_by", "key_hash", name="uq_documents_exports_key"),
    sa.Index("ix_documents_exports_item", "tenant_id", "item_id", "created_at"),
    # One file is being made at a time for a person, an item's version and a format.
    sa.Index(
        "uq_documents_exports_making",
        "tenant_id",
        "requested_by",
        "item_id",
        "version",
        "format",
        unique=True,
        postgresql_where=_MAKING,
        mssql_where=_MAKING,
    ),
    info={**TENANT_SCOPED, **team_owned("team")},
)


class ExportRow(Out):
    id: str
    team: str
    item_id: str
    requested_by: str
    requester_email: str
    format: str
    version: int
    status: ExportState
    progress: int
    error_code: str | None
    error_message: str | None
    time_zone: str | None = None
    key_hash: str
    created_at: datetime
    updated_at: datetime


_COLUMNS = [documents_exports.c[name] for name in ExportRow.model_fields]


class ExportsStore(Store):
    role = ROLE

    def _where(self, *extra: sa.ColumnElement[bool]) -> list[sa.ColumnElement[bool]]:
        t = documents_exports
        return [t.c.tenant_id == isolation.tenant(), team_visible(t), *extra]

    async def _one(self, c: AsyncConnection, *extra: sa.ColumnElement[bool]) -> ExportRow | None:
        return await one(c, sa.select(*_COLUMNS).where(*self._where(*extra)), ExportRow)

    async def get(self, export_id: str) -> ExportRow | None:
        async with self.tx() as c:
            return await self._one(c, documents_exports.c.id == export_id)

    async def by_key(self, requested_by: str, key_hash: str) -> ExportRow | None:
        t = documents_exports
        async with self.tx() as c:
            return await self._one(c, t.c.requested_by == requested_by, t.c.key_hash == key_hash)

    async def job_failed(self, export_id: str) -> bool:
        """Whether the queue gave the job up."""
        async with self.tx() as c:
            state = await job_state(c, kind=EXPORT, key=export_id)
        return state is not None and state[0] == FAILED

    async def of_item(self, item_id: str, requested_by: str, since: datetime) -> list[ExportRow]:
        """The person's jobs on the item that were not cancelled, newest first."""
        t = documents_exports
        mine = (t.c.item_id == item_id, t.c.requested_by == requested_by)
        shown = (t.c.created_at >= since, t.c.status != "cancelled")
        q = sa.select(*_COLUMNS).where(*self._where(*mine, *shown)).order_by(t.c.created_at.desc(), t.c.id.desc())
        async with self.tx() as c:
            return await rows(c, q, ExportRow)

    async def create(self, row: ExportRow, *, before: datetime) -> bool:
        """The job row and its queued work together; False, writing nothing, when the key already made one or the same
        file is being made. Rows asked for before `before` go with their work."""
        t = documents_exports
        values = {**row.model_dump(), "tenant_id": isolation.tenant()}
        async with self.tx() as c:
            mine = (t.c.tenant_id == isolation.tenant(), team_visible(t))
            found = await c.execute(sa.select(t.c.id).where(*mine, t.c.created_at < before))
            if old := [str(i) for i in found.scalars()]:
                await c.execute(sa.delete(t).where(*self._where(t.c.id.in_(old))))
                await drop_jobs(c, EXPORT, documents_jobs.c.key.in_(old))
            try:
                async with self.attempt(c):
                    await c.execute(sa.insert(t).values(**values))
            except IntegrityError:
                return False
            await queue_job(c, jobs_for(self.engine, "documents:asker"), team=row.team, kind=EXPORT, key=row.id)
        return True

    async def move(
        self,
        export_id: str,
        *,
        at: datetime,
        to: ExportState,
        progress: int | None = None,
        error: tuple[str, str] | None = None,
    ) -> bool:
        """A job still being made moves on; False when it was cancelled or had already ended."""
        t = documents_exports
        values: dict[str, str | int | datetime] = {"status": to, "updated_at": at}
        if progress is not None:
            values["progress"] = progress
        if error is not None:
            values["error_code"], values["error_message"] = error
        where = self._where(t.c.id == export_id, t.c.status == "preparing")
        async with self.tx() as c:
            done = await c.execute(sa.update(t).where(*where).values(**values))
        return done.rowcount == 1
