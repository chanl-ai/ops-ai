"""Opening a service's database, and how every engine in a process that imports ops_store opens a connection.

  db = open_database(settings.database_url)   # the handle code outside a store holds; never AsyncEngine itself
  await reachable(db)                         # /health's probe: True, or False within database_health_timeout_s

The pool is a setting, not the library's default: OPS_DB__SIZE connections kept, OPS_DB__OVERFLOW more under load,
and OPS_DB__WAIT_S for a request to wait for one (`Settings.db`).

A pooled connection is tested before it is handed out, and replaced when the database or a proxy closed it while it
sat in the pool. On asyncpg the test is one round trip; SQLAlchemy's pool_pre_ping wraps it in BEGIN and ROLLBACK (for
pgbouncer's transaction mode, which no install uses), three round trips on every transaction. Each connect
attempt is bounded by `database_connect_timeout_s`, and a stalled or reset attempt is made again, up to
`database_connect_attempts`.

On a host running several builders' suites and Docker, an asyncpg connect has waited a full minute for the server's
reply to its first message and failed a test that had nothing to do with the database (three QA reds on 2026-10-19).
A second attempt connects at once, so a bounded retry turns the stall into a short delay. The hook is installed on the
Engine class, so engines made anywhere (services, tests, scripts) get it without passing anything.

The SQL Server driver blocks a thread for as long as a statement waits. A database opened here has threads of its own
for it, one for each connection its pool may open and one more, so the save that holds a row always has one to go on
with while others wait for the row. A statement waits at most OPS_DB__LOCK_WAIT_S for a lock; then its save is refused
and may be tried again (`retry.try_again`). An engine made elsewhere (a migration, a script) waits as long as it must.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.engine.interfaces import ExceptionContext, ExecutionContext
from sqlalchemy.exc import DBAPIError, DisconnectionError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool, ConnectionPoolEntry, NullPool
from sqlalchemy.util import await_

from ops_service_kit import http
from ops_service_kit.logging import get_logger
from ops_service_kit.request_timing import RequestTiming
from ops_service_kit.request_timing import current as current_request
from ops_service_kit.settings import PoolSettings, Settings, per_scope

from .dialect import ISOLATION_STATEMENT
from .retry import refusal, try_again

log = get_logger(__name__)
# A request that ends in a database error that passes by itself is answered so, in every service that opens one.
http.REFUSALS.add(refusal)
# The handle routes, workers and entry points hold. It is the engine today; code outside a store only passes it to a
# store, so a pool or driver change stays inside ops_store and the stores.
Database = AsyncEngine


# What PostgreSQL answers when it ends a session or takes none yet: shut down by an administrator, crashed, starting up.
_SESSION_ENDED = frozenset({"57P01", "57P02", "57P03"})
_CONNECTION_CLASS = "08"  # SQLSTATE class 08, connection exception


def connection_lost(e: BaseException) -> bool:
    """Whether `e` says the connection to the database dropped or could not be made: an outage a later try rides out.
    False for a statement the database refused and for a pool with no free connection. SQLAlchemy marks the drop on both
    databases (`connection_invalidated`); asyncpg's own errors while connecting carry only their SQLSTATE."""
    if isinstance(e, DBAPIError) and e.connection_invalidated:
        return True
    state = getattr(e.orig if isinstance(e, DBAPIError) else e, "sqlstate", None)
    return isinstance(state, str) and (state in _SESSION_ENDED or state.startswith(_CONNECTION_CLASS))


# Set on a pooled connection once it has been used: a connection made for this checkout needs no test.
_CHECKED_IN = "ops_checked_in"
# The start of each statement running on a connection, for the request timing.
_STARTED = "ops_statement_started"
# The request a connection's open transaction belongs to and when it began.
_TX = "ops_transaction"


class _TimedPool(AsyncAdaptedQueuePool):
    """The queue pool, telling the request how long it waited for each connection and how full the pool was."""

    def _do_get(self) -> ConnectionPoolEntry:
        begun = time.perf_counter()
        try:
            return super()._do_get()
        finally:
            request = current_request()
            if request is not None:
                over = self._max_overflow  # pyright: ignore[reportPrivateUsage]
                request.add_checkout(
                    (time.perf_counter() - begun) * 1000,
                    in_use=self.checkedout(),
                    limit=None if over < 0 else self.size() + over,
                )


