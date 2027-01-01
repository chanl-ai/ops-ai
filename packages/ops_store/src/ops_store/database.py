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

On SQL Server each connection has a thread of its own, and a wait for a lock has a limit: `_ConnectionThread` and
`_limit_lock_waits` say why.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
import time
import weakref
from collections.abc import Callable
from concurrent.futures import Executor, Future
from contextlib import suppress
from contextvars import ContextVar
from functools import cache, partial
from queue import SimpleQueue
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.engine.interfaces import ExceptionContext, ExecutionContext
from sqlalchemy.exc import DisconnectionError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool, ConnectionPoolEntry, NullPool, PoolProxiedConnection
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


# Set on a pooled connection once it has been used: a connection made for this checkout needs no test.
_CHECKED_IN = "ops_checked_in"
# The start of each statement running on a connection, for the request timing.
_STARTED = "ops_statement_started"
# The request a connection's open transaction belongs to and when it began.
_TX = "ops_transaction"
# When the running checkout began to wait for the pool, so a wait for a new connection counts from there.
_ASKED: ContextVar[float | None] = ContextVar("ops_checkout_asked", default=None)


class _TimedPool(AsyncAdaptedQueuePool):
    """The queue pool, telling the request how long it waited for each connection and how full the pool was."""

    def connect(self) -> PoolProxiedConnection:
        # Around the whole checkout: a slot whose connection was closed is connected again after the pool's own wait.
        asked = _ASKED.set(time.perf_counter())
        try:
            return super().connect()
        finally:
            _ASKED.reset(asked)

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


# A database opens no further connection while as many statements nobody waits for run as its pool may open
# connections: a request waits for one of them to end, and fails as it does on a full pool once it has waited
# OPS_DB__WAIT_S in all, its wait for the pool included.
class _GivenUp:
    """How many of one database's SQL Server connections run a call nobody waits for. Each holds a thread here and a
    session on the server until that call ends, so at `limit` of them no further connection is opened."""

    def __init__(self, limit: int, wait_s: float) -> None:
        self.limit, self.wait_s = limit, wait_s
        self._running, self._lock = 0, threading.Lock()
        # One for each request that waits; they may be on several loops.
        self._waiting: set[asyncio.Future[None]] = set()

    def started(self) -> None:
        with self._lock:
            self._running += 1

    def ended(self) -> None:
        with self._lock:
            self._running -= 1
            waiting, self._waiting = self._waiting, set()
        for end in waiting:
            # A loop that is closed has no request left to wake.
            with suppress(RuntimeError):
                end.get_loop().call_soon_threadsafe(_wake, end)

    def _next_end(self) -> asyncio.Future[None] | None:
        """What a request waits for, or None when a connection may be opened."""
        with self._lock:
            if self._running < self.limit:
                return None
            end = asyncio.get_running_loop().create_future()
            self._waiting.add(end)
            return end

    async def room(self) -> None:
        """Waits until a connection may be opened, and fails as a full pool does once the checkout has waited
        `wait_s` in all."""
        waited_s = time.perf_counter() - (_ASKED.get() or time.perf_counter())
        end = None
        try:
            async with asyncio.timeout(max(0.0, self.wait_s - waited_s)):
                while (end := self._next_end()) is not None:
                    await end
        except TimeoutError as e:
            raise PoolTimeout(
                f"{self.limit} SQL Server statements nobody waits for still run; connection timed out, "
                f"timeout {self.wait_s:.2f}"
            ) from e
        finally:
            if end is not None:
                with self._lock:
                    self._waiting.discard(end)


def _wake(end: asyncio.Future[None]) -> None:
    if not end.done():
        end.set_result(None)


# Per database on SQL Server, its given-up connections. An engine made elsewhere has the default pool
# settings' numbers, whatever its own pool is.
_GIVEN_UP: weakref.WeakKeyDictionary[sa.Dialect, _GivenUp] = weakref.WeakKeyDictionary()


