"""The places PostgreSQL and SQL Server differ, each written once (decisions/database-support.md). Stores
build every statement with SQLAlchemy Core and reach for one of these where Core has no portable form. Each renders
for postgresql, mssql and sqlite (the unit tests' database); any other dialect is refused.

  q = locked(sa.select(t).where(t.c.id == i), t)                 # a row lock held to the end of the transaction
  q = claim(sa.select(t).where(due).order_by(t.c.due).limit(1), t)   # a queue claim: skips rows another holds
  await conn.execute(delete_unheld(conn, t, t.c.at < cutoff))   # a sweep: deletes only rows no one else holds
  await conn.execute(upsert(conn, t, row, keys=["id"]))           # insert, or update the row with the same key
  await conn.execute(insert_ignore(conn, t, row, keys=["id"]))    # insert unless a row with the same key exists
  await lock_key(conn, f"thread:{thread_id}")                     # one writer per key until the transaction ends
  async with lock_limit(conn, 0.9): ...                           # a lock not given in that time is an error
  t.c.due_at <= db_now(); db_epoch(); db_after(seconds)           # the database's clock, never the host's

`with_for_update()` alone renders nothing on SQL Server, so a lock taken that way vanishes there with no error; the
portability check refuses it outside this package.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects import mssql, postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.functions import FunctionElement

from .retry import KEY_LOCK_REFUSED

SUPPORTED = ("postgresql", "mssql", "sqlite")
Bind = sa.Connection | sa.Engine | AsyncConnection | AsyncEngine | sa.Dialect

# The execution option on a statement the isolation layer runs to enter or leave a transaction's scope or role. A
# request's statement count leaves these out: PostgreSQL needs one per transaction and SQL Server two (and two more
# around a system block), so a route's budget counts only its own statements and holds on both databases.
ISOLATION_STATEMENT = "ops_isolation_statement"
ISOLATION = {ISOLATION_STATEMENT: True}


def dialect_of(bind: Bind) -> str:
    name = bind.name if isinstance(bind, sa.Dialect) else bind.dialect.name
    if name not in SUPPORTED:
        raise NotImplementedError(f"ops_store.dialect: {name} is not a supported database ({', '.join(SUPPORTED)})")
    return name


# Many parameter sets ----------------------------------------------------------------------------------------------

_IN_ONE_TRIP = "ops_in_one_trip"


def in_one_trip[S: sa.Executable](statement: S) -> S:
    """`statement`, run with a list of parameters, sent to the database once for the whole list. It stays one execution
    per parameter set, in the list's order, so it takes its row locks in that order. SQL Server's driver otherwise
    makes a round trip for each set; PostgreSQL's already sends them together.

    Short keys only: a batch with long text, NULLs, dates and JSON fails on SQL Server with HY104."""
    return statement.execution_options(**{_IN_ONE_TRIP: True})


@event.listens_for(sa.Engine, "before_cursor_execute")
def _send_together(
    conn: sa.Connection, cursor: Any, _statement: str, _parameters: Any, context: Any, executemany: bool
) -> None:
    # The cursor is this execution's own, so the setting reaches no other statement.
    if executemany and conn.dialect.name == "mssql" and context.execution_options.get(_IN_ONE_TRIP):
        cursor.fast_executemany = True


# Row locks and queue claims ---------------------------------------------------------------------------------------

_ROW_LOCK = "WITH (UPDLOCK, ROWLOCK)"
_CLAIM_LOCK = "WITH (UPDLOCK, ROWLOCK, READPAST)"
_KEY_RANGE_LOCK = "WITH (UPDLOCK, HOLDLOCK)"
# The table hints this module attaches; an install-wide block refuses any other hint text (`isolation`).
LOCK_HINTS = frozenset({_ROW_LOCK, _CLAIM_LOCK, _KEY_RANGE_LOCK})


def locked[S: sa.Select[*tuple[Any, ...]]](query: S, table: sa.FromClause) -> S:
    """`query` with the rows it reads from `table` locked until the transaction ends: FOR UPDATE on PostgreSQL,
    UPDLOCK and ROWLOCK on SQL Server. Both forms are attached; each dialect renders only its own."""
    return query.with_for_update().with_hint(table, _ROW_LOCK, "mssql")


def claim[S: sa.Select[*tuple[Any, ...]]](query: S, table: sa.FromClause) -> S:
    """A queue claim: like `locked`, and rows another transaction holds are skipped rather than waited for (SKIP
    LOCKED, READPAST). `query` orders and limits its rows itself, so the oldest due row is taken first everywhere.
    Only `table`'s rows are locked, so `query` may join a grouped subquery (PostgreSQL refuses FOR UPDATE on one)."""
    return query.with_for_update(skip_locked=True, of=table).with_hint(table, _CLAIM_LOCK, "mssql")


def delete_unheld(bind: Bind, table: sa.Table, *where: ColumnElement[bool]) -> sa.Delete:
    """Deletes the rows matching `where` that no other transaction holds, skipping held ones instead of waiting. A
    sweep run inside a transaction that already holds a row must use it: two such sweeps each wait on the row the
    other holds and deadlock, and on SQL Server a scanning delete locks every row it reads, matching or not.
    PostgreSQL deletes by the row ids a SKIP LOCKED select returns; SQL Server reads past held rows (READPAST)."""
    match dialect_of(bind):
        case "postgresql":
            ctid: sa.ColumnClause[Any] = sa.literal_column("ctid")
            free: sa.Select[tuple[Any]] = (
                sa.select(ctid).select_from(table).where(*where).with_for_update(skip_locked=True)
            )
            return table.delete().where(ctid.in_(free))
        case "mssql":
            return table.delete().where(*where).with_hint(_CLAIM_LOCK, dialect_name="mssql")
        case _:
            return table.delete().where(*where)


