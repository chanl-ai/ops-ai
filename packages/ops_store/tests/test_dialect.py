"""ops_store.dialect, by failure mode: a helper that renders the wrong form for a database (compiled for
PostgreSQL and SQL Server, no server needed), a row lock or claim that does not hold a second writer, an upsert that
inserts twice, and a clock read from the host (the tenant setting is test_isolation_context's). The live cases run on
the PostgreSQL conformance database; SQL Server runs them."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import mssql, mysql, postgresql, sqlite
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_service_kit.settings import MSSQL_EMBEDDING_WIDTH, Settings
from ops_store.backends import backends
from ops_store.conformance import engine_for
from ops_store.dialect import (
    MSSQL_VECTOR_WIDTH,
    claim,
    db_after,
    db_epoch,
    db_now,
    dialect_of,
    full_text,
    insert_ignore,
    json_array_has,
    json_fragment,
    json_text,
    lock_key,
    lock_limit,
    locked,
    upsert,
    vector_distance,
    vector_index_ddl,
    vector_search_setup,
    vector_text,
)
from ops_store.search import contains
from ops_store.testing import lock_limit_ms

meta = sa.MetaData()
work = sa.Table(
    "store_test_dialect_work",
    meta,
    sa.Column("id", sa.String(16), primary_key=True),
    sa.Column("due", sa.Float(asdecimal=False), nullable=False),
    sa.Column("body", sa.JSON),
    sa.Column("n", sa.Integer, nullable=False, default=0),
)
PG, MS = postgresql.dialect(), mssql.dialect()


def sql(stmt: Any, dialect: sa.Dialect) -> str:
    return " ".join(str(stmt.compile(dialect=dialect)).split())


# Compiled for each database ---------------------------------------------------------------------------------------


def test_a_row_lock_renders_on_both_databases() -> None:
    q = locked(sa.select(work).where(work.c.id == "a"), work)
    assert sql(q, PG).endswith("FOR UPDATE")
    assert "FROM store_test_dialect_work WITH (UPDLOCK, ROWLOCK)" in sql(q, MS)
    # The bare form this replaces: SQL Server receives a plain SELECT, the lock gone with no error.
    assert "WITH (" not in sql(sa.select(work).with_for_update(), MS)


def test_a_claim_skips_held_rows_and_takes_the_oldest_on_both_databases() -> None:
    q = claim(sa.select(work).order_by(work.c.due).limit(1), work)
    # `OF <table>`: a claim that joins another table locks only the rows it takes (dialect.claim).
    assert sql(q, PG).endswith("LIMIT %(param_1)s::INTEGER FOR UPDATE OF store_test_dialect_work SKIP LOCKED")
    ms = sql(q, MS)
    assert (
        ms.startswith("SELECT TOP")
        and "WITH (UPDLOCK, ROWLOCK, READPAST)" in ms
        and ms.endswith("ORDER BY store_test_dialect_work.due")
    )


def test_an_upsert_renders_on_conflict_and_merge() -> None:
    row = {"id": "a", "due": 1.0, "n": 1}
    assert "ON CONFLICT (id) DO UPDATE SET due = excluded.due, n = excluded.n" in sql(
        upsert(PG, work, row, keys=["id"]), PG
    )
    ms = sql(upsert(MS, work, row, keys=["id"], returning=["n"]), MS)
    assert ms.startswith("MERGE INTO store_test_dialect_work WITH (HOLDLOCK) AS t USING (VALUES (:v_0, :v_1, :v_2))")
    assert "WHEN MATCHED THEN UPDATE SET t.due = s.due, t.n = s.n" in ms and ms.endswith("OUTPUT inserted.n;")


def test_an_insert_that_ignores_a_taken_key_renders_on_both_databases() -> None:
    assert sql(insert_ignore(PG, work, {"id": "a", "due": 1.0}, keys=["id"]), PG).endswith(
        "ON CONFLICT (id) DO NOTHING"
    )
    ms = sql(insert_ignore(MS, work, {"id": "a", "due": 1.0}, keys=["id"]), MS)
    assert "WHERE NOT (EXISTS (SELECT" in ms and "WITH (UPDLOCK, HOLDLOCK)" in ms


def test_an_ignored_insert_takes_a_database_expression_as_a_value_on_sql_server() -> None:
    # A lease's times are the database's clock; SQL Server's form selects the row, so a value may be an expression.
    ms = sql(insert_ignore(MS, work, {"id": "a", "due": db_epoch() + 30}, keys=["id"]), MS)
    assert "DATEDIFF_BIG" in ms and "AS due" in ms


def test_the_clock_is_the_database_s_on_both_databases() -> None:
    q = sa.select(db_now(), db_epoch(), db_after(sa.literal(5.0)))
    pg = sql(q, PG)
    assert "now() AS" in pg and "extract(epoch from now())" in pg and "(now() + make_interval(secs =>" in pg
    ms = sql(q, MS)
    assert "SYSDATETIMEOFFSET()" in ms and "DATEDIFF_BIG(millisecond, '1970-01-01', SYSUTCDATETIME())" in ms
    assert "DATEADD(millisecond" in ms and "CURRENT_TIMESTAMP" not in ms


def test_full_text_renders_a_match_and_a_contains_predicate() -> None:
    q = sa.select(work.c.id).where(full_text(MS, work.c.id, 'rate NEAR "x"'))
    assert sql(q, MS).endswith("WHERE CONTAINS(store_test_dialect_work.id, :param_1)")
    assert "@@ plainto_tsquery" in sql(sa.select(work.c.id).where(full_text(PG, work.c.id, "rate")), PG)


def test_json_fields_render_on_both_databases_and_refuse_a_key_that_is_not_a_name() -> None:
    col = work.c.id
    q = sa.select(json_text(col, "pinned"), json_fragment(col, "kbIds")).where(json_array_has(col, "kbIds", "kb_1"))
    pg, ms = sql(q, PG), sql(q, MS)
    assert "->> 'pinned'" in pg and "jsonb_exists" in pg
    assert "JSON_VALUE(store_test_dialect_work.id, '$.pinned')" in ms and "OPENJSON(" in ms and "JSON_QUERY(" in ms
    # SQL Server has no boolean type: a condition must never be compared with 0 or 1.
    either = sa.or_(json_array_has(col, "kbIds", "a"), json_array_has(col, "kbIds", "b"))
    flagged = sa.select(col).where(col == "x", either)
    flagged = sql(flagged.where(~json_array_has(col, "kbIds", "c")), MS)
    assert ") = 1" not in flagged and ") = 0" not in flagged, flagged
    with pytest.raises(ValueError):
        json_text(col, "a'); drop table x; --")


def test_a_database_that_is_not_supported_is_refused() -> None:
    with pytest.raises(NotImplementedError, match="mysql is not a supported database"):
        dialect_of(mysql.dialect())


# Live on PostgreSQL -----------------------------------------------------------------------------------------------


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    (b,) = backends(Settings().database_url)
    e = await engine_for(b)
    async with e.begin() as c:
        await c.run_sync(meta.drop_all)
        await c.run_sync(meta.create_all)
        await c.execute(work.insert(), [{"id": "old", "due": 1.0, "n": 0}, {"id": "new", "due": 2.0, "n": 0}])
    yield e
    async with e.begin() as c:
        await c.run_sync(meta.drop_all)
    await e.dispose()


async def _waits(c: AsyncConnection, stmt: Any) -> bool:
    """Whether `stmt` waits on another transaction's lock: PostgreSQL gives up after lock_timeout instead."""
    await c.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
    try:
        await c.execute(stmt)
    except DBAPIError as e:
        assert "lock timeout" in str(e).lower() or "canceling statement due to lock timeout" in str(e)
        return True
    return False