class _Call(Future[Any]):
    """One call of the driver. Cancelling it while it runs cannot stop it, and gives its connection up."""

    def __init__(self, fn: Callable[[], Any], give_up: Callable[[], None]) -> None:
        super().__init__()
        self.fn, self._give_up = fn, give_up

    def cancel(self) -> bool:
        if super().cancel():
            return True
        if self.running():
            self._give_up()
        return False

    def run(self) -> Any:
        try:
            result = self.fn()
        except BaseException as e:
            self.set_exception(e)
            # The error's traceback holds this frame. Without this the two keep each other, and the cursor, alive until
            # the garbage collector frees the cursor on some other thread.
            self = None  # noqa: PLW0642
            return None
        self.set_result(result)
        return result

    def answer_closed(self) -> None:
        """Ends a call on a connection that is closed or given up: there is nothing left to close or roll back."""
        name = getattr(getattr(self.fn, "func", self.fn), "__name__", "")
        if name in ("close", "rollback"):
            self.set_result(None)
        else:
            self.set_exception(RuntimeError(f"{name or 'a call'} on a SQL Server connection that was given up"))


# The threads of given-up connections. The process's end waits for them two seconds at most, so that one about to end
# still closes its connection.
_ENDING: set[threading.Thread] = set()
_EXIT_WAIT_S = 2.0


@atexit.register
def _wait_for_given_up() -> None:
    until = time.monotonic() + _EXIT_WAIT_S
    for thread in tuple(_ENDING):
        thread.join(max(0.0, until - time.monotonic()))


# The SQL Server driver blocks a thread for as long as a statement waits, and must not be called on a connection while
# an earlier call on it still runs. So every connection has one thread of its own, and the save that holds a row
# always has one to go on with while others wait for the row.
#
# A caller that stops waiting for a statement on SQL Server (a time limit, a cancelled task, a stop) goes on at once.
# The statement runs to its end on its thread, which then closes the connection, and its transaction is rolled back,
# unless what ran was the commit.
class _ConnectionThread(Executor):
    """The one thread a SQL Server connection's calls run on, in turn, from its connect to its close, which nothing else
    makes."""

    def __init__(self, given_up: _GivenUp) -> None:
        self._database = given_up
        self._calls: SimpleQueue[_Call | None] = SimpleQueue()
        self._lock = threading.Lock()
        # No call is taken any more.
        self._over = False
        self._given_up = False
        self._thread = threading.Thread(target=self._run, name="sql-server", daemon=True)
        self._thread.start()

    def end(self) -> None:
        """Closes the connection if it is open, for a caller that did not get it or dropped it. Takes no lock: the
        garbage collector calls it, on any thread."""
        self._calls.put(None)

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future[Any]:
        call = _Call(partial(fn, *args, **kwargs) if args or kwargs else fn, self._give_up)
        with self._lock:
            if not self._over:
                self._calls.put(call)
                return call
        call.answer_closed()
        return call

    def _give_up(self) -> None:
        with self._lock:
            if self._over:
                return
            self._over = self._given_up = True
            _ENDING.add(self._thread)
            self._database.started()
        # Wakes the thread if the call ended meanwhile.
        self._calls.put(None)

    def _run(self) -> None:
        opened: Any = None
        while (call := self._calls.get()) is not None:
            if call.set_running_or_notify_cancel():
                made = call.run()
                opened = made if opened is None else opened
                del made
            if self._over or opened is None or opened.closed:
                # The call keeps its cursor until the connection is closed below: the driver frees a cursor on
                # whatever thread drops it.
                break
            # An idle connection keeps neither its last cursor nor the rows it read.
            del call
        with self._lock:
            self._over = True
        while not self._calls.empty():
            late = self._calls.get()
            if late is not None and late.set_running_or_notify_cancel():
                late.answer_closed()
        if opened is not None and not opened.closed:
            with suppress(Exception):
                opened.close()
        if self._given_up:
            self._database.ended()
            _ENDING.discard(self._thread)


@cache
def _closed_by_its_thread(connection: Any) -> Any:
    """aioodbc's connection class, which closes the driver's connection on whatever thread drops it, changed to leave
    that to the connection's own thread."""

    class Connection(connection):
        def __del__(self) -> None:
            self._executor.end()

    return Connection


