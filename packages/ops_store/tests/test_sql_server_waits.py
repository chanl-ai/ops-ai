"""How a database on SQL Server waits, by failure mode, on a stand-in for its driver, so no server is needed: the
holder of a row finds no thread while others wait, a pool sized by name or by settings gets too few, a connection
opened later has no lock limit, threads outlive their database or go with another one's, a wait that ran out empties
the pool or reads as a fault, and a save sent again is kept twice. A statement whose caller stopped waiting has its
connection used while it still runs, holds the caller, a job or the process's end until it is done, or leaves
connections open without end. One more: a connection starts with fresh session settings. test_waiting_threads.py
runs on SQL Server itself."""

from __future__ import annotations

import asyncio
import gc
import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_service_kit.http import install_error_handlers
from ops_store import background
from ops_store.database import open_database
from ops_store.dialect import lock_key
from ops_store.job_runner import JobRunner
from ops_store.jobs import Job, Jobs
from ops_store.retry import KEY_LOCK_REFUSED

URL = "mssql+aioodbc://sa:pw@nowhere/ops?driver=ODBC+Driver+18+for+SQL+Server"
SAVE, READ = sa.text("UPDATE saves SET n = n + 1"), sa.text("SELECT n FROM saves")
# Runs until the server is told to let it end.
SLOW = sa.text("SELECT n FROM saves ORDER BY n")
LIMIT_S = 0.3
# What a wait without a limit ends after here, so a red test ends by itself.
GIVES_UP_S = 3
# The states the driver may report a lock wait under: the second is also what it gives a lost connection.
STATES = ("42000", "HYT00")


class Server:
    """One row, held by the connection that wrote it until its transaction ends, as the driver's calls see it: each
    call blocks its thread. `busy` counts the threads inside one."""

    def __init__(self) -> None:
        self.row, self.kept, self.state = threading.Lock(), 0, STATES[0]
        self.opened: list[Connection] = []
        # The driver's pooling setting, at each connect.
        self.pooled: list[bool] = []
        self.waiting = 0
        # The number the next statement on the row fails with, whatever holds it.
        self.fails: int | None = None
        self.said = "No"
        self.let_end = threading.Event()
        # Every call that began on a connection while another still ran on it, or off the thread it was opened on.
        self.overlaps: list[str] = []
        # The call, by name, that runs until the server is told to let it end.
        self.held = ""
        # While clear, a connection's thread ends the call it runs and begins no other.
        self.next_call = threading.Event()
        self.next_call.set()

    def error(self, number: int) -> Exception:
        said = f"[{self.state}] [Microsoft][ODBC Driver][SQL Server]{self.said}. ({number}) (SQLExecDirectW)"
        return sys.modules["pyodbc"].ProgrammingError(self.state, said)


class Connection:
    def __init__(self, server: Server) -> None:
        self.server, self.limit_s, self.holds, self.wrote = server, -1.0, False, 0
        self._closed, self.autocommit = False, False
        self.inside: list[str] = []
        self.thread = threading.current_thread()
        server.opened.append(self)

    @contextmanager
    def call(self, name: str) -> Generator[None]:
        if self.inside:
            self.server.overlaps.append(f"{name} during {self.inside}")
        if threading.current_thread() is not self.thread:
            self.server.overlaps.append(f"{name} on {threading.current_thread().name}")
        self.inside.append(name)
        try:
            if name == self.server.held:
                self.server.let_end.wait(GIVES_UP_S)
            yield
        finally:
            self.inside.remove(name)

    def cursor(self) -> Cursor:
        with self.call("cursor"):
            return Cursor(self)

    def _end(self, *, keep: bool) -> None:
        self.server.kept += self.wrote if keep else 0
        self.wrote = 0
        if self.holds:
            self.holds = False
            self.server.row.release()

    def commit(self) -> None:
        with self.call("commit"):
            self._end(keep=True)

    def rollback(self) -> None:
        with self.call("rollback"):
            self._end(keep=False)

    def close(self) -> None:
        with self.call("close"):
            self._end(keep=False)
            self._closed = True

    def add_output_converter(self, *_: Any) -> None: ...

    @property
    def closed(self) -> bool:
        self.server.next_call.wait(GIVES_UP_S)
        return self._closed