_PG_KEY_LOCK = sa.select(
    sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(sa.bindparam("key", type_=sa.String), 0))
)
# It waits as long as any statement on the connection does (`database.open_database`). sp_getapplock answers below zero
# when it did not get the lock, and THROW turns that into an error: -1 (the wait ran out) and -3 (picked to end a
# deadlock) as the number `retry.try_again` knows, anything else as a fault.
_MS_KEY_LOCK = sa.text(
    "DECLARE @granted int, @wait int = @@LOCK_TIMEOUT; "
    "EXEC @granted = sp_getapplock @Resource = :key, @LockMode = 'Exclusive', "
    "@LockOwner = 'Transaction', @LockTimeout = @wait; "
    f"IF @granted IN (-1, -3) THROW {KEY_LOCK_REFUSED}, 'ops_store.lock_key: another save holds the lock', 1; "
    "IF @granted < 0 THROW 51000, 'ops_store.lock_key: lock not granted', 1;"
)
# The statements `lock_key` sends, built once here. An install-wide block lets these objects through by identity
# (`isolation`), so an equal statement built anywhere else, or the same text, is still refused; only the key varies.
KEY_LOCKS = (_PG_KEY_LOCK, _MS_KEY_LOCK)


async def lock_key(conn: AsyncConnection, key: str) -> None:
    """Serialises every transaction that locks `key` until it ends: an advisory lock on PostgreSQL, an application
    lock on SQL Server. SQLite runs one writer at a time, so it needs none."""
    match dialect_of(conn):
        case "postgresql":
            await conn.execute(_PG_KEY_LOCK, {"key": key})
        case "mssql":
            await conn.execute(_MS_KEY_LOCK, {"key": key[:255]})
        case _:
            return


async def _set_lock_timeout(conn: AsyncConnection, ms: int) -> None:
    """Puts SQL Server's lock limit back to `ms`. The setting is the session's, so a pooled connection would carry the
    block's on: one that refuses this, as after a statement cancelled mid-flight, is discarded."""
    if conn.invalidated:
        return
    try:
        await conn.execute(sa.text(f"SET LOCK_TIMEOUT {ms}"))
    except BaseException:
        await conn.invalidate()
        raise


@asynccontextmanager
async def lock_limit(conn: AsyncConnection, seconds: float) -> AsyncGenerator[None]:
    """Each statement in the block waits at most `seconds` for each lock, then fails with a DBAPIError, by the
    database's own limit: a statement cut off by the caller instead may go on waiting on the server. After the block
    the connection has the limit it had before it, its own or that of a block around this one.

    On PostgreSQL the limit is the transaction's, so outside one it sets nothing, and after a block that failed it
    lasts until the transaction, or the savepoint around the block, is rolled back. On SQL Server `lock_key` waits by
    it too, and a connection that refuses to go back to its limit is discarded: a block that ended well then fails,
    and its work is rolled back."""
    ms = max(1, round(seconds * 1000))
    match dialect_of(conn):
        case "postgresql":
            had = await conn.scalar(sa.text("SELECT current_setting('lock_timeout')"))
            await conn.execute(sa.text(f"SET LOCAL lock_timeout = {ms}"))
            yield
            # Skipped when the block fails: the rollback to before the block takes the limit back with it.
            await conn.execute(sa.text("SELECT set_config('lock_timeout', :had, true)"), {"had": had})
        case "mssql":
            had = int(await conn.scalar(sa.text("SELECT @@LOCK_TIMEOUT")) or 0)
            try:
                # Inside, as a call cut off here may leave the limit set.
                await conn.execute(sa.text(f"SET LOCK_TIMEOUT {ms}"))
                yield
            except BaseException as first:
                try:
                    await _set_lock_timeout(conn, had)
                except Exception:
                    raise first from first.__cause__
                raise
            await _set_lock_timeout(conn, had)
        case _:
            yield


# Upserts ----------------------------------------------------------------------------------------------------------


def upsert(
    bind: Bind,
    table: sa.Table,
    values: Mapping[str, object],
    *,
    keys: Sequence[str],
    update: Sequence[str] | None = None,
    returning: Sequence[str] = (),
) -> sa.Executable:
    """Inserts `values`, or updates the row whose `keys` match: `update` names the columns to overwrite (default: every
    column given that is not a key). ON CONFLICT on PostgreSQL and SQLite, MERGE WITH (HOLDLOCK) on SQL Server, which
    holds the key range so two concurrent upserts of one key never both insert."""
    changed = [c for c in (update if update is not None else values) if c not in keys]
    name = dialect_of(bind)
    if name == "mssql":
        return _merge(table, values, keys=keys, changed=changed, returning=returning)
    stmt = (postgresql.insert(table) if name == "postgresql" else sqlite.insert(table)).values(dict(values))
    if changed:
        done = stmt.on_conflict_do_update(index_elements=list(keys), set_={c: stmt.excluded[c] for c in changed})
    else:
        done = stmt.on_conflict_do_nothing(index_elements=list(keys))
    return done.returning(*[table.c[c] for c in returning]) if returning else done


def insert_ignore(bind: Bind, table: sa.Table, values: Mapping[str, object], *, keys: Sequence[str]) -> sa.Executable:
    """Inserts `values` unless a row with the same `keys` exists; neither an error nor an update when one does."""
    if dialect_of(bind) != "mssql":
        return upsert(bind, table, values, keys=keys, update=[])
    cols = list(values)

    def value(c: str) -> sa.ColumnElement[Any]:
        # A value may be a SQL expression (the database's clock); anything else is bound as a literal.
        v = values[c]
        if isinstance(v, sa.ColumnElement):
            return cast(sa.ColumnElement[Any], v)
        return sa.literal(v, table.c[c].type)

    row = sa.select(*[value(c).label(c) for c in cols])
    # UPDLOCK and HOLDLOCK keep the key range locked from the check to the insert, so a concurrent insert waits.
    taken = (
        sa.select(sa.literal(1))
        .select_from(table)
        .where(*[table.c[k] == value(k) for k in keys])
        .with_hint(table, _KEY_RANGE_LOCK, "mssql")
    )
    return table.insert().from_select(cols, row.where(~sa.exists(taken)))


