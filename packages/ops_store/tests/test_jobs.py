"""Background jobs on the database, by failure mode: two workers take one job, a worker that lost its lease
finishes over the one that took the job, a busy model's snooze uses up a try, a second ask for an open key ends the
caller's transaction, and one team's bulk upload takes every slot while another team waits.

`ops_store.jobs` is not built yet; these tests fix the names a service builds on, kept to what a claim needs:

  jobs_table(metadata, name) -> Table       one row per (tenant_id, kind, key) for the life of the work; columns id,
                                            tenant_id, team, kind, key, status, claimed_by, lease_expires_at,
                                            available_at, attempts, lapses, generation
  Jobs(engine, table, owner, ttl, *, now=, slots=)
                                            `now` is the SQL expression a lease is judged by (the database's clock by
                                            default; a test passes `LeaseClock.sql`), and the one `enqueue` stamps
                                            `available_at` from, so a frozen clock sees a new job as due. `slots` is
                                            how many jobs this worker runs at once: a claim first leaves out a team
                                            holding half of them while another team has a job due, and takes any due
                                            job when that finds none
    await enqueue(conn, tenant_id=, team=, kind=, key=) -> (row, created)    on the caller's connection, one row per key
    await claim() -> Job | None            Job has id, team, key, attempts, lapses, generation; a claim raises
                                           generation and, when the lease had lapsed, lapses; attempts counts the claim
    await snooze(job, seconds)             queued again, due `seconds` on, the claim's try given back
    await finish(job, status, error=None)  raises LeaseLost unless the row still names this owner and generation
  LeaseLost
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from importlib import import_module
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.settings import Settings
from ops_store.backends import backends
from ops_store.conformance import LeaseClock, engine_for, sql_server_database
from ops_store.database import open_database

SQL_SERVER = (os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD"))
TTL = 90
CONTENDERS = 6
SLOTS = 2


@pytest.fixture(params=["postgresql", "mssql"])
async def engine(request: pytest.FixtureRequest) -> AsyncIterator[AsyncEngine]:
    with sql_server_database("ops_jobs", *SQL_SERVER) as mssql:
        if request.param == "mssql":
            if mssql is None:
                pytest.skip("set OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD to run on SQL Server")
            url = mssql
        else:
            (backend,) = backends(Settings().database_url)
            await (await engine_for(backend)).dispose()
            url = backend.url
        e = open_database(url)
        yield e
        await e.dispose()


@dataclass
class Rig:
    engine: AsyncEngine
    meta: sa.MetaData = field(default_factory=sa.MetaData)
    clock: LeaseClock = field(default_factory=LeaseClock)

    async def build(self, plan_test: int) -> tuple[ModuleType, sa.Table, sa.Table]:
        """The jobs module, its table and a side table a caller writes in the same transaction, created fresh."""
        try:
            module = import_module("ops_store.jobs")
        except ModuleNotFoundError:
            pytest.fail(f"plan test {plan_test}: ops_store.jobs is not built, so there is no job claim to run")
        table: sa.Table = module.jobs_table(self.meta, "store_test_jobs")
        notes = sa.Table("store_test_jobs_notes", self.meta, sa.Column("id", sa.String(32), primary_key=True))
        async with self.engine.begin() as c:
            await c.run_sync(self.meta.drop_all)
            await c.run_sync(self.meta.create_all)
        return module, table, notes

    def queue(self, module: ModuleType, table: sa.Table, owner: str) -> Any:
        return module.Jobs(self.engine, table, owner, TTL, now=self.clock.sql, slots=SLOTS)

    async def row(self, table: sa.Table, job_id: int) -> Any:
        async with self.engine.begin() as c:
            return (await c.execute(sa.select(table).where(table.c.id == job_id))).mappings().one()


@pytest.fixture
async def rig(engine: AsyncEngine) -> AsyncIterator[Rig]:
    r = Rig(engine)
    yield r
    async with engine.begin() as c:
        await c.run_sync(r.meta.drop_all)


async def enqueue(queue: Any, engine: AsyncEngine, key: str = "file-1", team: str = "team_a") -> Any:
    async with engine.begin() as conn:
        row, created = await queue.enqueue(conn, tenant_id="t1", team=team, kind="reading", key=key)
    assert created, "a key with no open job gets a new one"
    return row


async def test_two_workers_claiming_one_due_job_do_not_both_get_it(rig: Rig) -> None:
    jobs, table, _ = await rig.build(1)
    queues = [rig.queue(jobs, table, f"w{i}") for i in range(CONTENDERS)]
    await enqueue(queues[0], rig.engine)
    got = await asyncio.gather(*(q.claim() for q in queues))
    assert sum(g is not None for g in got) == 1, (
        f"{CONTENDERS} workers claimed one job {sum(g is not None for g in got)} times"
    )


async def test_a_worker_that_lost_its_lease_cannot_finish_over_the_one_that_took_the_job(rig: Rig) -> None:
    jobs, table, _ = await rig.build(2)
    a, b = rig.queue(jobs, table, "a"), rig.queue(jobs, table, "b")
    await enqueue(a, rig.engine)
    first = await a.claim()
    assert first is not None
    rig.clock.advance(TTL * 1.5)
    second = await b.claim()
    assert second is not None and second.id == first.id and second.generation > first.generation
    with pytest.raises(jobs.LeaseLost):
        await a.finish(first, "failed", error="late")
    held = await rig.row(table, first.id)
    assert (held["status"], held["claimed_by"]) == ("claimed", "b"), dict(held)
    await b.finish(second, "done")
    with pytest.raises(jobs.LeaseLost):
        await a.finish(first, "failed", error="late")
    assert (await rig.row(table, first.id))["status"] == "done"


async def test_a_snoozed_job_waits_and_the_snooze_costs_no_try(rig: Rig) -> None:
    jobs, table, _ = await rig.build(3)
    q = rig.queue(jobs, table, "w1")
    await enqueue(q, rig.engine)
    claimed = await q.claim()
    assert claimed is not None and claimed.attempts == 1
    await q.snooze(claimed, 20)
    rig.clock.advance(19)
    assert await q.claim() is None, "a snoozed job is not due before its wait is over"
    rig.clock.advance(2)
    again = await q.claim()
    assert again is not None and again.id == claimed.id
    assert again.attempts == 1, f"the snooze used a try: {again.attempts} tries after one real claim"


async def test_asking_for_a_key_with_an_open_job_returns_it_and_keeps_the_callers_transaction(rig: Rig) -> None:
    jobs, table, notes = await rig.build(4)
    q = rig.queue(jobs, table, "w1")
    opened = await enqueue(q, rig.engine)
    async with rig.engine.begin() as conn:
        row, created = await q.enqueue(conn, tenant_id="t1", team="team_a", kind="reading", key="file-1")
        # PostgreSQL ends a transaction at a duplicate key; the caller's own write after the ask must still land.
        await conn.execute(notes.insert().values(id="after-the-ask"))
    assert not created and row["id"] == opened["id"], (created, dict(row))
    async with rig.engine.begin() as c:
        assert (await c.execute(sa.select(sa.func.count()).select_from(notes))).scalar_one() == 1
        assert (await c.execute(sa.select(sa.func.count()).select_from(table))).scalar_one() == 1


async def test_a_team_holding_its_share_of_the_slots_is_skipped_while_another_team_waits(rig: Rig) -> None:
    jobs, table, _ = await rig.build(5)
    q = rig.queue(jobs, table, "w1")
    for key in ("a-1", "a-2", "a-3"):  # team A's bulk upload, oldest first
        await enqueue(q, rig.engine, key, team="team_a")
        rig.clock.advance(1)
    await enqueue(q, rig.engine, "b-1", team="team_b")
    first, second = await q.claim(), await q.claim()
    assert first is not None and second is not None
    claimed = (first.key, second.key)
    assert claimed == ("a-1", "b-1"), f"claimed {claimed}: team B's job goes next while team A holds half the slots"
    await q.finish(second, "done")
    third = await q.claim()
    assert third is not None and third.key == "a-2", "with no other team waiting, team A takes the free slot"
