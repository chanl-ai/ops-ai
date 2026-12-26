"""A test run that hangs ends itself and says what it waited for (ops_store.hang_watch), by failure mode: a hung
test holds the whole run until an outer limit kills it with no word on which test it was; the report names the test
but not the lock it waited on, or prints a statement's values; under pytest-xdist only one worker is named and the
path of the report is lost above the crash output; a healthy run is ended or leaves a report behind.
Each case starts a real pytest in a folder of its own, whose test holds a lock on a table of the test database and
waits on it for ever."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg  # pyright: ignore[reportMissingTypeStubs]
import pytest

LIMIT = 3  # seconds one test of the started run may take
OUTER = 60  # seconds before the started run is killed: only a run that did not end itself gets here
PATH_LINE = "hang: what the tests and the database waited for: "
SECRET_TEXT, SECRET_NUMBER = "secret-value-123", "987654"

CONFTEST = """\
from ops_store import hang_watch


def pytest_configure(config):
    hang_watch.register(config)
"""

# One connection locks the table and keeps its transaction open; a second reads the table and waits for the lock.
# Both write their database pids to a file first, so the report can be read by pid.
WAITS_ON_A_LOCK = """\
import asyncio
import os

import asyncpg


async def wait_for_ever():
    url, table = os.environ["HANG_WATCH_URL"], os.environ["HANG_WATCH_TABLE"]
    holder, waiter = await asyncpg.connect(url), await asyncpg.connect(url)
    await holder.execute("BEGIN")
    await holder.execute("LOCK TABLE " + table + " IN ACCESS EXCLUSIVE MODE")
    pids = [await c.fetchval("SELECT pg_backend_pid()") for c in (holder, waiter)]
    with open(os.environ["HANG_WATCH_PIDS"], "w") as f:
        f.write(f"{pids[0]} {pids[1]}")
    await waiter.fetch("SELECT * FROM " + table + " WHERE note = 'SECRET_TEXT' AND n = SECRET_NUMBER")


def test_waits_for_a_locked_table():
    asyncio.run(wait_for_ever())
""".replace("SECRET_TEXT", SECRET_TEXT).replace("SECRET_NUMBER", SECRET_NUMBER)

SLEEPS = """\
import time


def test_sleeps_past_the_limit():
    time.sleep(600)
"""

# Three tests of 1.2 s: the run takes longer than the limit and no single test does.
HEALTHY = """\
import time

import pytest


@pytest.mark.parametrize("k", [1, 2, 3])
def test_ends_in_time(k):
    time.sleep(1.2)
"""


@dataclass
class Run:
    code: int | None  # None: the run did not end itself and was killed
    out: str
    err: str
    hang_dir: Path
    pids: tuple[int, int] | None  # (the connection holding the lock, the connection waiting for it)

    @property
    def shown(self) -> str:
        return f"exit {self.code}\n--- stdout\n{self.out}\n--- stderr\n{self.err}"

    def reports(self) -> list[Path]:
        return sorted(self.hang_dir.rglob("hang.txt"))

    def ended_itself(self) -> None:
        assert self.code is not None, f"the run did not end itself within {OUTER} s\n{self.shown}"
        assert self.code != 0, f"a run with a hung test ended with exit code 0\n{self.shown}"

    def report(self) -> str:
        self.ended_itself()
        found = self.reports()
        assert len(found) == 1, f"one hang.txt for the run, found {found}\n{self.shown}"
        return found[0].read_text()


def database_url() -> str:
    url = os.environ.get("OPS_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("the locks and waits read here are PostgreSQL's (OPS_TEST_DATABASE_URL)")
    return url.replace("+asyncpg", "", 1)


async def _connect(url: str) -> Any:
    return await asyncpg.connect(url)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


async def _create(url: str, table: str) -> None:
    conn = await _connect(url)
    try:
        await conn.execute(f"CREATE TABLE {table} (note text, n integer)")
    finally:
        await conn.close()


async def _drop(url: str, table: str) -> None:
    """Ends the connections still holding or waiting for the table's lock, then drops it."""
    conn = await _connect(url)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND query LIKE $1",
            f"%{table}%",
        )
        await conn.execute(f"DROP TABLE IF EXISTS {table}")
    finally:
        await conn.close()