def _merge(
    table: sa.Table,
    values: Mapping[str, object],
    *,
    keys: Sequence[str],
    changed: Sequence[str],
    returning: Sequence[str],
) -> sa.Executable:
    prep = mssql.dialect().identifier_preparer
    q = prep.quote
    cols = list(values)
    source = ", ".join(f":v_{i}" for i in range(len(cols)))
    names = ", ".join(q(c) for c in cols)
    on = " AND ".join(f"t.{q(k)} = s.{q(k)}" for k in keys)
    parts = [
        f"MERGE INTO {prep.format_table(table)} WITH (HOLDLOCK) AS t",
        f"USING (VALUES ({source})) AS s ({names})",
        f"ON {on}",
    ]
    if changed:
        parts.append("WHEN MATCHED THEN UPDATE SET " + ", ".join(f"t.{q(c)} = s.{q(c)}" for c in changed))
    parts.append(f"WHEN NOT MATCHED THEN INSERT ({names}) VALUES ({', '.join(f's.{q(c)}' for c in cols)})")  # noqa: S608 - column names go through q()
    if returning:
        parts.append("OUTPUT " + ", ".join(f"inserted.{q(c)}" for c in returning))
    params = [sa.bindparam(f"v_{i}", values[c], type_=table.c[c].type) for i, c in enumerate(cols)]
    text = sa.text(" ".join(parts) + ";").bindparams(*params)
    # `columns`, even with none: SQLAlchemy gives the driver no parameter types for a bare text, and the driver then
    # sends a long string as NTEXT, which a database with a UTF-8 collation refuses.
    return text.columns(*[table.c[c] for c in returning])


# The database's clock ---------------------------------------------------------------------------------------------


class db_now(FunctionElement[Any]):  # noqa: N801 - read as a function in a query
    """The database's current time with its offset: now() on PostgreSQL, SYSDATETIMEOFFSET() on SQL Server.
    `func.now()` renders CURRENT_TIMESTAMP on SQL Server, the server's local time with no offset."""

    type = sa.DateTime(timezone=True)
    inherit_cache = True


class db_epoch(FunctionElement[float]):  # noqa: N801
    """Seconds since 1970 on the database's clock, as a float."""

    type = sa.Float()
    inherit_cache = True


class db_after(FunctionElement[Any]):  # noqa: N801
    """The database's current time plus a number of seconds (a float expression or value)."""

    type = sa.DateTime(timezone=True)
    inherit_cache = True


class db_today(FunctionElement[Any]):  # noqa: N801
    """The date on the database's clock, in the session's time zone."""

    type = sa.Date()
    inherit_cache = True


@compiles(db_today, "mssql")
def _today_mssql(_e: db_today, _c: SQLCompiler, **_kw: Any) -> str:
    return "CAST(SYSDATETIMEOFFSET() AS DATE)"


@compiles(db_today)
def _today_other(_e: db_today, _c: SQLCompiler, **_kw: Any) -> str:
    return "CURRENT_DATE"


@compiles(db_now, "postgresql")
def _now_pg(_e: db_now, _c: SQLCompiler, **_kw: Any) -> str:
    return "now()"


@compiles(db_now, "mssql")
def _now_mssql(_e: db_now, _c: SQLCompiler, **_kw: Any) -> str:
    return "SYSDATETIMEOFFSET()"


@compiles(db_now)
def _now_other(_e: db_now, _c: SQLCompiler, **_kw: Any) -> str:
    return "CURRENT_TIMESTAMP"


@compiles(db_epoch, "postgresql")
def _epoch_pg(_e: db_epoch, _c: SQLCompiler, **_kw: Any) -> str:
    return "extract(epoch from now())"


@compiles(db_epoch, "mssql")
def _epoch_mssql(_e: db_epoch, _c: SQLCompiler, **_kw: Any) -> str:
    return "(CAST(DATEDIFF_BIG(millisecond, '1970-01-01', SYSUTCDATETIME()) AS FLOAT) / 1000.0)"


@compiles(db_epoch)
def _epoch_other(_e: db_epoch, _c: SQLCompiler, **_kw: Any) -> str:
    return "((julianday('now') - 2440587.5) * 86400.0)"


@compiles(db_after, "postgresql")
def _after_pg(e: db_after, c: SQLCompiler, **kw: Any) -> str:
    return f"(now() + make_interval(secs => {c.process(_seconds(e), **kw)}))"


@compiles(db_after, "mssql")
def _after_mssql(e: db_after, c: SQLCompiler, **kw: Any) -> str:
    return f"DATEADD(millisecond, CAST(({c.process(_seconds(e), **kw)}) * 1000 AS BIGINT), SYSDATETIMEOFFSET())"


@compiles(db_after)
def _after_other(e: db_after, c: SQLCompiler, **kw: Any) -> str:
    return f"datetime('now', printf('%+f seconds', {c.process(_seconds(e), **kw)}))"


def _seconds(e: db_after) -> ColumnElement[Any]:
    (seconds,) = e.clauses.clauses
    return seconds  # pyright: ignore[reportReturnType]


# Past the tenant ----------------------------------------------------------------------------------------------


@asynccontextmanager
async def system_tx(engine: AsyncEngine, *, role: str | None = None) -> AsyncGenerator[AsyncConnection]:
    """One transaction as `role`, which reads other tenants' rows of what it is granted, for work claimed before its
    tenant is known; callers go through `ops_store.isolation.system_tx`, which names and logs the reason. PostgreSQL
    switches to it (a BYPASSRLS role); SQL Server impersonates the database user of that name (EXECUTE AS USER), which
    the read predicates pass and its grants limit, table by table and column by column (deploy/database/mssql.py). The
    impersonation outlives the transaction, so it is reverted however it ends: inside the transaction when the block
    succeeds, since a REVERT after the commit begins a second transaction that the request's counters count; after the
    rollback when it fails."""
    async with engine.connect() as conn:
        impersonating = False
        try:
            async with conn.begin():
                match dialect_of(conn):
                    case "postgresql":
                        if role:
                            await conn.execute(sa.text(f"SET LOCAL ROLE {_pg_role(role)}"), execution_options=ISOLATION)
                    case "mssql":
                        if role:
                            await conn.execute(
                                sa.text(f"EXECUTE AS USER = N'{_ms_user(role)}'"), execution_options=ISOLATION
                            )
                            impersonating = True
                    case _:
                        pass
                yield conn
                if impersonating:
                    await conn.execute(sa.text("REVERT"), execution_options=ISOLATION)
                    impersonating = False
        finally:
            if impersonating:
                await conn.execute(sa.text("REVERT"), execution_options=ISOLATION)
            if conn.in_transaction():
                await conn.commit()