class _DriverThreads(Executor):
    """The threads one database's SQL Server driver runs on. A database may be used again after it was closed, and a
    connection still out when it closed is closed later, so threads come back when work does."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._running: ThreadPoolExecutor | None = None

    def submit[**P, T](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        if self._running is None:
            self._running = ThreadPoolExecutor(self.limit, thread_name_prefix="sql-server")
        return self._running.submit(fn, *args, **kwargs)

    def shutdown(self, wait: bool = False, *, cancel_futures: bool = False) -> None:
        running, self._running = self._running, None
        if running is not None:
            running.shutdown(wait, cancel_futures=cancel_futures)


def _own_threads(engine: AsyncEngine, threads: _DriverThreads, lock_wait_s: float) -> None:
    """SQL Server's driver on `threads` until the database closes, each new connection with its lock limit."""

    def limit_waits(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET LOCK_TIMEOUT {round(lock_wait_s * 1000)}")
        cursor.close()

    def keep_connection(context: ExceptionContext) -> None:
        # The driver may report a lock wait that ran out under the state it also gives a lost connection (HYT00),
        # which would close every connection of the pool. This one is fine: only its statement was refused.
        if try_again(context.sqlalchemy_exception):
            context.is_disconnect = False

    def closed(_engine: sa.Engine) -> None:
        threads.shutdown()

    event.listen(engine.sync_engine, "connect", limit_waits)
    event.listen(engine.sync_engine, "handle_error", keep_connection)
    event.listen(engine.sync_engine, "engine_disposed", closed)


def open_database(url: str, *, pool: PoolSettings | None = None, **options: Any) -> Database:
    """The service's database handle: every checkout of a pooled connection tests it first, and
    connects through the policy below. `pool` is the process's `Settings.db` unless one is passed; an engine option
    given by name (the checkpointer's own pool size) wins over it."""
    backend, threads = make_url(url).get_backend_name(), None
    if backend != "sqlite":
        pool = pool or Settings().db
        options.setdefault("poolclass", _TimedPool)
        options.setdefault("pool_size", pool.size)
        options.setdefault("max_overflow", pool.overflow)
        options.setdefault("pool_timeout", pool.wait_s)
    if backend == "mssql":
        size, overflow = options["pool_size"], options["max_overflow"]
        if size < 1 or overflow < 0:
            raise ValueError("a pool on SQL Server needs a limit: its driver takes a thread per connection")
        threads = _DriverThreads(size + overflow + 1)
        options["connect_args"] = {"executor": threads, **options.get("connect_args", {})}
    engine = create_async_engine(url, **options)
    dialect = engine.dialect
    if threads is not None and pool is not None:
        _own_threads(engine, threads, pool.lock_wait_s)

    def checked_in(_dbapi_connection: Any, record: Any) -> None:
        record.info[_CHECKED_IN] = True

    def test_before_use(dbapi_connection: Any, record: Any, _proxy: Any) -> None:
        if not record.info.get(_CHECKED_IN):
            return  # connected just now
        driver = getattr(dbapi_connection, "driver_connection", None)
        try:
            if dialect.driver == "asyncpg" and driver is not None:
                await_(driver.fetchrow(";"))
            else:
                dialect.do_ping(dbapi_connection)
        except Exception as e:
            # The pool discards this connection and checks out another (SQLAlchemy's pessimistic disconnect handling).
            raise DisconnectionError(str(e)) from e

    event.listen(engine.sync_engine, "checkin", checked_in)
    event.listen(engine.sync_engine, "checkout", test_before_use)
    event.listen(engine.sync_engine, "before_cursor_execute", _statement_started)
    event.listen(engine.sync_engine, "after_cursor_execute", _statement_finished)
    event.listen(engine.sync_engine, "begin", _transaction_began)
    event.listen(engine.sync_engine, "commit", _transaction_ended)
    event.listen(engine.sync_engine, "rollback", _transaction_ended)
    return engine


def _statement_started(conn: sa.Connection, *_: Any) -> None:
    conn.info.setdefault(_STARTED, []).append(time.perf_counter())


def _statement_finished(
    conn: sa.Connection, _cursor: Any, _sql: str, _params: Any, context: ExecutionContext | None, *_: Any
) -> None:
    started = conn.info.get(_STARTED)
    if not started:
        return
    begun = started.pop()
    # Counted to the request whose task ran the statement; a worker or poller statement has no request.
    request = current_request()
    if request is not None:
        isolating = context is not None and bool(context.execution_options.get(ISOLATION_STATEMENT))
        request.add_query((time.perf_counter() - begun) * 1000, isolation=isolating)


def _transaction_began(conn: sa.Connection) -> None:
    # Counted to the request whose task began it, so a transaction a stream's generator opens later still counts.
    request = current_request()
    if request is not None:
        request.begin_transaction()
        conn.info[_TX] = (request, time.perf_counter())


def _transaction_ended(conn: sa.Connection) -> None:
    if conn.invalidated:
        # A statement cancelled mid-flight invalidates the connection, and reading its info then raises
        # PendingRollbackError in place of the cancellation; the transaction goes uncounted.
        return
    found: tuple[RequestTiming, float] | None = conn.info.pop(_TX, None)
    if found is not None:
        request, begun = found
        request.add_transaction((time.perf_counter() - begun) * 1000)


# The engines whose last probe failed, so an outage is logged when it starts and not on every poll.
_DOWN: weakref.WeakSet[sa.Engine] = weakref.WeakSet()


# Per database, an engine with no pool for /health's probe: a pool every request holds would make a busy service
# answer degraded while its database is healthy.
_PROBES: weakref.WeakKeyDictionary[sa.Engine, AsyncEngine] = weakref.WeakKeyDictionary()


def _probe_engine(db: Database) -> AsyncEngine:
    found = _PROBES.get(db.sync_engine)
    if found is None:
        found = _PROBES[db.sync_engine] = create_async_engine(db.url, poolclass=NullPool)
    return found


async def reachable(db: Database, *, timeout_s: float | None = None) -> bool:
    """Whether the database answers one statement that names no table, within `timeout_s` (the setting
    `database_health_timeout_s` by default) from the connect to the reply: what a service's /health asks. Needs no
    caller, so it is a connection of its own, opened outside the pool and closed after; this package's one probe
    (tests/test_isolation_sites.py, OWNED)."""
    limit = timeout_s if timeout_s is not None else Settings().database_health_timeout_s
    try:
        async with asyncio.timeout(limit):
            async with _probe_engine(db).connect() as c:
                await c.execute(sa.select(1))
    except Exception as e:
        if db.sync_engine not in _DOWN:
            _DOWN.add(db.sync_engine)
            log.warning("database_unreachable", error=f"{type(e).__name__}: {e}"[:500], timeout_s=limit)
        return False
    _DOWN.discard(db.sync_engine)
    return True


# An attempt that stalled or was cut off; refused credentials or a missing database fail at once, every time.
RETRIED = (TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


@per_scope
def connect_policy() -> tuple[float, int]:
    """How long one connect attempt may take and how many are made: the settings of the service that connects."""
    s = Settings()
    return s.database_connect_timeout_s, max(1, s.database_connect_attempts)


def connect(dialect: sa.Dialect, cargs: Any, cparams: dict[str, Any], *, timeout_s: float, attempts: int) -> Any:
    """Opens one DBAPI connection, retrying an attempt that stalled or was cut off."""
    if dialect.driver == "asyncpg":
        cparams.setdefault("timeout", timeout_s)
    for attempt in range(1, attempts + 1):
        try:
            return dialect.connect(*cargs, **cparams)
        except RETRIED as e:
            if attempt == attempts:
                raise
            log.warning("database connect retried", attempt=attempt, attempts=attempts, error=type(e).__name__)
    raise AssertionError("unreachable")


@event.listens_for(sa.Engine, "do_connect")
def _do_connect(dialect: sa.Dialect, _record: Any, cargs: Any, cparams: dict[str, Any]) -> Any:
    timeout_s, attempts = connect_policy()
    return connect(dialect, cargs, cparams, timeout_s=timeout_s, attempts=attempts)