def start(folder: Path, files: dict[str, str], *args: str, combined: bool = False, **env: str) -> Run:
    """A pytest of its own in `folder`, with the hang watch registered and a limit of LIMIT seconds for one test.
    `combined` reads stdout and stderr as one stream, in the order the run wrote them."""
    folder.mkdir(parents=True, exist_ok=True)
    hang_dir = folder / "hangs"
    pids_file = folder / "pids"
    for name, text in {"conftest.py": CONFTEST, "pytest.ini": "[pytest]\n", **files}.items():
        (folder / name).write_text(text)
    inherited = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "OPS_TEST_HANG_"))}
    proc = subprocess.Popen(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
        cwd=folder,
        env={
            **inherited,
            "OPS_TEST_HANG_SECONDS": str(LIMIT),
            "OPS_TEST_HANG_DIR": str(hang_dir),
            "HANG_WATCH_PIDS": str(pids_file),
            **env,
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if combined else subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    code: int | None
    try:
        out, err = proc.communicate(timeout=OUTER)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        code = None
    finally:
        with contextlib.suppress(ProcessLookupError):  # workers a run left behind
            os.killpg(proc.pid, signal.SIGKILL)
    pids = None
    if pids_file.exists():
        holder, waiter = pids_file.read_text().split()
        pids = (int(holder), int(waiter))
    return Run(code, out, err or "", hang_dir, pids)


def start_on_a_locked_table(folder: Path, files: dict[str, str], *args: str, combined: bool = False) -> Run:
    """`start`, with a table of the test database for the run's test to lock; the table and any connection still
    waiting on it are gone at the end."""
    url = database_url()
    table = "hang_watch_" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:12])  # letters only
    asyncio.run(_create(url, table))
    try:
        return start(folder, files, *args, combined=combined, HANG_WATCH_URL=url, HANG_WATCH_TABLE=table)
    finally:
        asyncio.run(_drop(url, table))


def last_line(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def words(line: str) -> set[str]:
    return set(re.findall(r"\w+", line))


@pytest.fixture(scope="module")
def hung_run(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Run]:
    """One run without workers whose only test waits on a locked table."""
    yield start_on_a_locked_table(tmp_path_factory.mktemp("hung"), {"test_lock.py": WAITS_ON_A_LOCK})


def test_a_hung_test_ends_the_run_naming_the_test_and_the_report_path_last(hung_run: Run) -> None:
    hung_run.ended_itself()
    assert re.search(
        r"^hang: main was in test_lock\.py::test_waits_for_a_locked_table for \d+ s$", hung_run.err, re.M
    ), hung_run.shown
    (report,) = hung_run.reports() or [None]
    assert report is not None, f"no hang.txt under {hung_run.hang_dir}\n{hung_run.shown}"
    path_line = PATH_LINE + str(report.resolve())
    assert path_line in (last_line(hung_run.err), last_line(hung_run.out)), hung_run.shown


def test_the_report_names_the_lock_waited_on_and_its_holder_without_the_statement_values(hung_run: Run) -> None:
    report = hung_run.report()
    assert hung_run.pids is not None, "the test never reached its lock\n" + hung_run.shown
    holder, waiter = (str(p) for p in hung_run.pids)
    lines = report.splitlines()
    assert any(ln.startswith("hang: main was in test_lock.py::test_waits_for_a_locked_table for ") for ln in lines)
    waiting = [ln for ln in lines if "Lock" in ln and waiter in words(ln)]
    assert len(waiting) == 1, f"one row for the waiting connection {waiter} with its Lock wait event\n{report}"
    assert holder in words(waiting[0]), f"the waiting row names the connection that blocks it ({holder})\n{report}"
    assert re.search(r"SELECT \* FROM hang_watch_[a-z]+", waiting[0]), f"the statement's first words\n{report}"
    holding = [ln for ln in lines if ln not in waiting and holder in words(ln) and "idle in transaction" in ln]
    assert len(holding) == 1, f"one row for the connection {holder} holding the lock\n{report}"
    assert SECRET_TEXT not in report and SECRET_NUMBER not in report, f"a statement's value is in the report\n{report}"
    assert re.search(r"\b\d+ MB\b", report), f"the machine's free memory in MB\n{report}"
    assert re.search(r"load", report, re.I), f"the machine's load average\n{report}"


def test_under_workers_every_worker_and_its_test_is_named_and_the_report_path_is_the_last_line(
    tmp_path: Path,
) -> None:
    # --max-worker-restart 0: a worker that ended itself is not replaced, so the run ends after the first one.
    run = start_on_a_locked_table(
        tmp_path,
        {"test_lock.py": WAITS_ON_A_LOCK, "test_sleep.py": SLEEPS},
        *("-n", "2", "--dist", "loadfile", "--max-worker-restart", "0"),
        combined=True,
    )
    report = run.report()
    in_test = {
        nodeid: worker
        for worker, nodeid in re.findall(r"^hang: (gw\d) was in (\S+) for \d+ s$", run.out, re.M)
        if nodeid.startswith("test_")
    }
    assert set(in_test) == {
        "test_lock.py::test_waits_for_a_locked_table",
        "test_sleep.py::test_sleeps_past_the_limit",
    }, run.shown
    assert set(in_test.values()) == {"gw0", "gw1"}, run.shown
    for nodeid, worker in in_test.items():
        assert f"hang: {worker} was in {nodeid} for " in report, report
    assert last_line(run.out) == PATH_LINE + str(run.reports()[0].resolve()), run.shown


def test_a_run_whose_tests_each_end_in_time_is_left_alone_and_leaves_no_report(tmp_path: Path) -> None:
    run = start(tmp_path, {"test_healthy.py": HEALTHY})
    assert run.code == 0, run.shown
    assert "3 passed" in run.out, run.shown
    assert "hang:" not in run.out + run.err, run.shown
    assert run.reports() == []
