# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# asyncpg ships without type information.
"""`make up` migrates the stack's database in place and stops only when a chain is ahead of this checkout
(scripts/schema_sync.py), by failure mode: a service's chain missing from the check, so a database another session
migrated ahead keeps serving code that does not match it; and a chain merely behind the code treated as a reason to
stop or wipe, when migrating forward keeps everyone's data and sessions; and a database that skipped a revision the
chain was later re-ordered to put before its head, which the one recorded head cannot show. Real PostgreSQL and the
real chains' heads; a throwaway database, dropped at the end."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import asyncpg
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "schema_sync.py"
PORT = os.environ.get("OPS_PG_PORT", "5477")
NAME = f"ops_test_schema_sync_{os.getpid()}"
ADMIN = f"postgresql://ops:ops@localhost:{PORT}/postgres"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schema_sync", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def build(rows: dict[str, str]) -> None:
    admin = await asyncpg.connect(ADMIN)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{NAME}"')
    finally:
        await admin.close()
    c = await asyncpg.connect(f"postgresql://ops:ops@localhost:{PORT}/{NAME}")
    try:
        for table, version in rows.items():
            await c.execute(f"CREATE TABLE {table} (version_num varchar(32) NOT NULL)")
            await c.execute(f"INSERT INTO {table} VALUES ($1)", version)  # noqa: S608
    finally:
        await c.close()


async def drop() -> None:
    admin = await asyncpg.connect(ADMIN)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
    finally:
        await admin.close()


@pytest.fixture
def database() -> Iterator[str]:
    try:
        asyncio.run(drop())
    except OSError:
        pytest.skip(f"PostgreSQL is not on :{PORT}; run make db-up")
    yield f"postgresql+asyncpg://ops:ops@localhost:{PORT}/{NAME}"
    asyncio.run(drop())


def check(url: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), url], capture_output=True, text=True, cwd=ROOT, check=False)


def test_a_kb_chain_ahead_of_the_code_stops_make_up_and_names_the_fix(database: str) -> None:
    sync = load()
    chains: tuple[tuple[str, str, str], ...] = sync.CHAINS
    heads: dict[str, str] = {table: sync.code_head(directory) for _, directory, table in chains}
    asyncio.run(build(heads))
    assert check(database).returncode == 0, "every chain at its head is in sync"
    asyncio.run(build({**heads, "alembic_version_kb": "9999_from_newer_code"}))
    ahead = check(database)
    assert ahead.returncode == 4, ahead.stdout + ahead.stderr
    assert "kb database at 9999_from_newer_code" in ahead.stdout and "make reset-db" in ahead.stdout, ahead.stdout


def test_a_chain_behind_the_code_is_migrated_not_wiped(database: str) -> None:
    sync = load()
    chains: tuple[tuple[str, str, str], ...] = sync.CHAINS
    heads: dict[str, str] = {table: sync.code_head(directory) for _, directory, table in chains}
    # platform's first revision: a database built by older code, which make up migrates forward.
    script = sync.ScriptDirectory.from_config(sync.Config(str(sync.ROOT / "services/platform-service/alembic.ini")))
    first = next(r.revision for r in script.walk_revisions() if r.down_revision is None)
    asyncio.run(build({**heads, "alembic_version_platform": first}))
    behind = check(database)
    assert behind.returncode == 0, behind.stdout + behind.stderr
    assert f"platform database at {first}" in behind.stdout and "migrates it forward" in behind.stdout, behind.stdout


def chain_dir(tmp_path: Path, name: str, revisions: dict[str, str | None]) -> str:
    """An alembic folder holding `revisions` (id -> its down_revision), as the code's chain for one service."""
    folder = tmp_path / name
    (folder / "migrations" / "versions").mkdir(parents=True)
    (folder / "alembic.ini").write_text("[alembic]\nscript_location = %(here)s/migrations\n")
    for rev, down in revisions.items():
        (folder / "migrations" / "versions" / f"{rev}.py").write_text(f'revision = "{rev}"\ndown_revision = {down!r}\n')
    return str(folder)