def _ms_user(name: str) -> str:
    """A user name for EXECUTE AS, which takes a literal: a code constant, refused if it could close the quote."""
    if not name.replace("_", "").isalnum():
        raise ValueError(f"{name!r} is not a database user name")
    return name


def _pg_role(role: str) -> str:
    return postgresql.dialect().identifier_preparer.quote(role)


# Full-text --------------------------------------------------------------------------------------------------------


def full_text(bind: Bind, column: sa.ColumnElement[Any], query: str) -> sa.ColumnElement[bool]:
    """Rows whose full-text `column` matches the words in `query`: a tsvector match on PostgreSQL, CONTAINS over a
    full-text index on SQL Server. Ranking differs by database and stays with the store that ranks."""
    match dialect_of(bind):
        case "postgresql":
            return column.op("@@")(sa.func.plainto_tsquery("simple", query))
        case "mssql":
            # Each word quoted, so a word that is a CONTAINS operator (AND, NEAR) is searched for, not obeyed.
            words = " AND ".join(f'"{w}"' for w in query.replace('"', " ").split()) or '""'
            return _Contains(column, sa.bindparam(None, words, type_=sa.String()))
        case _:
            return sa.func.lower(column).contains(query.lower())


class _Contains(ColumnElement[bool]):
    """SQL Server's CONTAINS, a predicate rather than a function: it cannot be compared to 1 as a bit would be."""

    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], words: sa.BindParameter[str]) -> None:
        self.column, self.words = column, words


@compiles(_Contains)
def _contains(e: _Contains, c: SQLCompiler, **kw: Any) -> str:
    return f"CONTAINS({c.process(e.column, **kw)}, {c.process(e.words, **kw)})"


# JSON fields --------------------------------------------------------------------------------------------------------

_JSON_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _checked_key(key: str) -> sa.ColumnElement[Any]:
    """The key as a SQL literal; it names a field in code, never a request value, and is refused if it is not a
    plain identifier."""
    if not _JSON_KEY.fullmatch(key):
        raise ValueError(f"ops_store.dialect: {key!r} is not a plain JSON field name")
    return sa.literal_column(f"'{key}'")


class json_text(FunctionElement[str]):  # noqa: N801
    """A top-level scalar field of a JSON column as text, NULL when absent: `->>` on PostgreSQL, JSON_VALUE on SQL
    Server. A boolean reads 'true' on both and '1' on SQLite, so test it with `IN ('true', '1')`."""

    type = sa.String()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], key: str) -> None:
        super().__init__(column, _checked_key(key))


class json_fragment(FunctionElement[str]):  # noqa: N801
    """A top-level array or object field of a JSON column as JSON text, NULL when absent."""

    type = sa.String()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], key: str) -> None:
        super().__init__(column, _checked_key(key))


def _literal_text(literal: Any) -> str:
    """The field name inside a `_checked_key` literal."""
    return str(literal.name).strip("'")


def _key_of(e: FunctionElement[Any]) -> str:
    return _literal_text(e.clauses.clauses[1])


@compiles(json_text, "postgresql")
def _json_text_pg(e: json_text, c: SQLCompiler, **kw: Any) -> str:
    col, key = e.clauses.clauses
    return f"({c.process(col, **kw)} ->> {c.process(key, **kw)})"


@compiles(json_text, "mssql")
def _json_text_mssql(e: json_text, c: SQLCompiler, **kw: Any) -> str:
    return f"JSON_VALUE({c.process(e.clauses.clauses[0], **kw)}, '$.{_key_of(e)}')"


@compiles(json_text)
def _json_text_other(e: json_text, c: SQLCompiler, **kw: Any) -> str:
    return f"CAST(json_extract({c.process(e.clauses.clauses[0], **kw)}, '$.{_key_of(e)}') AS TEXT)"


@compiles(json_fragment, "postgresql")
def _json_fragment_pg(e: json_fragment, c: SQLCompiler, **kw: Any) -> str:
    col, key = e.clauses.clauses
    return f"CAST(({c.process(col, **kw)} -> {c.process(key, **kw)}) AS TEXT)"


@compiles(json_fragment, "mssql")
def _json_fragment_mssql(e: json_fragment, c: SQLCompiler, **kw: Any) -> str:
    return f"JSON_QUERY({c.process(e.clauses.clauses[0], **kw)}, '$.{_key_of(e)}')"


@compiles(json_fragment)
def _json_fragment_other(e: json_fragment, c: SQLCompiler, **kw: Any) -> str:
    return f"json_extract({c.process(e.clauses.clauses[0], **kw)}, '$.{_key_of(e)}')"


class JsonTextLength(FunctionElement[int]):
    """The length of a top-level string field of a JSON column, NULL when the field is absent, JSON null or not a
    string. SQL Server's JSON_VALUE answers NULL for a string over 4000 characters, so a check that reads it cannot
    tell a long string from no string; this reads the whole value (OPENJSON) to tell them apart."""

    type = sa.Integer()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], key: str) -> None:
        super().__init__(column, _checked_key(key))


@compiles(JsonTextLength, "postgresql")
def _json_text_length_pg(e: JsonTextLength, c: SQLCompiler, **kw: Any) -> str:
    col, key = e.clauses.clauses
    col_sql, key_sql = c.process(col, **kw), c.process(key, **kw)
    return (
        f"(CASE WHEN json_typeof(CAST(({col_sql} -> {key_sql}) AS JSON)) = 'string' "
        f"THEN length({col_sql} ->> {key_sql}) END)"
    )


