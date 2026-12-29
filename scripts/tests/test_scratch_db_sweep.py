# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# asyncpg ships without type information.
"""The scratch database sweep (scripts/scratch_db_sweep.py), by failure mode: a run still writing to its database is
dropped between two tests because the pid in the database's name has exited (a run started under a parent that
returned, or a name made by a process that is gone); a session that connects between the sweep's look and its drop is
killed; the QA runner's database is touched; and a finished run's database is never cleaned up. Real PostgreSQL;
every database here is made and dropped by the test."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import time
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import asyncpg
import pytest

ROOT = Path(__file__).resolve().parents[2]
PORT = os.environ.get("OPS_PG_PORT", "5477")
ADMIN = f"postgresql://ops:ops@localhost:{PORT}/postgres"
# A pid no process holds: pids on macOS and Linux stay below this.
DEAD = 4_000_000


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("scratch_db_sweep", ROOT / "scripts" / "scratch_db_sweep.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sweep = load()
# What this process's databases start with. A sweep here with the clock ahead looks at nothing else: on a shared server
# another run's quiet database would count as finished and be dropped.
OWN = f"ops_test_r{DEAD}_{os.getpid():x}"


async def exists(name: str) -> bool:
    c = await asyncpg.connect(ADMIN)
    try:
        return bool(await c.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name))
    finally:
        await c.close()


async def admin(sql: str) -> None:
    c = await asyncpg.connect(ADMIN)
    try:
        await c.execute(sql)
    finally:
        await c.close()


@pytest.fixture
def made() -> Iterator[list[str]]:
    names: list[str] = []
    yield names
    for name in names:
        asyncio.run(admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def make(made: list[str], name: str) -> str:
    asyncio.run(admin(f'CREATE DATABASE "{name}"'))
    made.append(name)
    return name


def test_a_run_still_writing_keeps_its_database_when_the_pid_in_its_name_is_gone(made: list[str]) -> None:
    name = make(made, f"{OWN}a")
    asyncio.run(sweep.sweep(ADMIN, dry_run=False, only=OWN))
    assert asyncio.run(exists(name)), "a database written in the last hour was dropped"


def test_a_finished_runs_database_is_dropped_once_it_has_been_quiet(made: list[str]) -> None:
    name = make(made, f"{OWN}b")
    worker = make(made, f"{name}_gw3")  # a parallel run's worker copy (scripts/test_db.py --workers)
    asyncio.run(sweep.sweep(ADMIN, dry_run=False, now=time.time() + 2 * sweep.QUIET_S, only=OWN))
    assert not asyncio.run(exists(name))
    assert not asyncio.run(exists(worker)), "a finished parallel run's worker copy was left behind"


def test_a_number_too_long_for_a_process_id_does_not_stop_the_sweep(made: list[str]) -> None:
    """No process has such a number, so its database is a finished run's, and the ones listed after it are swept too."""
    prefix = f"ops_test_r{2**70}_{os.getpid():x}"
    names = [make(made, f"{prefix}_{k}") for k in "ab"]
    dropped = asyncio.run(sweep.sweep(ADMIN, dry_run=False, now=time.time() + 2 * sweep.QUIET_S, only=prefix))
    assert sorted(dropped) == names


def test_a_sweep_told_where_to_look_leaves_every_other_runs_database(made: list[str]) -> None:
    mine = make(made, f"{OWN}d")
    # Stands in for another run's database: dead pid, no session, quiet by the clock the sweep is given.
    other = make(made, f"{OWN}e")
    asyncio.run(sweep.sweep(ADMIN, dry_run=False, now=time.time() + 2 * sweep.QUIET_S, only=f"{OWN}d"))
    assert (asyncio.run(exists(mine)), asyncio.run(exists(other))) == (False, True)


def test_the_qa_runners_database_is_never_touched(made: list[str]) -> None:
    name = make(made, f"ops_test_head_{DEAD}")
    sibling = make(made, f"ops_test_head_{DEAD}_conformance")
    asyncio.run(sweep.sweep(ADMIN, dry_run=False, now=time.time() + 2 * sweep.QUIET_S, only=name))
    assert asyncio.run(exists(name)) and asyncio.run(exists(sibling))


def test_a_session_that_connects_after_the_look_is_not_killed(made: list[str]) -> None:
    name = make(made, f"{OWN}c")

    async def run() -> tuple[bool, int]:
        held = await asyncpg.connect(ADMIN.replace("/postgres", f"/{name}"))
        try:
            c = await asyncpg.connect(ADMIN)
            try:
                dropped = await sweep.drop(c, name)  # the sweep saw no session; this one arrived since
            finally:
                await c.close()
            return dropped, await held.fetchval("SELECT 1")
        finally:
            await held.close()

    dropped, alive = asyncio.run(run())
    assert (dropped, alive) == (False, 1)
    assert asyncio.run(exists(name))


def test_prune_drops_an_idle_old_database_and_keeps_one_with_a_session(made: list[str]) -> None:
    prefix = f"ops_test_prune{os.getpid():x}_"  # every other session's databases fall outside it
    idle = make(made, f"{prefix}idle")
    busy = make(made, f"{prefix}busy")

    async def run() -> tuple[list[str], int]:
        held = await asyncpg.connect(ADMIN.replace("/postgres", f"/{busy}"))
        try:
            return await sweep.prune(ADMIN, hours=0, prefixes=(prefix,))
        finally:
            await held.close()

    names, freed = asyncio.run(run())
    assert names == [idle] and freed > 0
    assert not asyncio.run(exists(idle)) and asyncio.run(exists(busy))
    assert asyncio.run(sweep.prune(ADMIN, hours=3, prefixes=(prefix,), dry_run=True)) == ([], 0)


def test_a_database_dropped_after_the_sweep_listed_it_is_skipped_not_an_error() -> None:
    async def look() -> float | None:
        c = await asyncpg.connect(ADMIN)
        try:
            # No database has this oid, as when another run drops one between the list and the file times.
            return await sweep.last_write(c, DEAD)
        finally:
            await c.close()

    assert asyncio.run(look()) is None


def test_prune_picks_only_an_old_idle_database_named_as_ours(made: list[str]) -> None:
    """Every prefix and database the real run would see, so a dry run: nothing of another session is dropped."""
    tag = f"{os.getpid():x}"
    old = make(made, f"ops_test_pick{tag}_old")
    busy = make(made, f"ops_test_pick{tag}_busy")
    lookalikes = [make(made, f"ops_testing_pick{tag}"), make(made, f"my_ops_test_pick{tag}")]
    time.sleep(5)
    now = time.time()
    young = make(made, f"ops_test_pick{tag}_young")

    async def run() -> list[str]:
        held = await asyncpg.connect(ADMIN.replace("/postgres", f"/{busy}"))
        try:
            names, _ = await sweep.prune(ADMIN, hours=3 / 3600, dry_run=True, now=now)
            return names
        finally:
            await held.close()

    picked = sorted({*asyncio.run(run())} & {old, busy, young, *lookalikes})
    assert picked == [old], picked
