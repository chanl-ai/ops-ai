"""The structured-extract revision's downgrade, as the offline SQL a DBA runs (`alembic downgrade --sql`): a
correction's field path longer than the old 128-character column is refused with nothing changed, and a shorter one
goes down whole. The SQL is rendered offline and run on the test database, so the check covers the statements a DBA
would read, not a Python path that only exists online."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine

REVISION = "20261204_0304_structured_extract"
SERVICE = Path(__file__).resolve().parents[1]
WIDTH = (
    "SELECT character_maximum_length FROM information_schema.columns "
    "WHERE table_schema = current_schema() AND table_name = 'extraction_corrections' AND column_name = 'field'"
)

pytestmark = pytest.mark.postgresql_only("runs the rendered PostgreSQL script through asyncpg")


def _config() -> Config:
    cfg = Config(str(SERVICE / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVICE / "migrations"))
    return cfg


def _rendered_downgrade() -> str:
    previous = ScriptDirectory.from_config(_config()).get_revision(REVISION).down_revision
    assert isinstance(previous, str)
    out = io.StringIO()
    cwd = os.getcwd()
    os.chdir(SERVICE)
    try:
        with contextlib.redirect_stdout(out):
            command.downgrade(_config(), f"{REVISION}:{previous}", sql=True)
    finally:
        os.chdir(cwd)
    return out.getvalue()


async def _run(url: str, sql: str) -> BaseException | None:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            raw = await c.get_raw_connection()
            try:
                await raw.driver_connection.execute(sql)  # type: ignore[union-attr]
            except Exception as e:  # the refusal is the finding
                return e
    finally:
        await engine.dispose()
    return None


async def _query(url: str, sql: str, **params: Any) -> list[Any]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as c:
            result = await c.execute(sa.text(sql), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


def _correct(url: str, tenant: str, field: str) -> None:
    asyncio.run(
        _query(
            url,
            "INSERT INTO extraction_corrections (tenant_id, extraction_id, field, original, original_confidence,"
            " corrected, corrected_by, corrected_at, team) VALUES (:t, 'ext_1', :f, 'a', 1.0, 'b', 'p@x.test', now(),"
            " 'team_ops')",
            t=tenant,
            f=field,
        )
    )


def test_a_field_path_over_128_characters_refuses_the_downgrade_and_a_shorter_one_goes_down(database_url: str) -> None:
    tenant = f"t_{uuid.uuid4().hex[:10]}"
    long_path = "lines[12]." + "x" * 130
    short_path = "lines[3].amount"
    try:
        _correct(database_url, tenant, long_path)
        _correct(database_url, tenant, short_path)
        # Later revisions come off first, so the script's version guard finds the database at this revision.
        command.downgrade(_config(), REVISION)
        script = _rendered_downgrade()

        error = asyncio.run(_run(database_url, script))
        assert error is not None, "a 140-character path went down"
        assert "128" in str(error)
        assert asyncio.run(_query(database_url, WIDTH))[0][0] == 256
        kept = asyncio.run(
            _query(database_url, "SELECT field FROM extraction_corrections WHERE tenant_id = :t", t=tenant)
        )
        assert sorted(f for (f,) in kept) == sorted([long_path, short_path])
        assert asyncio.run(_query(database_url, "SELECT version_num FROM alembic_version_documents"))[0][0] == REVISION

        asyncio.run(_query(database_url, "DELETE FROM extraction_corrections WHERE field = :f", f=long_path))
        assert asyncio.run(_run(database_url, script)) is None
        assert asyncio.run(_query(database_url, WIDTH))[0][0] == 128
        kept = asyncio.run(
            _query(database_url, "SELECT field FROM extraction_corrections WHERE tenant_id = :t", t=tenant)
        )
        assert [f for (f,) in kept] == [short_path]
    finally:
        # The shared test database goes back to head, with the test's rows removed.
        command.upgrade(_config(), "head")
        asyncio.run(_query(database_url, "DELETE FROM extraction_corrections WHERE tenant_id = :t", t=tenant))