class Cursor:
    rowcount, arraysize, messages = 1, 1, ()
    description = (("n", str, None, 10, 10, 0, True),)

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def execute(self, sql: str, *_: Any) -> Cursor:
        with self.connection.call("execute"):
            return self._execute(sql)

    def _execute(self, sql: str) -> Cursor:
        c, server = self.connection, self.connection.server
        if sql.startswith("SET LOCK_TIMEOUT"):
            c.limit_s = int(sql.rsplit(maxsplit=1)[-1]) / 1000
        elif sql == str(SLOW):
            server.let_end.wait(GIVES_UP_S)
        elif sql == str(SAVE) or "sp_getapplock" in sql:
            key = "sp_getapplock" in sql
            # A statement that fails comes after a write of the same transaction, which must go with it.
            if server.fails is not None and (c.holds or key):
                number, server.fails = server.fails, None
                raise server.error(number)
            follows = not key or ("@wait int = @@LOCK_TIMEOUT" in sql and "@LockTimeout = @wait" in sql)
            if not c.holds:
                server.waiting += 1
                c.holds = server.row.acquire(timeout=c.limit_s if follows else GIVES_UP_S)
                server.waiting -= 1
                if not c.holds:
                    raise server.error(int(sql.split("(-1, -3) THROW ")[1].split(",", maxsplit=1)[0]) if key else 1222)
            c.wrote += not key
        return self

    def fetchone(self) -> tuple[str]:
        return ("16.0.1000",)

    def fetchall(self) -> list[tuple[str]]:
        return [self.fetchone()]

    def nextset(self) -> bool:
        return False

    def setinputsizes(self, *_: Any) -> None: ...

    def close(self) -> None:
        with self.connection.call("cursor close"):
            pass


