"""A transaction that holds a row goes on while others wait for that row, by failure mode: the waiting statements take
every thread the driver runs on, so the holder's next statement, and with it its commit, never starts."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.settings import Settings
from ops_store.backends import backends
from ops_store.conformance import engine_for, sql_server_database
from ops_store.database import open_database

SQL_SERVER = (os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD"))
# What a waiting statement gives up after, so a red test ends by itself.
GIVES_UP_S = 20
# The event loop's own threads (ThreadPoolExecutor's default).
THREADS = min(32, (os.cpu_count() or 1) + 4)

rows = sa.Table(
    "waiting_threads", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True), sa.Column("n", sa.Integer)
)


@pytest.fixture(params=["postgresql", "mssql"])
async def engine(request: pytest.FixtureRequest) -> AsyncIterator[AsyncEngine]:
    with sql_server_database("ops_waits", *SQL_SERVER) as mssql:
        if request.param == "mssql":
            if mssql is None:
                pytest.skip("set OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD to run on SQL Server")
            url = mssql
        else:
            (backend,) = backends(Settings().database_url)
            await (await engine_for(backend)).dispose()
            url = backend.url
        e = open_database(url, pool_size=THREADS + 2, max_overflow=0)
        yield e
        await e.dispose()


@pytest.mark.parametrize(
    ("waiters", "threads"),
    [(1, None), (THREADS - 1, None), (THREADS, None), (THREADS, THREADS + 2)],
    ids=["one_waits", "one_thread_left", "all_threads_wait", "a_thread_for_each_connection"],
)
async def test_the_holder_of_a_row_goes_on_while_others_wait_for_it(
    engine: AsyncEngine, waiters: int, threads: int | None
) -> None:
    if threads is not None:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(threads))
    mssql = engine.dialect.name == "mssql"
    limit = f"SET LOCK_TIMEOUT {GIVES_UP_S * 1000}" if mssql else f"SET LOCAL lock_timeout = '{GIVES_UP_S}s'"
    async with engine.begin() as c:
        await c.run_sync(rows.metadata.drop_all)
        await c.run_sync(rows.metadata.create_all)
        await c.execute(rows.insert().values(id=1, n=0))
    write = rows.update().where(rows.c.id == 1).values(n=rows.c.n + 1)
    connected = asyncio.Barrier(waiters + 1)

    async def wait_for_the_row() -> None:
        async with engine.begin() as c:
            await c.execute(sa.text(limit))
            await connected.wait()
            await asyncio.sleep(0.5)
            await c.execute(write)

    waiting = [asyncio.create_task(wait_for_the_row()) for _ in range(waiters)]
    async with engine.begin() as holder:
        await holder.execute(write)
        await connected.wait()
        await asyncio.sleep(1.5)
        began = time.monotonic()
        await holder.execute(sa.select(rows.c.n))
        took = time.monotonic() - began
    ended = await asyncio.gather(*waiting, return_exceptions=True)
    gave_up = sum(e is not None for e in ended)
    assert (took < 5, gave_up) == (True, 0), (
        f"{waiters} waiting on {threads or THREADS} threads: the holder's next statement took {took:.1f} s and "
        f"{gave_up} gave up"
    )