async def test_a_locked_row_holds_a_second_writer_until_the_first_commits(engine: AsyncEngine) -> None:
    row = locked(sa.select(work).where(work.c.id == "old"), work)
    async with engine.connect() as a, engine.connect() as b:
        await a.begin()
        await a.execute(row)
        await b.begin()
        assert await _waits(b, row), "a second writer read the row while the first held it"
        await b.rollback()
        await a.commit()
        await b.begin()
        assert not await _waits(b, row)
        await b.rollback()


async def test_a_claim_takes_the_oldest_due_row_and_a_second_claim_skips_it(engine: AsyncEngine) -> None:
    oldest = claim(sa.select(work.c.id).order_by(work.c.due).limit(1), work)
    async with engine.connect() as a, engine.connect() as b:
        await a.begin()
        assert (await a.execute(oldest)).scalar_one() == "old"
        await b.begin()
        assert (await b.execute(oldest)).scalar_one() == "new"
        await b.rollback()
        await a.rollback()


async def test_a_locked_key_holds_a_second_transaction(engine: AsyncEngine) -> None:
    async with engine.connect() as a, engine.connect() as b:
        await a.begin()
        await lock_key(a, "thread:t1")
        await b.begin()
        await b.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
        with pytest.raises(DBAPIError, match="lock timeout"):
            await lock_key(b, "thread:t1")
        await b.rollback()
        await a.commit()