@compiles(JsonTextLength, "mssql")
def _json_text_length_mssql(e: JsonTextLength, c: SQLCompiler, **kw: Any) -> str:
    col, key = e.clauses.clauses
    j = sa.func.openjson(col).table_valued(sa.column("key"), sa.column("value"), sa.column("type")).alias("j")
    # LEN drops trailing spaces; the appended character keeps them counted. Type 1 is a JSON string.
    size = sa.func.len(j.c.value + sa.literal_column("N'.'")) - 1
    whole = sa.select(sa.func.max(size)).where(j.c.key == key, j.c.type == sa.literal_column("1")).scalar_subquery()
    return c.process(whole, **kw)


@compiles(JsonTextLength)
def _json_text_length_other(e: JsonTextLength, c: SQLCompiler, **kw: Any) -> str:
    col, key = c.process(e.clauses.clauses[0], **kw), _key_of(e)
    return f"(CASE WHEN json_type({col}, '$.{key}') = 'text' THEN length(json_extract({col}, '$.{key}')) END)"


class json_array_length(FunctionElement[int]):  # noqa: N801
    """The number of items in the array at a nested path of a JSON column (`"a", "b"` reads `$.a.b`), NULL when the
    path is absent or holds no array."""

    type = sa.Integer()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], *path: str) -> None:
        if not path:
            raise ValueError("ops_store.dialect: json_array_length needs a path")
        # The path is a clause, not an attribute, so two paths never share a cached statement.
        super().__init__(column, sa.literal_column("'" + ".".join(_literal_text(_checked_key(k)) for k in path) + "'"))


def _path_of(e: FunctionElement[Any]) -> list[str]:
    return _key_of(e).split(".")


@compiles(json_array_length, "postgresql")
def _array_length_pg(e: json_array_length, c: SQLCompiler, **kw: Any) -> str:
    col = c.process(e.clauses.clauses[0], **kw)
    at = f"(CAST({col} AS JSON) #> '{{{','.join(_path_of(e))}}}')"
    return f"(CASE WHEN json_typeof({at}) = 'array' THEN json_array_length({at}) END)"


@compiles(json_array_length, "mssql")
def _array_length_mssql(e: json_array_length, c: SQLCompiler, **kw: Any) -> str:
    col, path = c.process(e.clauses.clauses[0], **kw), _key_of(e)
    # JSON_QUERY answers an array or object as its text and a scalar as NULL, so its first character tells an array.
    count = f"(SELECT COUNT(*) FROM OPENJSON({col}, '$.{path}'))"  # noqa: S608 - the path goes through _checked_key
    return f"(CASE WHEN LEFT(JSON_QUERY({col}, '$.{path}'), 1) = '[' THEN {count} END)"


@compiles(json_array_length)
def _array_length_other(e: json_array_length, c: SQLCompiler, **kw: Any) -> str:
    col, path = c.process(e.clauses.clauses[0], **kw), _key_of(e)
    return f"(CASE WHEN json_type({col}, '$.{path}') = 'array' THEN json_array_length({col}, '$.{path}') END)"


class json_array_has(ColumnElement[bool]):  # noqa: N801
    """Rows whose JSON array field `key` holds the string `value`."""

    inherit_cache = True
    # Not Boolean: SQL Server has no boolean type, so a Boolean-typed element in a WHERE is rendered `<it> = 1`,
    # which is invalid when `<it>` is an EXISTS condition.
    type: sa.types.TypeEngine[Any] = sa.types.NullType()

    def __init__(self, column: sa.ColumnElement[Any], key: str, value: str) -> None:
        self.column, self.field = column, _checked_key(key)
        self.value = sa.bindparam(None, value, type_=sa.String())


@compiles(json_array_has, "postgresql")
def _has_pg(e: json_array_has, c: SQLCompiler, **kw: Any) -> str:
    col, key, val = c.process(e.column, **kw), c.process(e.field, **kw), c.process(e.value, **kw)
    return f"jsonb_exists((CAST({col} AS JSONB) -> {key}), {val})"


@compiles(json_array_has, "mssql")
def _has_mssql(e: json_array_has, c: SQLCompiler, **kw: Any) -> str:
    key = _literal_text(e.field)
    col, val = c.process(e.column, **kw), c.process(e.value, **kw)
    return f"EXISTS (SELECT 1 FROM OPENJSON({col}, '$.{key}') WHERE value = {val})"  # noqa: S608 - the key goes through _literal_text


@compiles(json_array_has)
def _has_other(e: json_array_has, c: SQLCompiler, **kw: Any) -> str:
    key = _literal_text(e.field)
    col, val = c.process(e.column, **kw), c.process(e.value, **kw)
    return f"EXISTS (SELECT 1 FROM json_each({col}, '$.{key}') WHERE value = {val})"  # noqa: S608 - the key goes through _literal_text


# JSON read under names and values a request gives, which are bound. SQL Server's OPENJSON refuses text that is neither
# an object nor an array, a stored JSON null among them, so `_opened` reads such a column as empty. It also reads
# damaged text as empty: a condition that something is absent asks `json_intact` or `json_list_size` as well.


def _opened(col: str) -> str:
    return f"OPENJSON(CASE WHEN ISJSON({col}) = 1 THEN {col} END)"


class json_named_text(FunctionElement[str]):  # noqa: N801
    """The field `name`, compared exactly, of a JSON object column as text of any length: NULL when it is absent or
    JSON null. An array or object reads as JSON text whose spacing and escapes are the database's own."""

    type = sa.String()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], name: str) -> None:
        super().__init__(column, exact_text(sa.literal(name, sa.String())))


@compiles(json_named_text, "postgresql")
def _named_pg(e: json_named_text, c: SQLCompiler, **kw: Any) -> str:
    col, name = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"(CAST({col} AS JSONB) ->> {name})"


@compiles(json_named_text, "mssql")
def _named_mssql(e: json_named_text, c: SQLCompiler, **kw: Any) -> str:
    col, name = e.clauses.clauses
    opened = _opened(c.process(col, **kw))
    # MAX, since text stored elsewhere may repeat a name and a scalar subquery may return one row.
    return f"(SELECT MAX(j.[value]) FROM {opened} j WHERE {_utf8_bytes('j.[key]')} = {c.process(name, **kw)})"  # noqa: S608


