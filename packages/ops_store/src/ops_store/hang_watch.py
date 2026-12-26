"""Ends a test run that hangs, and says what it was waiting for.

A conftest calls `register(config)` in its `pytest_configure`. A test still running after OPS_TEST_HANG_SECONDS
(set-up and teardown included) ends its pytest process with a non-zero code, after:

- printing every thread's stack and, for each worker of the run, `hang: <worker> was in <test> for <n> s` to the run's
  own stderr, which no capture and no quiet flag hides (`main` is a run without pytest-xdist);
- writing one file for the run, `hang.txt`, and printing its lines: those lines, each connection to the test
  databases (state, wait event, seconds in it, the pids that block it, the lock it waits for and its table; never a
  statement's text), and the machine's free memory and load. A hang with no lock wait in it is the disk or the
  machine, and the report shows which. SQL Server is not read.

The first hang of a run writes the report and no later one replaces it. The last line of the run's output is the
file's path, also when pytest-xdist ends on a crashed worker: the worker ends itself, and the process that started it
prints the path when it closes. The limit is counted on a clock no test can move (`monotonic`, taken by name), 0 turns
the watch off, and a test that stopped at a debugger prompt is not watched any more. The watch's own files failing
never fails a test.
"""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import os
import re
import runpy
import shutil
import sys
import threading
from pathlib import Path
from time import monotonic, sleep
from typing import Any, TextIO

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from ops_service_kit.settings import hang_watch_env

REPORT = "hang.txt"
PLUGIN = "ops-hang-watch"
# The longest the report waits for the database's answer: a database that cannot answer is itself the finding.
DATABASE_ANSWER_S = 15.0
# Past the limit by this much, the interpreter's own timer ends a process whose threads cannot run.
LAST_RESORT_S = 60.0
# How long a worker waits, past the database's answer, for another worker's report to be on disk.
REPORT_WRITE_S = 5.0
STACK_GUARD = Path(__file__).resolve().parents[4] / "scripts" / "stack_guard.py"
EXIT_CODE = 1

# A table's name is looked up in this database for the rows of its copies too: they keep the numbers of the template
# they were made from, and a number only one of them has prints as the number.
_CONNECTIONS = sa.text(
    "SELECT a.pid, a.datname, a.backend_type, coalesce(a.state, '') AS state,"
    " coalesce(a.wait_event_type || ':' || a.wait_event, '') AS wait,"
    " extract(epoch FROM now() - coalesce(a.state_change, a.backend_start))::int AS seconds,"
    " array_to_string(pg_blocking_pids(a.pid), ' ') AS blocked_by,"
    " coalesce((SELECT l.locktype || ' ' || l.mode || coalesce(' on ' || l.relation::regclass::text, '')"
    " FROM pg_locks l WHERE l.pid = a.pid AND NOT l.granted LIMIT 1), '') AS lock"
    " FROM pg_stat_activity a"
    " WHERE a.pid <> pg_backend_pid() AND left(a.datname, length(:base)) = :base ORDER BY a.datname, a.pid"
)


async def _connections(url: str) -> list[str]:
    base = re.sub(r"_gw\d+$", "", url.rsplit("/", 1)[-1].split("?", 1)[0])
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(_CONNECTIONS, {"base": base})).mappings().all()
    finally:
        await engine.dispose()
    lines = [f"database: {len(rows)} connection(s) to {base} and its copies"]
    for r in rows:
        lines.append(
            f"pid {r['pid']} | {r['datname']} | {r['backend_type']} | {r['state'] or 'no state'} | "
            f"waits on {r['wait'] or 'nothing'} | for {r['seconds']} s | blocked by {r['blocked_by'] or 'nobody'} | "
            f"lock {r['lock'] or 'none'}"
        )
    return lines


def database_lines(url: str | None, within_s: float) -> list[str]:
    """What each connection to the test databases waits for, or one line saying why that could not be read within
    `within_s`."""
    lines = ["database: SQL Server is not read"]
    if not url or not url.startswith("postgresql"):
        return [*lines, "database: not read (the test database is not PostgreSQL)"]
    try:
        return [*lines, *asyncio.run(asyncio.wait_for(_connections(url), within_s))]
    except Exception as e:  # the report goes on without the database: its silence is part of the finding
        return [*lines, f"database: not read: {type(e).__name__}"]


def machine_lines() -> list[str]:
    """Free memory, by the reader in scripts/stack_guard.py (Linux and macOS), and load."""
    free = None
    with contextlib.suppress(Exception):  # the report goes on without it
        free = runpy.run_path(str(STACK_GUARD))["free_mb"]()
    load = "unknown"
    with contextlib.suppress(OSError):
        load = " ".join(f"{n:.2f}" for n in os.getloadavg())
    return [f"machine: memory free {'unknown' if free is None else f'{free} MB'}", f"machine: load {load}"]