async def test_a_lock_limit_ends_a_wait_and_holds_for_its_block_only(engine: AsyncEngine) -> None:
    row = locked(sa.select(work).where(work.c.id == "old"), work)
    async with engine.connect() as a, engine.connect() as b:
        await a.execute(row)
        # The connection has a limit of its own, as a service's may.
        server = dialect_of(b) == "mssql"
        await b.execute(sa.text("SET LOCK_TIMEOUT 10000" if server else "SET lock_timeout = 10000"))
        await b.commit()
        with pytest.raises(DBAPIError, match=r"lock timeout|Lock request time out"):
            async with lock_limit(b, 0.2):
                await b.execute(row)
        await b.rollback()
        assert await lock_limit_ms(b) == 10_000, "a block that failed"
        async with lock_limit(b, 0.2):
            async with lock_limit(b, 0.1):
                assert await lock_limit_ms(b) == 100
            assert await lock_limit_ms(b) == 200, "the block around it"
        assert await lock_limit_ms(b) == 10_000


class _RefusesTheReset:
    """A SQL Server connection with a limit of 10 s that a cut-off statement left busy: it takes another limit and
    refuses to go back to its own."""

    dialect = MS
    invalidated = False

    def __init__(self, *, cut_off: bool) -> None:
        self.cut_off = cut_off

    async def scalar(self, _: sa.TextClause) -> int:
        return 10_000

    async def execute(self, stmt: sa.TextClause) -> None:
        if self.cut_off and str(stmt) == "SET LOCK_TIMEOUT 200":
            raise asyncio.CancelledError("cut off")
        if str(stmt) == "SET LOCK_TIMEOUT 10000":
            raise DBAPIError(str(stmt), None, Exception("Connection is busy"))

    async def invalidate(self) -> None:
        self.invalidated = True


@pytest.mark.parametrize(
    ("block", "raised", "said"),
    [
        ("cut off as the limit is set", asyncio.CancelledError, "cut off"),
        ("failed", ValueError, "first"),
        ("ended well", DBAPIError, "busy"),
    ],
)
async def test_a_connection_that_keeps_its_lock_limit_is_discarded_and_the_first_error_raised(
    block: str, raised: type[BaseException], said: str
) -> None:
    conn = _RefusesTheReset(cut_off=raised is asyncio.CancelledError)
    with pytest.raises(raised, match=said):
        async with lock_limit(cast(AsyncConnection, conn), 0.2):
            if block == "failed":
                raise ValueError("first")
    assert conn.invalidated, "it went back to the pool with a limit on it"


