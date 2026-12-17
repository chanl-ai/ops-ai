# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""documents-service's job rows and heartbeats (migration documents_0026). A reading or an extraction is one row of
documents_jobs for its whole life, claimed through ops_store.jobs, the one holder of claim and lease. The heartbeats
are one row per process instance, so /health/background on one server reports the readers of every server.

A job row is kept as long as its reading or extraction: no sweep deletes it by age, and a purge of the reading or
extraction removes its row (`drop_jobs`)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_documents.store.metadata import SYSTEM_ROLE, metadata
from ops_store import isolation
from ops_store.background import DbHeartbeats, heartbeats_table
from ops_store.jobs import FINISHED, Job, Jobs, jobs_table
from ops_store.schema import TENANT_SCOPED, team_owned

documents_jobs = jobs_table(metadata, "documents_jobs", info={**TENANT_SCOPED, **team_owned("team")})

# Their own MetaData: the table holds no tenant data, and every table of `metadata` is a team or tenant table.
heartbeat_metadata = sa.MetaData()
documents_heartbeats = heartbeats_table(heartbeat_metadata, "documents_heartbeats")


READING, EXTRACTION = "reading", "extraction"
# A claim lasts this long unless renewed (the plan's 90 s lease, renewed every 30 s by ops_documents.job_runner).
LEASE_S = 90.0


def jobs_for(engine: AsyncEngine, owner: str, *, slots: int = 1) -> Jobs:
    """The job queue as one worker (`owner`) sees it; asking writes on the caller's connection and needs no owner."""
    return Jobs(engine, documents_jobs, owner, LEASE_S, slots=slots, role=SYSTEM_ROLE)


async def queue_job(
    conn: AsyncConnection, jobs: Jobs, *, team: str, kind: str, key: str, reset: bool = False, below: int | None = None
) -> bool:
    """The work's job queued on `conn`, the transaction of the change that asks for it: a new row, or the finished one
    queued again (`reset` starts its tries afresh; `below` refuses once its tries reach that many). False when a
    finished job was refused; a job still queued or running is left as it is."""
    row, created = await jobs.enqueue(conn, tenant_id=isolation.tenant(), team=team, kind=kind, key=key)
    if created or row["status"] not in FINISHED:
        return True
    return await jobs.reopen(conn, int(row["id"]), reset=reset, below=below)


async def drop_jobs(conn: AsyncConnection, kind: str, which: sa.ColumnElement[bool]) -> None:
    """The tenant's jobs of `kind` matching `which` removed on `conn`, with the work they ran for (a purge): a job
    outliving its work would carry its tries into the next work of the same key. A worker still holding one writes
    nothing more for it (its fence finds no row)."""
    t = documents_jobs
    await conn.execute(sa.delete(t).where(t.c.tenant_id == isolation.tenant(), t.c.kind == kind, which))


async def job_state(conn: AsyncConnection, *, kind: str, key: str) -> tuple[str, str | None] | None:
    """The status and reason of the tenant's job for `key`, or None when it has none."""
    t = documents_jobs
    q = sa.select(t.c.status, t.c.error).where(t.c.tenant_id == isolation.tenant(), t.c.kind == kind, t.c.key == key)
    found = (await conn.execute(q)).first()
    return None if found is None else (str(found.status), found.error)


@dataclass(frozen=True)
class Held:
    """A claimed job as the worker that holds it: every write made for the job is fenced on it."""

    jobs: Jobs
    job: Job

    async def fence(self, conn: AsyncConnection) -> None:
        await self.jobs.hold(conn, self.job)

    async def finish(self, conn: AsyncConnection, status: str, error: str | None = None) -> None:
        await self.jobs.finish(self.job, status, error, conn=conn)


# The job the running task holds, for stores whose writes are many and deep in a run (an extraction's start, finish
# and requeue): set once by the job's handler, and every such write fences on it in its own transaction.
_HOLDING: ContextVar[Held | None] = ContextVar("documents_holding", default=None)


@contextmanager
def holding(held: Held) -> Generator[None]:
    """Every fenced write made inside lands only while `held` is still this worker's (else LeaseLost)."""
    token = _HOLDING.set(held)
    try:
        yield
    finally:
        _HOLDING.reset(token)


async def fence_held(conn: AsyncConnection) -> None:
    """Fences `conn`'s transaction on the job the task holds; a write outside a job (inside a request) is not fenced."""
    held = _HOLDING.get()
    if held is not None:
        await held.fence(conn)


def heartbeats(engine: AsyncEngine) -> DbHeartbeats:
    """The heartbeat store every documents process writes to, as the system role."""
    return DbHeartbeats(engine, documents_heartbeats, role=SYSTEM_ROLE)
