"""A transaction that holds a row goes on while others wait for that row, by failure mode: the waiting statements take
every thread the driver runs on, so the holder's next statement, and with it its commit, never starts; or a wait never
ends, or ends as an error nobody may try again, or takes its connection with it."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_service_kit.settings import Settings
from ops_store.backends import backends
from ops_store.conformance import engine_for, sql_server_database
from ops_store.database import open_database
from ops_store.dialect import lock_key
from ops_store.retry import try_again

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


@pytest.mark.parametrize("waiters", [1, THREADS - 1, THREADS], ids=["one_waits", "one_thread_left", "all_threads_wait"])
async def test_the_holder_of_a_row_goes_on_while_others_wait_for_it(engine: AsyncEngine, waiters: int) -> None:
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
        f"{waiters} waiting: the holder's next statement took {took:.1f} s and {gave_up} gave up"
    )


@pytest.mark.parametrize("waits_for", ["row", "key"])
async def test_a_wait_for_a_lock_ends_and_may_be_tried_again(engine: AsyncEngine, waits_for: str) -> None:
    if engine.dialect.name != "mssql":
        pytest.skip("a wait on PostgreSQL has no limit")
    write = rows.update().where(rows.c.id == 1).values(n=rows.c.n + 1)

    async def save(c: AsyncConnection) -> None:
        await (lock_key(c, "one") if waits_for == "key" else c.execute(write))

    async with engine.begin() as c:
        await c.run_sync(rows.metadata.drop_all)
        await c.run_sync(rows.metadata.create_all)
        await c.execute(rows.insert().values(id=1, n=0))
        limit = (await c.execute(sa.text("SELECT @@LOCK_TIMEOUT"))).scalar_one()
    assert limit == Settings().db.lock_wait_s * 1000
    async with engine.begin() as holder:
        await save(holder)
        async with engine.connect() as c:
            await c.execute(sa.text("SET LOCK_TIMEOUT 500"))
            with pytest.raises(DBAPIError) as refused:
                await save(c)
            said = (type(refused.value.orig), refused.value.orig.args if refused.value.orig else None)
            assert try_again(refused.value) and not refused.value.connection_invalidated, said
            await c.rollback()
            # The same connection goes on, and is given back as it came.
            await c.execute(sa.text(f"SET LOCK_TIMEOUT {limit}"))
            await c.commit()
    async with engine.begin() as c:
        await save(c)
