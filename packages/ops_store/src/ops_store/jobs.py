"""Background jobs on a service's own database: one row per piece of work (a reading, an extraction) for its whole
life, claimed by one worker at a time under a lease, so work survives a restart and runs once across servers.

A worker claims past row-level security (it does not know the tenant yet), skipping rows another worker holds (SKIP
LOCKED on PostgreSQL, READPAST on SQL Server, `ops_store.dialect.claim`), then does the work in the row's tenant and
team. A claim lasts `ttl` seconds unless renewed; a dead worker's claim lapses and the next claim takes the row with
`lapses` and `generation` raised. Every write a worker makes for a job is fenced on its owner and generation, so a
worker that lost the row writes nothing (`LeaseLost`).

Fair share: `slots` is how many jobs one worker runs at once. A claim first leaves out a team that holds half of this
worker's slots while another team has a job due, and takes any due job when that finds none, so one team's bulk upload
leaves room for another team's single file. Each worker applies the share to its own slots: no count across workers.

The workflow runner keeps its own queue (`ops_engine.store.work.WorkQueue`, on `engine_work` in the agents-service
database) until it is moved onto this module as its own change, after the load test of the documents jobs. Until then
the two queues share the claim primitive (`dialect.claim`) and the lapse limit, and nothing else is copied.

  t = jobs_table(metadata, "documents_jobs", info=TEAM_OWNED)
  jobs = Jobs(engine, t, owner, ttl=90, slots=2, role=SYSTEM_ROLE)
  row, created = await jobs.enqueue(conn, tenant_id=..., team=..., kind="reading", key=...)  # the caller's transaction
  job = await jobs.claim(("reading",))     # None when nothing is due
  await jobs.hold(conn, job)               # in the transaction of a write made for the job: LeaseLost when not held
  await jobs.finish(job, "done")
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, TypedDict, cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import isolation
from .dialect import claim as claim_rows
from .dialect import db_epoch, insert_ignore
from .guarantees import Guarantee
from .schema import Marking

# A row whose claim lapsed more often than this is not claimed again: its work kills the worker that takes it. The one
# limit for every queue; the workflow queue (ops_engine.store.work) imports it.
MAX_LAPSES = 5
# Rows a claim reads before it locks one: SQL Server keeps an update lock on every row a locking read touches, so one
# claim reading every due row would hold them all and a second claim (READPAST) would find none.
CANDIDATES = 16
# Times a claim reads the next candidates when every one it read was taken first.
CLAIM_TRIES = 3
# Why a worker reads every tenant's job rows: to claim the next due one before its tenant is known, and to write the
# row it holds from a loop that runs outside the tenant (renewal, give-back at stop).
CLAIM_JOBS = "claim_jobs"

QUEUED, CLAIMED, DONE, FAILED = "queued", "claimed", "done", "failed"
FINISHED = (DONE, FAILED)
# The reason kept on a job failed by `_fail_lapsed`.
LAPSED = f"stopped after its worker was lost {MAX_LAPSES} or more times"


class LeaseLost(RuntimeError):
    """The job's row no longer names this worker and generation: its lease lapsed and another worker took it, or it
    ended. The worker stops and writes nothing more for it."""


@dataclass(frozen=True)
class Job:
    id: int
    team: str
    key: str
    attempts: int
    lapses: int
    generation: int
    tenant_id: str = ""
    kind: str = ""


class JobRow(TypedDict):
    """The row `enqueue` found or made for a key: what a caller decides on (whether to `reopen` it)."""

    id: int
    status: str
    attempts: int


def jobs_table(metadata: sa.MetaData, name: str, *, info: Marking | None = None) -> sa.Table:
    """A service's job rows: one per (tenant_id, kind, key) for the life of the work. Times are Unix seconds on the
    database's clock (`db_epoch`), so a lease is judged by one clock whichever server reads it."""
    epoch = sa.Float(asdecimal=False)
    return sa.Table(
        name,
        metadata,
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("claimed_by", sa.String(200)),
        sa.Column("lease_expires_at", epoch),
        sa.Column("available_at", epoch, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("lapses", sa.Integer, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("error", sa.String(2000)),
        sa.Column("created_at", epoch, nullable=False),
        sa.Column("finished_at", epoch),
        sa.UniqueConstraint("tenant_id", "kind", "key", name=f"uq_{name}_key"),
        sa.Index(f"ix_{name}_due", "status", "available_at"),
        info=dict(info or {}),
    )


class Jobs:
    # SKIP LOCKED claims (LOCK), expiry by the database's clock (CLOCK), one row per key (CAS).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.LOCK, Guarantee.CLOCK, Guarantee.CAS})

    def __init__(
        self,
        engine: AsyncEngine,
        table: sa.Table,
        owner: str,
        ttl: float,
        *,
        now: Callable[[], sa.ColumnElement[float]] = db_epoch,
        slots: int = 1,
        role: str | None = None,
    ) -> None:
        """`owner` names this worker, unique among the workers of the table (two runners in one process each need
        their own). `role` is the service's system role, which reads every tenant's rows of `table`."""
        self.engine, self.table, self.owner, self.ttl = engine, table, owner, ttl
        self.now, self.slots, self.role = now, slots, role

    def _tx(self) -> Any:
        return isolation.system_tx(self.engine, CLAIM_JOBS, role=self.role)

    # ── Asking ──────────────────────────────────────────────────────────────

    async def enqueue(
        self, conn: AsyncConnection, *, tenant_id: str, team: str, kind: str, key: str
    ) -> tuple[JobRow, bool]:
        """The open row for `key`, or a new queued one, on the caller's connection, so the job commits with the change
        that asks for it. Returns (row, created). A row already there is returned as it is, whatever its status; the
        caller decides whether to `reopen` it. A duplicate never ends the caller's transaction (`insert_ignore`)."""
        t, now = self.table, self.now()
        values = {
            "tenant_id": tenant_id, "team": team, "kind": kind, "key": key, "status": QUEUED, "available_at": now,
            "attempts": 0, "lapses": 0, "generation": 0, "created_at": now,
        }  # fmt: skip
        added = await conn.execute(insert_ignore(conn, t, values, keys=("tenant_id", "kind", "key")))
        q = sa.select(t.c.id, t.c.status, t.c.attempts).where(
            t.c.tenant_id == tenant_id, t.c.kind == kind, t.c.key == key
        )
        found = (await conn.execute(q)).one()
        row = JobRow(id=int(found.id), status=str(found.status), attempts=int(found.attempts))
        return row, bool(cast(Any, added).rowcount == 1)

    async def reopen(
        self,
        conn: AsyncConnection,
        job_id: int,
        *,
        expect: Sequence[str] = FINISHED,
        below: int | None = None,
        reset: bool = False,
    ) -> bool:
        """Queues a finished row again on the caller's connection: a repeated ask of work that ended. Only from a
        status in `expect`, and only while its tries are under `below`; False when it was not reopened. Tries and
        lapses are kept (a workflow asking again for an extraction it cannot get), or with `reset` start again (a
        failed reading asked for afresh, which reads the file from its first page)."""
        t = self.table
        q = t.update().where(t.c.id == job_id, t.c.status.in_(tuple(expect)))
        if below is not None:
            q = q.where(t.c.attempts < below)
        q = q.values(
            status=QUEUED, available_at=self.now(), claimed_by=None, lease_expires_at=None, error=None, finished_at=None
        )
        if reset:
            q = q.values(attempts=0, lapses=0)
        done = await conn.execute(q)
        return bool(done.rowcount == 1)

    # ── Claiming ────────────────────────────────────────────────────────────

    async def claim(self, kinds: Sequence[str] | None = None) -> Job | None:
        """The oldest due row this worker may take, claimed, or None. Due (`_due`): queued and past `available_at`, or
        claimed under a lease that lapsed. Only rows under MAX_LAPSES lapses are taken; `_fail_lapsed` ends the rest."""
        t = self.table
        async with self._tx() as c:
            now = self.now()
            await self._fail_lapsed(c, now, kinds)
            q = sa.select(t.c.id).where(self._due(now), t.c.lapses < MAX_LAPSES).order_by(t.c.available_at, t.c.id)
            if kinds is not None:
                q = q.where(t.c.kind.in_(tuple(kinds)))
            full = await self._full_teams(c, now)
            found = await self._first(
                c, q.where(*[sa.not_(sa.and_(t.c.tenant_id == a, t.c.team == b)) for a, b in full])
            )
            if found is None and full:
                found = await self._first(c, q)
            if found is None:
                return None
            row = (
                await c.execute(
                    t.update()
                    .where(t.c.id == found)
                    .values(
                        status=CLAIMED,
                        claimed_by=self.owner,
                        lease_expires_at=now + self.ttl,
                        attempts=t.c.attempts + 1,
                        generation=t.c.generation + 1,
                        # Still claimed when taken again: its worker died with the claim, not gave it back.
                        lapses=t.c.lapses + sa.case((t.c.status == CLAIMED, 1), else_=0),
                    )
                    .returning(
                        t.c.id, t.c.tenant_id, t.c.team, t.c.kind, t.c.key, t.c.attempts, t.c.lapses, t.c.generation
                    )
                )
            ).one()
        return Job(
            int(row.id), row.team, row.key, int(row.attempts), int(row.lapses), int(row.generation), row.tenant_id,
            row.kind,
        )  # fmt: skip

    def _due(self, now: Any) -> sa.ColumnElement[bool]:
        """Queued and past `available_at`, or claimed under a lease that lapsed (its worker died)."""
        t = self.table
        return sa.or_(
            sa.and_(t.c.status == QUEUED, t.c.available_at <= now),
            sa.and_(t.c.status == CLAIMED, t.c.lease_expires_at < now),
        )

    async def _fail_lapsed(self, c: AsyncConnection, now: Any, kinds: Sequence[str] | None) -> None:
        """Fails the due rows at MAX_LAPSES lapses, the rows the claim filter leaves out: the work kills each worker
        that takes it. A row at the limit is due when its lease lapsed again, or when it was queued again (snoozed on
        a busy model, given back at a stop) after the claim that reached the limit; failing both keeps a row at the
        limit from staying queued for good. Only rows no other claim holds are read (`dialect.claim`), so this never
        waits; a poll that finds none writes nothing. The caller sees the failed job by its status and reason."""
        t = self.table
        q = sa.select(t.c.id).where(self._due(now), t.c.lapses >= MAX_LAPSES)
        if kinds is not None:
            q = q.where(t.c.kind.in_(tuple(kinds)))
        ids = (await c.execute(claim_rows(q.limit(CANDIDATES), t))).scalars().all()
        if ids:
            await c.execute(
                t.update()
                .where(t.c.id.in_(ids))
                .values(status=FAILED, error=LAPSED, claimed_by=None, lease_expires_at=None, finished_at=now)
            )

    async def _full_teams(self, c: AsyncConnection, now: Any) -> list[tuple[str, str]]:
        """Teams holding at least half of this worker's slots under live leases: left out while another team waits."""
        t = self.table
        n = sa.func.count().label("n")
        q = (
            sa.select(t.c.tenant_id, t.c.team, n)
            .where(t.c.status == CLAIMED, t.c.claimed_by == self.owner, t.c.lease_expires_at >= now)
            .group_by(t.c.tenant_id, t.c.team)
        )
        return [(r.tenant_id, r.team) for r in (await c.execute(q)).all() if int(r.n) * 2 >= self.slots]

    async def _first(self, c: AsyncConnection, q: sa.Select[Any]) -> int | None:
        """The first row of `q` locked for this claim. The first CANDIDATES ids are read without a lock, and only they
        are locked, skipping any another claim holds."""
        t = self.table
        for _ in range(CLAIM_TRIES):
            ids = (await c.execute(q.limit(CANDIDATES))).scalars().all()
            if not ids:
                return None
            if (
                got := (await c.execute(claim_rows(q.where(t.c.id.in_(ids)).limit(1), t))).scalar_one_or_none()
            ) is not None:
                return int(got)
        return None

    async def due(self, kinds: Sequence[str] | None = None) -> int:
        """How many rows wait to be claimed now, for the worker's heartbeat."""
        t = self.table
        async with self._tx() as c:
            q = sa.select(sa.func.count()).select_from(t).where(t.c.status == QUEUED, t.c.available_at <= self.now())
            if kinds is not None:
                q = q.where(t.c.kind.in_(tuple(kinds)))
            return int((await c.execute(q)).scalar_one() or 0)

    # ── Holding ─────────────────────────────────────────────────────────────

    def _held(self, job: Job) -> sa.ColumnElement[bool]:
        t = self.table
        return sa.and_(
            t.c.id == job.id, t.c.claimed_by == self.owner, t.c.generation == job.generation, t.c.status == CLAIMED
        )

    async def _fenced(self, job: Job, conn: AsyncConnection | None, **values: Any) -> None:
        q = self.table.update().where(self._held(job)).values(**values)
        if conn is not None:
            done = await conn.execute(q)
        else:
            async with self._tx() as c:
                done = await c.execute(q)
        if done.rowcount != 1:
            raise LeaseLost(f"job {job.id} is no longer held by {self.owner} at generation {job.generation}")

    async def hold(self, conn: AsyncConnection, job: Job) -> None:
        """Locks the job's row in `conn`'s transaction while it still names this worker and generation, else raises
        LeaseLost. Called in the transaction of a write made for the job, so the write lands only while the job is
        held, and no other worker can take the row before that transaction ends."""
        t = self.table
        await self._fenced(job, conn, lease_expires_at=t.c.lease_expires_at)

    async def renew(self, job: Job) -> bool:
        """Extends this worker's lease; False when it lapsed and another worker took the row, or the row ended."""
        try:
            await self._fenced(job, None, lease_expires_at=self.now() + self.ttl)
        except LeaseLost:
            return False
        return True

    async def snooze(self, job: Job, seconds: float) -> None:
        """Queued again, due `seconds` on, the claim's try given back: nothing failed (the model was busy, or this
        worker is stopping, `give_back`). No lapse is counted."""
        t = self.table
        await self._fenced(
            job, None, status=QUEUED, available_at=self.now() + seconds, claimed_by=None, lease_expires_at=None,
            attempts=sa.case((t.c.attempts > 0, t.c.attempts - 1), else_=0),
        )  # fmt: skip

    async def give_back(self, job: Job) -> None:
        """Due again at once with its try returned: this worker stops, or has no handler for the job's kind."""
        await self.snooze(job, 0.0)

    async def retry(
        self, job: Job, seconds: float, *, error: str | None = None, conn: AsyncConnection | None = None
    ) -> None:
        """Queued again after `seconds`, the try used: it failed and may be tried again. On `conn` it is put back in
        the transaction of the write that says so, as `finish` ends it."""
        await self._fenced(
            job, conn, status=QUEUED, available_at=self.now() + seconds, claimed_by=None, lease_expires_at=None,
            error=error[:2000] if error else None,
        )  # fmt: skip

    async def finish(
        self, job: Job, status: str, error: str | None = None, *, conn: AsyncConnection | None = None
    ) -> None:
        """Ends the job; on `conn` it ends in the transaction of the work's own last write. LeaseLost unless the row
        still names this owner and generation."""
        await self._fenced(
            job, conn, status=status, error=error[:2000] if error else None, lease_expires_at=None,
            finished_at=self.now(),
        )  # fmt: skip


__all__ = ["CLAIM_JOBS", "MAX_LAPSES", "Job", "JobRow", "Jobs", "LeaseLost", "jobs_table"]