def test_a_database_that_skipped_a_revision_the_chain_now_puts_before_its_head_stops_make_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The version table holds only the head, so a database migrated before a revision was re-parented and one built
    after it hold the same row; the record of what ran is what tells them apart."""
    sync = load()
    monkeypatch.setenv("OPS_PORT_OFFSET", "400")
    table = "alembic_version_models"
    old = chain_dir(tmp_path, "old", {"r1": None, "r2": "r1", "r3": "r2"})
    new = chain_dir(tmp_path, "new", {"r1": None, "r2": "r1", "r4": "r2", "r3": "r4"})
    chains = (("models", new, table),)
    code, lines = sync.judge({table: "r3"}, {table: sync.ancestry(old, "r3")}, chains)
    text = "\n".join(lines)
    assert code == 5 and "r4" in text, text
    assert "make reset-db OPS_PORT_OFFSET=400" in text and "by hand" in text, text
    assert sync.judge({table: "r3"}, {table: sync.ancestry(new, "r3")}, chains) == (0, []), "built after the move"


def test_the_applied_revisions_are_recorded_after_a_migrate_and_a_missing_one_stops_make_up(database: str) -> None:
    sync = load()
    chains: tuple[tuple[str, str, str], ...] = sync.CHAINS
    heads: dict[str, str] = {table: sync.code_head(directory) for _, directory, table in chains}
    asyncio.run(build({}))
    for flag in ("--begin", "--note"):
        if flag == "--note":
            fill(heads)
        done = subprocess.run(
            [sys.executable, str(SCRIPT), database, flag], capture_output=True, text=True, cwd=ROOT, check=False
        )
        assert done.returncode == 0, done.stdout + done.stderr
    assert check(database).stdout == "", "a database that ran every revision of its chain is in sync"
    applied = sync.ancestry("services/models-service", heads["alembic_version_models"])
    lost = sorted(applied - {heads["alembic_version_models"]})[0]
    asyncio.run(sync.write_record(database, {"alembic_version_models": applied - {lost}}))
    stopped = check(database)
    assert stopped.returncode == 5 and lost in stopped.stdout and "make reset-db" in stopped.stdout, stopped.stdout


def test_a_first_record_is_written_only_for_a_chain_this_migrate_built_from_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database with no record is not written down as having run its chain's whole ancestry: that would hide the
    revision it skipped for good. Only a chain that was empty when the migrate began has a first record."""
    sync = load()
    monkeypatch.setenv("OPS_PORT_OFFSET", "0")
    table = "alembic_version_models"
    old = chain_dir(tmp_path, "old", {"r1": None, "r2": "r1", "r3": "r2"})
    new = chain_dir(tmp_path, "new", {"r1": None, "r2": "r1", "r4": "r2", "r3": "r4"})
    chains = (("models", new, table),)
    db: dict[str, str | None] = {table: "r3"}
    assert sync.noted(db, {table: None}, {table: None}, chains) == (0, [], {table: sync.ancestry(new, "r3")})
    code, lines, write = sync.noted(db, {table: None}, {table: "r2"}, chains)
    assert (code, lines, write) == (0, [], {table: sync.UNVERIFIED}), "had a head before the record: marked"
    assert sync.noted(db, {table: None}, {}, chains)[2] == {table: sync.UNVERIFIED}, "no note of where it began"
    assert sync.noted(db, {table: sync.UNVERIFIED}, {table: None}, chains) == (0, [], {}), "a mark is never replaced"
    code, lines = sync.judge(db, {table: sync.UNVERIFIED}, chains)
    assert code == 0 and "make reset-db" in "\n".join(lines), "and make up warns every time"
    code, lines, write = sync.noted(db, {table: sync.ancestry(old, "r3")}, {table: "r3"}, chains)
    assert code == 5 and write == {} and "r4" in "\n".join(lines), "a skip is named and the record kept"