class HangWatch:
    """The watch of one pytest process. A process that only hands tests to workers (`runs_tests` false) watches
    nothing and prints the report's path when it closes."""

    def __init__(self, seconds: float, run: Path, url: str | None, worker: str, err: TextIO, *, runs_tests: bool):
        self.seconds, self.run, self.url, self.worker, self.err = seconds, run, url, worker, err
        self.runs_tests = runs_tests
        # A database that has not answered in the time one test may take is not going to.
        self.answer_s = min(seconds, DATABASE_ANSWER_S)
        self.current: tuple[str, float] | None = None
        self.changed = threading.Condition()
        self.first = worker == "main" or not runs_tests
        if runs_tests:
            threading.Thread(target=self._watch, name=PLUGIN, daemon=True).start()

    def _note(self, text: str) -> None:
        """This worker's test, for the report another worker may write. A folder that is full or gone costs the
        report that one line, never the test."""
        with contextlib.suppress(OSError):
            self.run.mkdir(parents=True, exist_ok=True)
            (self.run / f"{self.worker}.test").write_text(text)

    # pytest calls these two around every test, set-up and teardown included.
    def pytest_runtest_logstart(self, nodeid: str, location: Any) -> None:
        if not self.runs_tests:
            return
        started = monotonic()
        self._note(f"{started}\n{nodeid}")
        faulthandler.dump_traceback_later(self.seconds + LAST_RESORT_S, exit=True, file=self.err)
        with self.changed:
            self.current = (nodeid, started)
            self.changed.notify()

    def pytest_runtest_logfinish(self, nodeid: str, location: Any) -> None:
        self._stop()

    # A person at a debugger prompt is not a hang, with --pdb and with a breakpoint() in a test.
    def pytest_enter_pdb(self, config: Any, pdb: Any) -> None:
        self._stop()

    def _stop(self) -> None:
        if not self.runs_tests:
            return
        with self.changed:
            self.current = None
            self.changed.notify()
        faulthandler.cancel_dump_traceback_later()
        self._note("")

    def pytest_unconfigure(self, config: Any) -> None:
        if not self.first:
            return
        report = self.run / REPORT
        if report.is_file():
            with contextlib.suppress(OSError, ValueError):
                sys.stdout.flush()
            self._say(f"hang: what the tests and the database waited for: {report}")
        else:
            shutil.rmtree(self.run, ignore_errors=True)

    def _say(self, line: str) -> None:
        self.err.write(line + "\n")
        self.err.flush()

    def _watch(self) -> None:
        with self.changed:
            while True:
                test = self.current
                left = None if test is None else test[1] + self.seconds - monotonic()
                if left is not None and left <= 0:
                    break
                self.changed.wait(left)
        self._end()

    def tests_running(self) -> list[str]:
        """One line per worker of the run that is in a test now."""
        now = monotonic()
        lines: list[str] = []
        with contextlib.suppress(OSError, ValueError):
            for state in sorted(self.run.glob("*.test")):
                started, _, nodeid = state.read_text().partition("\n")
                if nodeid:
                    lines.append(f"hang: {state.stem} was in {nodeid} for {int(now - float(started))} s")
        return lines or [f"hang: {self.worker} was in {self.current[0] if self.current else 'no test'}"]

    def _end(self) -> None:
        report, claim = self.run / REPORT, self.run / "hang.claim"
        try:
            # Whoever makes the claim writes the report, and the claim stays: the first hang of a run is the one
            # reported. A worker that reaches its limit later waits for the report before it ends: its own
            # connections are part of what the database is waiting for.
            try:
                claim.open("x").close()
            except FileExistsError:
                until = monotonic() + self.answer_s + REPORT_WRITE_S
                while not report.is_file() and monotonic() < until:
                    sleep(0.05)
                return
            except OSError:
                pass  # no folder to write in: the lines below still reach the run's output
            tests = self.tests_running()
            faulthandler.dump_traceback(file=self.err, all_threads=True)
            lines = [*tests, *database_lines(self.url, self.answer_s), *machine_lines()]
            for line in lines:
                self._say(line)
            with contextlib.suppress(OSError):
                part = self.run / f"{REPORT}.part"
                part.write_text("\n".join(lines) + "\n")
                part.replace(report)
                # Said here too: a run whose first process never closes still shows where the report is.
                self._say(f"hang: what the tests and the database waited for: {report}")
        finally:
            os._exit(EXIT_CODE)


def register(config: Any) -> None:
    """Watches every test of this pytest process (a pytest-xdist worker, or the only process of a run). Called in a
    conftest's `pytest_configure`, while the run's stderr is still its own."""
    if config.pluginmanager.has_plugin(PLUGIN):
        return
    worker_input: Any = getattr(config, "workerinput", None)
    hands_out = worker_input is None and getattr(config.option, "dist", "no") != "no"
    seconds, run, url = hang_watch_env(worker=worker_input is not None)
    if seconds <= 0:
        return
    worker = "main" if worker_input is None else str(worker_input["workerid"])
    err = os.fdopen(os.dup(2), "w")
    config.pluginmanager.register(HangWatch(seconds, run, url, worker, err, runs_tests=not hands_out), PLUGIN)