async def test_an_upsert_inserts_once_and_then_updates(engine: AsyncEngine) -> None:
    async with engine.begin() as c:
        row = {"id": "u", "due": 3.0, "body": {"a": 1}, "n": 1}
        await c.execute(upsert(c, work, row, keys=["id"]))
        await c.execute(upsert(c, work, {**row, "n": 2}, keys=["id"]))
        await c.execute(insert_ignore(c, work, {**row, "n": 9}, keys=["id"]))
        rows = (await c.execute(sa.select(work.c.n, work.c.body).where(work.c.id == "u"))).all()
    assert [tuple(r) for r in rows] == [(2, {"a": 1})]


async def test_concurrent_upserts_of_one_key_leave_one_row(engine: AsyncEngine) -> None:
    async def one(n: int) -> None:
        async with engine.begin() as c:
            await c.execute(upsert(c, work, {"id": "race", "due": 1.0, "n": n}, keys=["id"]))

    await asyncio.gather(*(one(n) for n in range(8)))
    async with engine.connect() as c:
        assert (await c.execute(sa.select(sa.func.count()).where(work.c.id == "race"))).scalar_one() == 1


async def test_the_clock_reads_the_database(engine: AsyncEngine) -> None:
    async with engine.connect() as c:
        now, epoch, later = (await c.execute(sa.select(db_now(), db_epoch(), db_after(sa.literal(60.0))))).one()
    assert abs(now.timestamp() - epoch) < 1 and 59 < (later - now).total_seconds() < 61


async def test_a_search_for_brackets_matches_the_brackets_only(engine: AsyncEngine) -> None:
    # On SQL Server `[draft]` unescaped is a character class matching any one of d, r, a, f, t.
    assert "ESCAPE" in sql(sa.select(work.c.id).where(contains(work.c.id, "[d]")), MS)
    async with engine.begin() as c:
        await c.execute(work.insert(), [{"id": "[d]", "due": 3.0}, {"id": "d", "due": 4.0}])
        found = (await c.execute(sa.select(work.c.id).where(contains(work.c.id, "[d]")))).scalars().all()
    assert found == ["[d]"]


def test_vector_search_has_one_body_per_database_and_none_where_it_cannot_run() -> None:
    """A width that is not a number would be written into the SQL; a database with no vector type must refuse rather
    than run a distance it cannot compute."""
    near = sa.select(vector_distance(sa.column("e"), [1.0], 64))
    assert "::vector(64) <=> (" in sql(near, PG) and "VECTOR_DISTANCE('cosine'" in sql(near, MS)
    with pytest.raises(NotImplementedError):
        near.compile(dialect=sqlite.dialect())
    with pytest.raises(ValueError):
        vector_distance(sa.column("e"), [1.0], "64); DROP TABLE x; --")  # type: ignore[arg-type]
    assert vector_index_ddl("mssql", "t", "e", 64) is None
    assert vector_text([1, 0.5], "postgresql") == "[1.0,0.5]"
    # SQL Server's column has one width: a narrower vector is filled up, a wider one never cut.
    assert MSSQL_VECTOR_WIDTH == MSSQL_EMBEDDING_WIDTH
    assert vector_text([1, 0.5], "mssql").split(",")[:3] == ["[1.0", "0.5", "0"]
    assert vector_text([1, 0.5], "mssql").count(",") == MSSQL_VECTOR_WIDTH - 1
    with pytest.raises(ValueError, match="holds 1536"):
        vector_text([0.1] * (MSSQL_VECTOR_WIDTH + 1), "mssql")


def test_a_filtered_vector_search_scans_on_past_the_first_candidates() -> None:
    (setup,) = vector_search_setup("postgresql")
    assert "'hnsw.iterative_scan', 'relaxed_order', true" in setup and "'force_custom_plan', true" in setup
    assert vector_search_setup("mssql") == []
