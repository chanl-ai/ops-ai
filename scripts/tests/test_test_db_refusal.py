"""test_db.py makes and drops the databases of test runs; a name that is a stack's database is never one of them."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import asyncpg  # pyright: ignore[reportMissingTypeStubs]
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]


def load() -> ModuleType:
    sys.path.insert(0, str(SCRIPTS))
    try:
        import test_db  # noqa: PLC0415  # the script's own module, found beside it
    finally:
        sys.path.remove(str(SCRIPTS))
    return test_db


def test_no_stack_database_is_taken_for_a_test_database() -> None:
    test_db = load()
    # Port 1: a refusal fires before any connection, and a miss would fail on the connection instead.
    for name in ("ops_runtime", "ops_runtime_400"):
        url = f"postgresql+asyncpg://ops:ops@localhost:1/{name}"
        for call in (test_db.create(url), test_db.clone(url, None), test_db.reuse_or_drop(url)):
            with pytest.raises(SystemExit, match="refusing"):
                asyncio.run(call)


def test_a_database_not_named_as_a_test_database_is_never_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stack's own second database reaches this script when OPS_DATABASE_URL names it."""
    test_db = load()
    server = f"ops:ops@localhost:{os.environ.get('OPS_PG_PORT', '5477')}"
    name = f"ops_second_stack_{os.getpid()}"
    url = f"postgresql+asyncpg://{server}/{name}"

    async def sql(query: str) -> object:
        c = await asyncpg.connect(f"postgresql://{server}/postgres")  # pyright: ignore[reportUnknownMemberType]
        try:
            return await c.fetchval(query)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        finally:
            await c.close()

    async def behind(_: str) -> dict[str, str]:
        return {table: "an_older_revision" for _service, _directory, table in test_db.VERSION_TABLES}

    exists = f"SELECT 1 FROM pg_database WHERE datname = '{name}'"  # noqa: S608
    asyncio.run(sql(f'CREATE DATABASE "{name}"'))
    try:
        monkeypatch.setenv("OPS_TEST_FRESH", "1")
        monkeypatch.setattr(test_db, "recorded", behind)
        # The fresh switch, and the rebuild of a database whose recorded revisions are older than the code.
        for call in (test_db.reuse_or_drop, test_db.create):
            with pytest.raises(SystemExit, match="only a database named ops_test"):
                asyncio.run(call(url))
            assert asyncio.run(sql(exists)) == 1, call.__name__
    finally:
        asyncio.run(sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_a_run_of_the_script_asked_for_a_fresh_database_drops_the_one_it_was_given() -> None:
    server = f"ops:ops@localhost:{os.environ.get('OPS_PG_PORT', '5477')}"
    name = f"ops_test_fresh_{os.getpid()}"
    url = f"postgresql+asyncpg://{server}/{name}"

    async def sql(database: str, query: str) -> object:
        c = await asyncpg.connect(f"postgresql://{server}/{database}")  # pyright: ignore[reportUnknownMemberType]
        try:
            return await c.fetchval(query)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        finally:
            await c.close()

    asyncio.run(sql("postgres", f'CREATE DATABASE "{name}"'))
    try:
        asyncio.run(sql(name, "CREATE TABLE left_by_an_earlier_run (id int)"))
        env = {**os.environ, "OPS_TEST_FRESH": "1"}
        run = subprocess.run(
            [sys.executable, str(SCRIPTS / "test_db.py"), url], env=env, capture_output=True, text=True, check=False
        )
        assert run.returncode == 0, run.stderr[-2000:]
        assert asyncio.run(sql(name, "SELECT to_regclass('left_by_an_earlier_run')")) is None
    finally:
        asyncio.run(sql("postgres", f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def test_an_existing_test_database_is_said_to_be_reused_and_is_dropped_only_when_asked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    test_db = load()
    server = f"ops:ops@localhost:{os.environ.get('OPS_PG_PORT', '5477')}"
    name = f"ops_test_reuse_{os.getpid()}"

    async def admin(sql: str) -> object:
        c = await asyncpg.connect(f"postgresql://{server}/postgres")  # pyright: ignore[reportUnknownMemberType]
        try:
            return await c.fetchval(sql)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        finally:
            await c.close()

    exists = f"SELECT 1 FROM pg_database WHERE datname = '{name}'"  # noqa: S608
    asyncio.run(admin(f'CREATE DATABASE "{name}"'))
    try:
        url = f"postgresql+asyncpg://{server}/{name}"
        monkeypatch.delenv("OPS_TEST_FRESH", raising=False)
        asyncio.run(test_db.reuse_or_drop(url))
        assert f"reusing {name}" in capsys.readouterr().err and asyncio.run(admin(exists)) == 1
        monkeypatch.setenv("OPS_TEST_FRESH", "1")
        asyncio.run(test_db.reuse_or_drop(url))
        assert asyncio.run(admin(exists)) is None
    finally:
        asyncio.run(admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