# A statement waits at most OPS_DB__LOCK_WAIT_S for a lock; then its save is refused and may be tried again
# (`retry.try_again`). An engine made elsewhere (a migration, a script) waits as long as it must.
def _limit_lock_waits(engine: AsyncEngine, lock_wait_s: float) -> None:
    """Each new connection to SQL Server with its lock limit."""

    def limit_waits(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET LOCK_TIMEOUT {round(lock_wait_s * 1000)}")
        cursor.close()

    def keep_connection(context: ExceptionContext) -> None:
        # The driver may report a lock wait that ran out under the state it also gives a lost connection (HYT00),
        # which would close every connection of the pool. This one is fine: only its statement was refused.
        if try_again(context.sqlalchemy_exception):
            context.is_disconnect = False

    event.listen(engine.sync_engine, "connect", limit_waits)
    event.listen(engine.sync_engine, "handle_error", keep_connection)


def open_database(url: str, *, pool: PoolSettings | None = None, **options: Any) -> Database:
    """The service's database handle: every checkout of a pooled connection tests it first, and
    connects through the policy below. `pool` is the process's `Settings.db` unless one is passed; an engine option
    given by name (the checkpointer's own pool size) wins over it."""
    backend = make_url(url).get_backend_name()
    if backend != "sqlite":
        pool = pool or Settings().db
        options.setdefault("poolclass", _TimedPool)
        options.setdefault("pool_size", pool.size)
        options.setdefault("max_overflow", pool.overflow)
        options.setdefault("pool_timeout", pool.wait_s)
    if backend == "mssql" and (options["pool_size"] < 1 or options["max_overflow"] < 0):
        raise ValueError("a pool on SQL Server needs a limit: its driver takes a thread per connection")
    engine = create_async_engine(url, **options)
    dialect = engine.dialect
    if backend == "mssql" and pool is not None:
        _GIVEN_UP[dialect] = _GivenUp(options["pool_size"] + options["max_overflow"], options["pool_timeout"])
        _limit_lock_waits(engine, pool.lock_wait_s)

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
    elif dialect.name == "mssql":
        import pyodbc  # noqa: PLC0415 - loads the system's ODBC library, which only SQL Server needs

        # A connection starts with fresh session settings. pyodbc reads this once, at the process's first connect.
        pyodbc.pooling = False
    opens = dialect.connect
    if dialect.driver == "aioodbc":
        given_up = _GIVEN_UP.get(dialect)
        if given_up is None:
            usual = PoolSettings()
            given_up = _GIVEN_UP[dialect] = _GivenUp(usual.size + usual.overflow, usual.wait_s)
        await_(given_up.room())
        opens = partial(_connect_on_its_thread, dialect, given_up)
    for attempt in range(1, attempts + 1):
        try:
            return opens(*cargs, **cparams)
        except RETRIED as e:
            if attempt == attempts:
                raise
            log.warning("database connect retried", attempt=attempt, attempts=attempts, error=type(e).__name__)
    raise AssertionError("unreachable")


def _connect_on_its_thread(dialect: sa.Dialect, given_up: _GivenUp, *cargs: Any, **cparams: Any) -> Any:
    thread = _ConnectionThread(given_up)

    async def opens(**params: Any) -> Any:
        # `ansi` as aioodbc.connect passes it.
        made = _closed_by_its_thread(dialect.loaded_dbapi.aioodbc.Connection)
        connection = made(**{"ansi": False, **params}, executor=thread)
        await connection._connect()
        return connection

    try:
        return dialect.connect(*cargs, **cparams, async_creator_fn=opens)
    except BaseException:
        thread.end()
        raise


@event.listens_for(sa.Engine, "do_connect")
def _do_connect(dialect: sa.Dialect, _record: Any, cargs: Any, cparams: dict[str, Any]) -> Any:
    timeout_s, attempts = connect_policy()
    return connect(dialect, cargs, cparams, timeout_s=timeout_s, attempts=attempts)