def stand_in() -> tuple[Server, ModuleType]:
    """A stand-in for pyodbc, which needs a driver this may not have, and the server it reaches."""
    found, fake = Server(), ModuleType("pyodbc")
    names = "Warning InterfaceError DataError DatabaseError OperationalError IntegrityError ProgrammingError"
    error = type("Error", (Exception,), {})
    kinds = {n: type(n, (error,), {}) for n in [*names.split(), "InternalError", "NotSupportedError"]}
    types = "SQL_DRIVER_NAME NUMBER STRING DATETIME BINARY Binary BinaryNull SQL_VARCHAR SQL_WVARCHAR SQL_DECIMAL"
    fake.__dict__.update(
        kinds | dict.fromkeys(types.split(), str), Error=error, paramstyle="qmark", version="5.2.0", dataSources=dict
    )

    def connect(*_: Any, **__: Any) -> Connection:
        found.pooled.append(fake.__dict__["pooling"])
        return Connection(found)

    fake.__dict__.update(Cursor=Cursor, Connection=Connection, connect=connect, pooling=True)
    return found, fake


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    """The real aioodbc on the stand-in."""
    found, fake = stand_in()
    for name in [m for m in sys.modules if m == "aioodbc" or m.startswith("aioodbc.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "pyodbc", fake)
    yield found
    for name in [m for m in sys.modules if m == "aioodbc" or m.startswith("aioodbc.")]:
        del sys.modules[name]


def _threads() -> int:
    return sum(t.name.startswith("sql-server") for t in threading.enumerate())


async def _until(ready: Callable[[], bool], short: Callable[[], str]) -> None:
    for _ in range(500):
        if ready():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(short())


async def _save(db: AsyncEngine) -> None:
    async with db.begin() as c:
        await c.execute(SAVE)


@pytest.mark.parametrize("named", [True, False], ids=["sized_by_name", "sized_by_the_settings"])
async def test_the_holder_finishes_while_every_other_connection_waits(
    server: Server, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    # More than the event loop's own threads, which would let a smaller pool pass whatever it runs on.
    size, overflow = 36, 4
    if named:
        db = open_database(URL, pool_size=size, max_overflow=overflow)
    else:
        monkeypatch.setenv("OPS_DB__SIZE", str(size))
        monkeypatch.setenv("OPS_DB__OVERFLOW", str(overflow))
        db = open_database(URL)
    async with db.begin() as holder:
        await holder.execute(SAVE)
        others = [asyncio.create_task(_save(db)) for _ in range(size + overflow - 1)]
        await _until(lambda: server.waiting == len(others), lambda: f"only {server.waiting} waiters have a thread")
        async with asyncio.timeout(2):
            await holder.execute(READ)
    await asyncio.gather(*others)
    assert server.kept == size + overflow
    # Every connection, those opened under load included, waits the ten seconds of the setting and no longer.
    assert {c.limit_s for c in server.opened} == {10.0}
    await db.dispose()
    # A migration opens its own engine and waits for as long as a table is in use.
    upgrade = create_async_engine(URL)
    async with upgrade.connect():
        assert server.opened[-1].limit_s < 0, "a migration has no limit"
    await upgrade.dispose()


@pytest.mark.parametrize("opens", [open_database, create_async_engine], ids=["the_store", "a_migration"])
async def test_a_connection_starts_with_fresh_session_settings(
    server: Server, opens: Callable[[str], AsyncEngine]
) -> None:
    db = opens(URL)
    async with db.connect():
        pass
    await db.dispose()
    assert server.pooled == [False], "the driver opens each connection itself"


async def test_a_database_closes_its_own_threads_and_no_other_s(server: Server) -> None:
    await _until(lambda: _threads() == 0, lambda: f"{_threads()} threads left of the test before")
    one, two = open_database(URL), open_database(URL)
    await _save(one)
    alone = _threads()
    await _save(two)
    # Each database may have made more than one thread by now, so they are counted together.
    others = _threads() - alone
    assert alone > 0 and others > 0
    await one.dispose()
    await _until(lambda: _threads() == others, lambda: f"{_threads()} threads left of {others}")
    await _save(two)
    # A database used again after it was closed works again.
    await _save(one)
    await one.dispose()
    await two.dispose()
    await _until(lambda: _threads() == 0, lambda: f"{_threads()} threads left of 0")
    assert server.kept == 4 and all(c.closed for c in server.opened)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("number", [1222, 1205, KEY_LOCK_REFUSED])
async def test_a_save_that_waited_too_long_is_answered_try_again_and_kept_once_when_sent_again(
    server: Server, monkeypatch: pytest.MonkeyPatch, number: int, state: str
) -> None:
    monkeypatch.setenv("OPS_DB__LOCK_WAIT_S", str(LIMIT_S))
    server.state = state
    db = open_database(URL)
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/saves")
    async def save() -> dict[str, bool]:  # pyright: ignore[reportUnusedFunction]
        async with db.begin() as c:
            if number == KEY_LOCK_REFUSED:
                await lock_key(c, "one")
            await c.execute(SAVE)
            await c.execute(SAVE)
        return {"saved": True}

    await _save(db)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        async with db.begin() as holder:
            await holder.execute(SAVE)
            async with asyncio.timeout(GIVES_UP_S - 1):
                waited = await client.post("/saves")
        server.fails = number
        refused = await client.post("/saves")
        kept = server.kept
        opened = len(server.opened)
        again = await client.post("/saves")
        # A fault of ours that only names such a number stays one.
        server.fails, server.said = 2627, f"the key ({number}) is taken"
        assert (await client.post("/saves")).json()["error"]["code"] == "internal"
    for r in (waited, refused):
        error = r.json()["error"]
        assert (r.status_code, error["code"], error["retryable"]) == (503, "unavailable", True), r.text
    assert (again.status_code, kept, server.kept) == (200, 2, 4), "only the save that was sent again is kept"
    assert len(server.opened) == opened == 2, "a refused wait keeps its connection"
    await db.dispose()


async def _give_up(db: AsyncEngine, *statements: sa.TextClause) -> None:
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(LIMIT_S), db.begin() as c:
            for statement in statements:
                await c.execute(statement)


@pytest.mark.parametrize("opens", [open_database, create_async_engine], ids=["the_store", "a_migration"])
async def test_a_statement_given_up_ends_its_caller_on_time_and_keeps_its_connection_until_it_is_done(
    server: Server, opens: Callable[[str], AsyncEngine]
) -> None:
    db = opens(URL)
    began = time.monotonic()
    await _give_up(db, SAVE, SLOW)
    assert time.monotonic() - began < GIVES_UP_S / 2, "the time limit ends on time"
    async with db.connect() as c:
        await c.execute(READ)
    given_up, other = server.opened
    assert (given_up.closed, server.overlaps) == (False, []), "nothing is called while the statement runs"
    server.let_end.set()
    await _until(lambda: given_up.closed, lambda: "the connection given up was never closed")
    await _save(db)
    await db.dispose()
    await _until(lambda: _threads() == 0, lambda: f"{_threads()} threads left")
    assert (server.kept, server.overlaps, other.closed) == (1, [], True), "only the later save is kept"


async def test_a_connection_that_opened_as_its_caller_stopped_is_closed(server: Server) -> None:
    db = open_database(URL)
    save = asyncio.create_task(_save(db))
    await asyncio.sleep(0)
    # The connect ends on its thread while the event loop, held here, has not been told.
    time.sleep(0.1)  # noqa: ASYNC251
    save.cancel()
    with pytest.raises(asyncio.CancelledError):
        await save
    assert len(server.opened) == 1
    await _until(lambda: server.opened[0].closed, lambda: "nobody closed the connection")
    await _until(lambda: _threads() == 0, lambda: f"{_threads()} threads left")
    await db.dispose()


async def test_a_connection_whose_close_was_stopped_too_is_closed_by_its_own_thread(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    # The pool logs the close that was stopped, and pytest would keep the connection with the log's traceback.
    caplog.set_level(logging.CRITICAL + 1, "ops_store.database")
    db = open_database(URL)
    await _save(db)
    server.next_call.clear()
    save = asyncio.create_task(_save(db))
    # Each stop takes back a call the thread has not begun, the close of the connection last.
    while not save.done():
        await asyncio.sleep(0.05)
        save.cancel()
    with pytest.raises(asyncio.CancelledError):
        await save
    del save
    server.next_call.set()
    # The thread passes over the calls taken back, which hold the connection until then.
    await asyncio.sleep(0.05)
    gc.collect()
    await _until(lambda: _threads() == 0, lambda: f"{_threads()} threads left")
    await db.dispose()
    assert (server.kept, server.opened[0].closed, server.overlaps) == (1, True, [])


async def test_a_commit_given_up_while_it_runs_is_kept(server: Server) -> None:
    db = open_database(URL)
    server.held = "commit"
    await _give_up(db, SAVE)
    assert (server.opened[0].inside, server.overlaps) == (["commit"], [])
    server.let_end.set()
    await _until(lambda: server.opened[0].closed, lambda: "the connection given up was never closed")
    await db.dispose()
    assert (server.kept, server.overlaps) == (1, [])


async def test_at_the_most_given_up_statements_a_request_waits_as_for_a_full_pool(server: Server) -> None:
    wait_s = LIMIT_S * 2
    db = open_database(URL, pool_size=1, max_overflow=1, pool_timeout=wait_s)
    for _ in range(2):
        await _give_up(db, SLOW)
    first = [asyncio.create_task(_save(db)) for _ in range(2)]
    await asyncio.sleep(0.05)
    began = time.monotonic()
    # This one waits for a place in the pool, and the two before it leave theirs when their own wait runs out.
    with pytest.raises(PoolTimeout):
        await _save(db)
    assert time.monotonic() - began < wait_s * 1.5, "one wait for both, not one after the other"
    assert [type(e) for e in await asyncio.gather(*first, return_exceptions=True)] == [PoolTimeout] * 2
    assert len(server.opened) == 2, "no further connection is opened"
    server.let_end.set()
    await _save(db)
    await db.dispose()
    assert server.kept == 1


async def test_a_job_ends_while_the_renewal_of_its_lease_is_still_running(server: Server) -> None:
    db, renewing = open_database(URL), asyncio.Event()
    jobs = [Job(id=1, team="t", key="k", attempts=1, lapses=0, generation=1, kind="read")]

    class Table:
        async def claim(self, _kinds: tuple[str, ...]) -> Job | None:
            return jobs.pop() if jobs else None

        async def renew(self, _job: Job) -> bool:
            async with db.begin() as c:
                renewing.set()
                await c.execute(SLOW)
            return True

    async def read(_job: Job) -> None:
        await renewing.wait()
        await _until(lambda: "execute" in server.opened[0].inside, lambda: "the renewal never ran")
        await _save(db)

    runner = JobRunner(cast(Jobs, Table()), renew_s=0, process="sweeper")
    runner.register("read", read)
    async with background.supervisor():
        async with asyncio.timeout(GIVES_UP_S / 2):
            await runner.pump()
            await runner.drain()
    assert (server.kept, server.opened[0].closed, server.overlaps) == (1, False, [])
    server.let_end.set()
    await _until(lambda: server.opened[0].closed, lambda: "the renewal's connection was never closed")
    await db.dispose()
    assert server.overlaps == []


_ENDS = """
import atexit, asyncio, sys
atexit.register(lambda: print([c.closed for c in server.opened]))
import test_sql_server_waits as t
server, sys.modules["pyodbc"] = t.stand_in()
async def main():
    db = t.open_database(t.URL)
    for t.GIVES_UP_S in (1.2, 60):
        await t._give_up(db, t.SLOW)
    await db.dispose()
asyncio.run(main())
"""


def test_a_process_ends_soon_and_waits_for_a_given_up_statement_that_ends_shortly() -> None:
    ended = subprocess.run(
        [sys.executable, "-c", _ENDS],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert (ended.returncode, ended.stdout) == (0, "[True, False]\n"), ended.stderr