@compiles(json_named_text)
def _named_other(e: json_named_text, c: SQLCompiler, **kw: Any) -> str:
    col, name = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"(SELECT MAX(CAST(j.value AS TEXT)) FROM json_each({col}) j WHERE j.key = {name})"  # noqa: S608


class json_intact(FunctionElement[Any]):  # noqa: N801
    """Rows whose JSON column can be read: SQL Server keeps JSON as plain text, which may be damaged. A column with no
    value is intact. PostgreSQL refuses anything else when it is stored."""

    # A condition and not a value: see json_array_has.
    type = sa.types.NullType()
    inherit_cache = True


@compiles(json_intact, "mssql")
def _intact_mssql(e: json_intact, c: SQLCompiler, **kw: Any) -> str:
    col = c.process(e.clauses, **kw)
    return f"({col} IS NULL OR ISJSON({col}) = 1 OR {col} = 'null')"


@compiles(json_intact)
def _intact_other(e: json_intact, c: SQLCompiler, **kw: Any) -> str:
    return "(1 = 1)"


class json_list_size(FunctionElement[int]):  # noqa: N801
    """The number of items in a column that is itself a JSON array. On anything else SQL Server answers NULL and
    PostgreSQL raises."""

    type = sa.Integer()
    inherit_cache = True


@compiles(json_list_size, "postgresql")
def _list_size_pg(e: json_list_size, c: SQLCompiler, **kw: Any) -> str:
    return f"jsonb_array_length(CAST({c.process(e.clauses, **kw)} AS JSONB))"


@compiles(json_list_size, "mssql")
def _list_size_mssql(e: json_list_size, c: SQLCompiler, **kw: Any) -> str:
    col = c.process(e.clauses, **kw)
    count = f"(SELECT COUNT(*) FROM {_opened(col)})"  # noqa: S608
    # Nested, since JSON_QUERY raises on text that is not JSON.
    return f"(CASE WHEN ISJSON({col}) = 1 THEN CASE WHEN LEFT(JSON_QUERY({col}, '$'), 1) = '[' THEN {count} END END)"


@compiles(json_list_size)
def _list_size_other(e: json_list_size, c: SQLCompiler, **kw: Any) -> str:
    return f"json_array_length({c.process(e.clauses, **kw)})"


class json_list_has_any(FunctionElement[Any]):  # noqa: N801
    """Rows whose column, itself a JSON array, holds one of the strings `values`, compared exactly."""

    # A condition and not a value: see json_array_has.
    type = sa.types.NullType()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], values: Sequence[str]) -> None:
        if not values:
            raise ValueError("ops_store.dialect: json_list_has_any needs a value to look for")
        super().__init__(column, _text_list(values))