def test_a_record_gains_only_the_revisions_a_migrate_ran_and_a_gap_marks_the_chain_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record may only gain what alembic ran between the head the migrate began at and the head it left. A record
    that did not cover the head it began at was left behind by a start that does not note (a service's own upgrade, a
    checkout without the record): a revision moved in front meanwhile never ran, and recording it hides it for good."""
    sync = load()
    monkeypatch.setenv("OPS_PORT_OFFSET", "0")
    table = "alembic_version_models"
    plain = (("models", chain_dir(tmp_path, "plain", {"r1": None, "r2": "r1", "r3": "r2"}), table),)
    moved = (("models", chain_dir(tmp_path, "moved", {"r1": None, "r2": "r1", "r4": "r2", "r3": "r4"}), table),)
    record = {"r1", "r2"}
    assert sync.noted({table: "r3"}, {table: record}, {table: "r2"}, plain) == (0, [], {table: {"r1", "r2", "r3"}})
    ran = sync.noted({table: "r3"}, {table: record}, {table: "r2"}, moved)
    assert ran == (0, [], {table: {"r1", "r2", "r3", "r4"}}), "r4 is between where it began and where it left: it ran"
    code, lines, write = sync.noted({table: "r3"}, {table: record}, {table: "r3"}, moved)
    assert (code, lines, write) == (0, [], {table: sync.UNVERIFIED}), "began at a head the record lacks: no gain"
    judged = sync.judge({table: "r3"}, {table: sync.UNVERIFIED}, moved)
    assert judged[0] == 0 and "make reset-db" in "\n".join(judged[1]), "and make up keeps warning"


def fill(rows: dict[str, str]) -> None:
    """Version tables with their rows in the database the `database` fixture made, as a migrate leaves them."""

    async def go() -> None:
        c = await asyncpg.connect(f"postgresql://ops:ops@localhost:{PORT}/{NAME}")
        try:
            for table, version in rows.items():
                await c.execute(f"CREATE TABLE {table} (version_num varchar(32) NOT NULL)")
                await c.execute(f"INSERT INTO {table} VALUES ($1)", version)  # noqa: S608
        finally:
            await c.close()

    asyncio.run(go())


def test_begin_lets_note_record_an_empty_database_and_mark_one_that_was_not(database: str) -> None:
    sync = load()
    chains: tuple[tuple[str, str, str], ...] = sync.CHAINS
    heads: dict[str, str] = {table: sync.code_head(directory) for _, directory, table in chains}

    def run(*flags: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), database, *flags], capture_output=True, text=True, cwd=ROOT, check=False
        )

    asyncio.run(build({}))
    assert run("--begin").returncode == 0
    fill(heads)
    assert run("--note").returncode == 0
    built = check(database)
    assert built.returncode == 0 and built.stdout == "", "built from empty: recorded, nothing to warn about"
    asyncio.run(build(heads))
    assert run("--begin").returncode == 0 and run("--note").returncode == 0
    assert "make reset-db" in check(database).stdout, "migrated before the record: marked, warned"
    assert run("--note").returncode == 0
    assert "make reset-db" in check(database).stdout, "and the next migrate does not clear the warning"


def refused(url: str, *flags: str, **env: str) -> str:
    """The refusal message, or fails: URLs here point at port 1, so a guard that lets a call through cannot reach a
    database, it errors on the connection instead."""
    out = subprocess.run(
        [sys.executable, str(SCRIPT), url, *flags],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env={**os.environ, **env},
        check=False,
    )
    assert out.returncode != 0 and "refusing" in out.stdout + out.stderr, (flags, out.stdout, out.stderr[-300:])
    return out.stdout + out.stderr


def test_a_reset_of_a_stack_database_needs_the_flag_only_make_reset_db_passes() -> None:
    url = "postgresql+asyncpg://ops:ops@localhost:1/ops_runtime"
    assert "only make reset-db" in refused(url, "--reset")


def test_a_runner_database_is_never_reset_flag_or_not() -> None:
    for name in ("ops_test_r1_abc", "ops_usecase", "ops_testing"):
        url = f"postgresql+asyncpg://ops:ops@localhost:1/{name}"
        assert "its runner owns it" in refused(url, "--reset"), name
        assert "its runner owns it" in refused(url, "--reset", "--confirmed-by-reset-db"), name


def test_a_shared_stack_never_resets_or_creates_a_database_but_its_own() -> None:
    env = {"OPS_INFRA": "shared", "OPS_PORT_OFFSET": "400"}
    for name in ("ops_runtime", "ops_runtime_300"):
        url = f"postgresql+asyncpg://ops:ops@localhost:1/{name}"
        assert "owns only ops_runtime_400" in refused(url, "--reset", "--confirmed-by-reset-db", **env)
        assert "owns only ops_runtime_400" in refused(url, "--create", **env)


def test_create_makes_a_missing_database_once_and_leaves_an_existing_one(database: str) -> None:
    asyncio.run(drop())
    # ops_test_ names are the test runners'; the create path takes any other name.
    scratch = database.rsplit("/", 1)[0] + f"/ops_scratch_{os.getpid()}"

    def create() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), scratch, "--create"], capture_output=True, text=True, cwd=ROOT, check=False
        )

    async def exists(drop_it: bool = False) -> bool:
        admin = await asyncpg.connect(ADMIN)
        try:
            name = f"ops_scratch_{os.getpid()}"
            found = bool(await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name))
            if drop_it:
                await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            return found
        finally:
            await admin.close()

    try:
        first, second = create(), create()
        assert first.returncode == 0 and "created" in first.stdout, first.stdout + first.stderr
        assert second.returncode == 0 and "created" not in second.stdout, second.stdout + second.stderr
        assert asyncio.run(exists())
    finally:
        asyncio.run(exists(drop_it=True))


def test_an_offset_stack_stops_at_a_database_another_checkout_used(database: str, tmp_path: Path) -> None:
    """Every worktree shares the run folder of an offset, so the checkout is told apart by what the folder records."""
    name = f"ops_scratch_{os.getpid()}_adopt"
    url = database.rsplit("/", 1)[0] + f"/{name}"
    shared, mine, other = tmp_path / "offset-7", tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()

    def create(
        checkout: Path, *flags: str, run: Path = shared, do: str = "--create"
    ) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(SCRIPT), url, do, "--run-dir", str(run), "--checkout", str(checkout), *flags]
        return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, check=False)

    async def forget() -> None:
        admin = await asyncpg.connect(ADMIN)
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await admin.close()

    def stops(res: subprocess.CompletedProcess[str], *words: str) -> None:
        assert res.returncode != 0 and all(w in res.stderr for w in (name, "ADOPT_DB=1 RESET=1", *words)), res

    try:
        assert create(mine).returncode == 0
        assert create(mine).returncode == 0, "the checkout that made it goes on"
        stops(create(other, do="--check-owner"), str(mine))
        stops(create(other), str(mine))
        assert create(mine).returncode == 0, "a refused checkout records nothing"
        # A stack started before the record existed: its run stamps name the checkout.
        (shared / "db-made").unlink()
        (shared / "agents.rev").write_text(f"{mine} 0123abc\n")
        stops(create(other), str(mine))
        assert create(mine).returncode == 0
        stops(create(other, run=tmp_path / "another-clone"), "has not used it")
        shutil.rmtree(mine)
        stops(create(other), f"{mine}, which is gone")
        assert create(other, "--adopt").returncode == 0
        assert create(other).returncode == 0
    finally:
        asyncio.run(forget())


def test_make_up_checks_the_database_before_it_claims_the_offset_or_stops_a_service() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "MFLAGS", "PYTEST_CURRENT_TEST"))}
    cmd = ["make", "-n", "up", "OPS_INFRA=shared", "OPS_PORT_OFFSET=7"]
    plan = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, env=env, check=True).stdout
    assert 0 <= plan.find("--check-owner") < plan.find("check-offset") < plan.find("stop-stale"), plan[:2000]


def test_make_up_stops_at_a_database_that_is_not_there_before_it_stops_a_service(database: str) -> None:
    missing = subprocess.run(
        [sys.executable, str(SCRIPT), database, "--exists"], capture_output=True, text=True, cwd=ROOT, check=False
    )
    assert missing.returncode == 1 and f"no database {NAME}" in missing.stdout, (missing.stdout, missing.stderr)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "MAKE", "MFLAGS", "PYTEST_CURRENT_TEST"))}
    cmd = ["make", "-n", "up"]
    plan = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, env=env, check=True).stdout
    assert 0 <= plan.find("--exists") < plan.find("stop-stale"), plan[:2000]
