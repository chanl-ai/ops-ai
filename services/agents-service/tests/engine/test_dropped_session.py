"""A database session that ends under a statement, on PostgreSQL and SQL Server, by failure mode: a dropped session
reads as the engine's own fault, so the run fails for good instead of being tried again; a statement the database
refused reads as an outage, so it is tried again for nothing."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_engine.compiler import failure_code
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.engine.test_database_outage import until

# This session's id, how another session ends it, and how many sessions still hold the id, by dialect. On SQL Server the
# id is read from a table, which opens a transaction: outside one the driver reconnects by itself.
SESSION = {
    "postgresql": (
        "select pg_backend_pid()",
        "select pg_terminate_backend({id})",
        "select count(*) from pg_stat_activity where pid = {id}",
    ),
    "mssql": (
        "select top 1 @@spid from sys.objects",
        "kill {id}",
        "select count(*) from sys.dm_exec_sessions where session_id = {id}",
    ),
}


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


async def test_a_dropped_session_is_an_outage_and_a_refused_statement_is_not(engine: AsyncEngine) -> None:
    own, kill, count = SESSION[engine.dialect.name]
    async with engine.connect() as c, engine.connect() as other:
        # SQL Server refuses KILL inside a transaction.
        await other.execution_options(isolation_level="AUTOCOMMIT")
        session = int((await c.execute(sa.text(own))).scalar_one())
        await other.execute(sa.text(kill.format(id=session)))

        async def ended() -> bool:
            return not await other.scalar(sa.text(count.format(id=session)))

        await until("the session has ended", ended, within=20)
        with pytest.raises(DBAPIError) as dropped:
            await c.execute(sa.text("select 1"))
    codes = [failure_code(dropped.value)]
    for refused in ("select 1 from no_such_table", "insert into engine_runs (id) values ('r1')"):
        async with engine.connect() as c:
            with pytest.raises(DBAPIError) as error:
                await c.execute(sa.text(refused))
        codes.append(failure_code(error.value))
    assert codes == ["unavailable", "internal_error", "internal_error"], repr(dropped.value)