@compiles(json_list_has_any, "postgresql")
def _list_has_pg(e: json_list_has_any, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"jsonb_exists_any(CAST({col} AS JSONB), {_listed_pg(values)})"


@compiles(json_list_has_any, "mssql")
def _list_has_mssql(e: json_list_has_any, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    # Type 1 is a JSON string.
    held = f"j.[type] = 1 AND {_utf8_bytes('j.[value]')} IN {_listed_bytes(values)}"
    return f"EXISTS (SELECT 1 FROM {_opened(col)} j WHERE {held})"  # noqa: S608


@compiles(json_list_has_any)
def _list_has_other(e: json_list_has_any, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    listed = f"(SELECT v.value FROM json_each({values}) v)"  # noqa: S608
    return f"EXISTS (SELECT 1 FROM json_each({col}) j WHERE j.type = 'text' AND j.value IN {listed})"  # noqa: S608


# Text compared as Python compares it --------------------------------------------------------------------------------


def _utf8_bytes(text: str) -> str:
    """SQL Server reads 'uk' and 'uk ' as equal in every collation, and orders text outside the basic plane by its
    UTF-16 halves. The bytes of the text in UTF-8 differ when the text does and order by code point."""
    return f"CAST(CAST({text} AS VARCHAR(MAX)) COLLATE Latin1_General_100_BIN2_UTF8 AS VARBINARY(MAX))"


class exact_text(FunctionElement[str]):  # noqa: N801
    """Text for an equality that a trailing space or a letter's case decides. Wrap both sides."""

    type = sa.String()
    inherit_cache = True


class code_point_text(FunctionElement[str]):  # noqa: N801
    """Text for an order by code point, whatever the database's collation. Wrap both sides."""

    type = sa.String()
    inherit_cache = True


@compiles(code_point_text, "postgresql")
def _code_point_pg(e: code_point_text, c: SQLCompiler, **kw: Any) -> str:
    return f'({c.process(e.clauses, **kw)} COLLATE "C")'


@compiles(exact_text, "mssql")
@compiles(code_point_text, "mssql")
def _bytes_mssql(e: exact_text | code_point_text, c: SQLCompiler, **kw: Any) -> str:
    return _utf8_bytes(c.process(e.clauses, **kw))


@compiles(exact_text)
@compiles(code_point_text)
def _text_other(e: exact_text | code_point_text, c: SQLCompiler, **kw: Any) -> str:
    return c.process(e.clauses, **kw)


def _text_list(values: Sequence[str]) -> sa.BindParameter[str]:
    """`values` as one JSON parameter however many there are: SQL Server takes 2,100 in a statement. A value with a NUL
    character is left out, since PostgreSQL stores none and refuses to read one."""
    return sa.literal(json.dumps([v for v in values if "\0" not in v]), sa.Text())


def _listed_pg(values: str) -> str:
    return f"ARRAY(SELECT jsonb_array_elements_text(CAST({values} AS JSONB)))"


def _listed_bytes(values: str) -> str:
    return f"(SELECT {_utf8_bytes('v.[value]')} FROM OPENJSON({values}) v)"  # noqa: S608


class one_of_exact(FunctionElement[Any]):  # noqa: N801
    """Text equal to one of `values` in every character (`exact_text`), sent as one parameter."""

    # A condition and not a value: see json_array_has.
    type = sa.types.NullType()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[str], values: Sequence[str]) -> None:
        super().__init__(column, _text_list(values))


@compiles(one_of_exact, "mssql")
def _one_exact_mssql(e: one_of_exact, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"{_utf8_bytes(col)} IN {_listed_bytes(values)}"


class one_of_texts(FunctionElement[Any]):  # noqa: N801
    """A column equal to one of `values`, sent as one parameter. The column is read as it is stored, so its index is
    used; its collation must compare bytes, and on SQL Server a trailing space does not count (`one_of_exact`)."""

    # A condition and not a value: see json_array_has.
    type = sa.types.NullType()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[str], values: Sequence[str]) -> None:
        super().__init__(column, _text_list(values))


@compiles(one_of_exact, "postgresql")
@compiles(one_of_texts, "postgresql")
def _one_of_pg(e: one_of_exact | one_of_texts, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"{col} = ANY ({_listed_pg(values)})"


@compiles(one_of_texts, "mssql")
def _one_of_mssql(e: one_of_texts, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    text = "CAST(j.[value] COLLATE Latin1_General_100_BIN2_UTF8 AS VARCHAR(8000))"
    return f"{col} IN (SELECT {text} FROM OPENJSON({values}) j)"  # noqa: S608


@compiles(one_of_exact)
@compiles(one_of_texts)
def _one_of_other(e: one_of_exact | one_of_texts, c: SQLCompiler, **kw: Any) -> str:
    col, values = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"{col} IN (SELECT j.value FROM json_each({values}) j)"  # noqa: S608


class hit_filter(FunctionElement[Any]):  # noqa: N801
    """A condition asked of each row its query has already found. PostgreSQL would otherwise turn a NOT EXISTS into a
    join and plan the whole query around it, so a nearest-first read stops using its vector index."""

    # A condition and not a value: see json_array_has.
    type = sa.types.NullType()
    inherit_cache = True


@compiles(hit_filter, "postgresql")
def _hit_filter_pg(e: hit_filter, c: SQLCompiler, **kw: Any) -> str:
    return f"(({c.process(e.clauses, **kw)}) IS TRUE)"


@compiles(hit_filter)
def _hit_filter_other(e: hit_filter, c: SQLCompiler, **kw: Any) -> str:
    return f"({c.process(e.clauses, **kw)})"


# JSON read in a migration's set-based fill, as SQLAlchemy expressions: the same value Python's json reading gives,
# per dialect. Keys and matches are bound parameters, rendered as literals only in offline SQL.

# OPENJSON's default schema; `type` 1 is a string, 2 a number, 3 true or false, 5 an object.
_OPENJSON = ("key", "value", "type")


def _openjson(doc: ColumnElement[Any], name: str) -> Any:
    return sa.func.openjson(doc).table_valued(*_OPENJSON).alias(name)


def _isjson(doc: ColumnElement[Any], kind: str) -> ColumnElement[Any]:
    # ISJSON's second argument is a keyword (OBJECT, ARRAY), not a value; `kind` is one of those two.
    return sa.func.isjson(doc, sa.literal_column(kind))


def json_whole_number(dialect: str, column: ColumnElement[Any], key: str) -> ColumnElement[int]:
    """`column`'s top-level `key` as Python's `int()` reads a JSON value: a number truncated toward zero, true 1, false
    0; anything else, or a column that is not a JSON object, 0."""
    if dialect == "mssql":
        j = _openjson(sa.case((_isjson(column, "OBJECT") == 1, column)), "j")
        read = sa.case(
            (j.c.type == 2, sa.cast(sa.cast(j.c.value, sa.Float), sa.Integer)),
            (j.c.type == 3, sa.case((j.c.value == "true", 1), else_=0)),
        )
        return sa.func.coalesce(sa.select(read).where(j.c.key == key).scalar_subquery(), 0)
    v = sa.cast(column, postgresql.JSONB)[key]
    kind = sa.func.jsonb_typeof(v)
    as_text = sa.cast(v, sa.Text)
    return sa.case(
        (kind == "number", sa.cast(sa.func.trunc(sa.cast(as_text, sa.Numeric)), sa.Integer)),
        (kind == "boolean", sa.case((as_text == "true", 1), else_=0)),
        else_=0,
    )


def json_first_match_text(
    dialect: str,
    column: ColumnElement[Any],
    *,
    array: str,
    match_key: str,
    match: str,
    path: tuple[str, str],
    max_length: int,
) -> ColumnElement[str | None]:
    """In the list `column`.`array`, the first object whose `match_key` is the string `match`, and its `path` (an
    object key, then a key in it) when that is a string of 1 to `max_length` characters; else NULL, as is a column
    whose `array` is not a list."""
    outer, inner = path
    if dialect == "mssql":
        items = sa.func.json_query(column, f"$.{array}")
        n = _openjson(sa.case(((_isjson(column, "OBJECT") == 1) & (_isjson(items, "ARRAY") == 1), items)), "n")
        p = _openjson(sa.func.json_query(n.c.value, f"$.{outer}"), "p")
        # LEN drops trailing spaces, so a character is added and counted off.
        length = sa.func.len(p.c.value + ".") - 1
        found = (
            sa.select(p.c.value).where(p.c.key == inner, p.c.type == 1, length.between(1, max_length)).scalar_subquery()
        )
        return (
            sa.select(found)
            .where(n.c.type == 5, sa.func.json_value(n.c.value, f"$.{match_key}") == match)
            .order_by(sa.cast(n.c.key, sa.Integer))
            .limit(1)
            .scalar_subquery()
        )
    doc = sa.cast(column, postgresql.JSONB)[array]
    listed = sa.case((sa.func.jsonb_typeof(doc) == "array", doc), else_=sa.func.jsonb_build_array())
    n = sa.func.jsonb_array_elements(listed).table_valued("value", with_ordinality="i").render_derived("n")
    value = sa.cast(n.c.value, postgresql.JSONB)
    box = value[outer][inner]
    text = box.astext
    read = sa.case(
        ((sa.func.jsonb_typeof(box) == "string") & sa.func.length(text).between(1, max_length), text),
    )
    return (
        sa.select(read)
        .where(sa.func.jsonb_typeof(value) == "object", value[match_key] == sa.func.to_jsonb(sa.cast(match, sa.Text)))
        .order_by(n.c.i)
        .limit(1)
        .scalar_subquery()
    )


# Vectors ----------------------------------------------------------------------------------------------------------


# The width of every vector column on SQL Server, where a column holds one width. A narrower vector is filled up with
# zeros, which leaves the cosine distance as it was; a wider one is refused at start-up (ops_service_kit.settings).
MSSQL_VECTOR_WIDTH = 1536


class Vector(sa.types.UserDefinedType[list[float]]):
    """A vector column of any width: pgvector's `vector` on PostgreSQL, `VECTOR(1536)` on SQL Server. Its width lives
    beside it, so the one column holds whichever embedding model the environment uses; an index is per width
    (vector_index_ddl)."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "vector"

    def bind_processor(self, dialect: sa.Dialect) -> Any:
        """A list of floats is sent as text, in the column's width."""

        def process(value: Any) -> Any:
            return value if value is None else vector_text(value, dialect.name)

        return process

    def get_dbapi_type(self, dbapi: Any) -> Any:
        """VARCHAR(MAX) for SQL Server's driver, which otherwise sends a long text as NTEXT: no vector is made of it."""
        return (dbapi.SQL_VARCHAR, 0, 0) if hasattr(dbapi, "SQL_VARCHAR") else None


@compiles(Vector, "mssql")
def _vector_mssql(_t: Vector, _c: Any, **_kw: Any) -> str:
    return f"VECTOR({MSSQL_VECTOR_WIDTH})"


def vector_text(values: Sequence[float], dialect: str) -> str:
    """A vector as the text both databases parse, [0.1,0.2,...], as wide as the database's column needs it."""
    numbers = [repr(float(v)) for v in values]
    if dialect == "mssql":
        if len(numbers) > MSSQL_VECTOR_WIDTH:
            raise ValueError(f"a vector of {len(numbers)} numbers; SQL Server's column holds {MSSQL_VECTOR_WIDTH}")
        numbers += ["0"] * (MSSQL_VECTOR_WIDTH - len(numbers))
    return "[" + ",".join(numbers) + "]"


class vector_distance(FunctionElement[float]):  # noqa: N801
    """The cosine distance between a vector column and a question's vector, both `width` wide: 0 for
    the same direction, 2 for the opposite. The width is in the statement's text, not bound: PostgreSQL's vector index
    holds one width, and a plan made for any value of a parameter cannot use it."""

    type = sa.Float()
    inherit_cache = True

    def __init__(self, column: sa.ColumnElement[Any], query: Sequence[float], width: int) -> None:
        super().__init__(column, sa.literal(query, Vector()), sa.literal_column(str(int(width))))


@compiles(vector_distance)
def _distance_other(_e: vector_distance, c: SQLCompiler, **_kw: Any) -> str:
    raise NotImplementedError(f"{c.dialect.name} has no vector distance")


@compiles(vector_distance, "postgresql")
def _distance_pg(e: vector_distance, c: SQLCompiler, **kw: Any) -> str:
    col, query, width = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"(({col})::vector({width}) <=> ({query})::vector({width}))"


@compiles(vector_distance, "mssql")
def _distance_mssql(e: vector_distance, c: SQLCompiler, **kw: Any) -> str:
    col, query, _ = (c.process(x, **kw) for x in e.clauses.clauses)
    return f"VECTOR_DISTANCE('cosine', {col}, CAST({query} AS VECTOR({MSSQL_VECTOR_WIDTH})))"


def vector_search_setup(dialect: str) -> list[str]:
    """Statements a transaction runs before a filtered nearest-neighbour search. On PostgreSQL the HNSW index scan goes
    on past its first `ef_search` candidates until the filters (tenant, knowledge base, model) let enough through
    (pgvector 0.8's iterative scan). It can still end short: at pgvector's own limit of rows, or among many equal or
    just deleted vectors, so a search that comes back short asks `vector_index_read`. The search is planned for its
    own question each time: a plan kept for any question reads the question's vector from its text again for every
    row it compares."""
    if dialect == "postgresql":
        return [
            "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true),"
            " set_config('plan_cache_mode', 'force_custom_plan', true)"
        ]
    return []


def _vector_index(table: str, width: int) -> str:
    return f"ix_{table}_hnsw_{int(width)}"


def vector_index_read(dialect: str, table: str, width: int) -> str | None:
    """The query that says whether this transaction has read the table's index of that width, so its nearest rows may
    not be all there are; None where the database has no such index. It says yes when the server keeps no counts, and
    may say yes for the connection's transaction before this one: either costs a read and loses no row."""
    if dialect != "postgresql":
        return None
    return (
        "SELECT NOT current_setting('track_counts')::boolean"
        f" OR coalesce(pg_stat_get_xact_numscans(to_regclass('{_vector_index(table, width)}')), 0) > 0"
    )


def vector_index_ddl(dialect: str, table: str, column: str, width: int) -> str | None:
    """The approximate-nearest-neighbour index for one width (PostgreSQL's HNSW over the cosine distance, on the rows
    of that width); None where the database has none."""
    w = int(width)
    if dialect != "postgresql":
        return None
    return (
        f"CREATE INDEX IF NOT EXISTS {_vector_index(table, w)} ON {table} "
        f"USING hnsw ((({column})::vector({w})) vector_cosine_ops) WHERE width = {w}"
    )


__all__ = [
    "ISOLATION",
    "ISOLATION_STATEMENT",
    "MSSQL_VECTOR_WIDTH",
    "Vector",
    "claim",
    "db_after",
    "db_epoch",
    "db_now",
    "dialect_of",
    "full_text",
    "insert_ignore",
    "lock_key",
    "lock_limit",
    "locked",
    "system_tx",
    "upsert",
    "vector_distance",
    "vector_index_ddl",
    "vector_index_read",
    "vector_search_setup",
    "vector_text",
]
