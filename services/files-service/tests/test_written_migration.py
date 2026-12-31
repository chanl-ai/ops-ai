# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The revision that keeps written items as rows lands whole or not at all, and going back leaves nothing older code
would hand to a whole team. Each test runs in a database of its own, made and dropped here. Synchronous: Alembic's
environment runs its own event loop."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine

from ops_files.store.files import (
    file_blobs,
    file_legal_holds,
    file_references,
    file_versions,
    files,
    written_threads,
)
from ops_service_kit.settings import migrating
from ops_store.testing import NO_SQL_SERVER, _empty_beside, sql_server_schema  # pyright: ignore[reportPrivateUsage]

CFG = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
BEFORE = "20261126_0900_watch_event_links"
NEW = {
    "written_items", "written_units", "written_versions", "written_saves", "written_threads", "written_made",
    "written_brands", "written_templates",
}  # fmt: skip
T0 = datetime(2026, 1, 1, tzinfo=UTC)
PURPOSES = ("written_document", "written_picture", "written_export")


@contextmanager
def _scratch(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Generator[str]:
    """A database of this test's own at the chain's head."""
    if database_url.startswith("mssql"):
        server, password = os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")
        with sql_server_schema("files", server, password) as url:
            if url is None:
                pytest.skip(NO_SQL_SERVER)
            monkeypatch.setenv("OPS_DATABASE_URL", url)
            yield url
        return
    with _empty_beside(database_url) as url, migrating(url):
        command.upgrade(CFG, "head")
        yield url


def _see_all(c: sa.Connection) -> None:
    """SQL Server's policies hold every login, so a read or a seed of the rows says whose they are."""
    if c.dialect.name == "mssql":
        keys = "EXEC sp_set_session_context 'tenant_id', 't_1'; EXEC sp_set_session_context 'scope', 'tenant';"
        c.execute(sa.text(keys))


def _on(url: str, work: Any) -> Any:
    async def go() -> Any:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as c:
                return await c.run_sync(work)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _shape(url: str) -> dict[str, Any]:
    """The revision, the tables, the columns of `files` and what guards the rows."""

    def look(c: sa.Connection) -> dict[str, Any]:
        seen = sa.inspect(c)
        guards = (
            "SELECT tablename, policyname FROM pg_policies UNION ALL "
            "SELECT relname, CAST(relforcerowsecurity AS text) FROM pg_class WHERE relkind = 'r' "
            "AND relnamespace = 'public'::regnamespace"
            if c.dialect.name == "postgresql"
            else "SELECT p.name, CONCAT(OBJECT_NAME(q.target_object_id), ':', p.is_enabled), "
            "q.predicate_definition, q.operation_desc "
            "FROM sys.security_policies p JOIN sys.security_predicates q ON q.object_id = p.object_id"
        )
        return {
            "revision": c.execute(sa.text("SELECT version_num FROM alembic_version_files")).scalar_one(),
            "tables": set(seen.get_table_names()),
            "files": {col["name"] for col in seen.get_columns("files")},
            "guards": sorted(tuple(map(str, row)) for row in c.execute(sa.text(guards))),
        }

    return _on(url, look)


def test_the_revision_lands_whole_or_not_at_all(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with _scratch(database_url, monkeypatch) as url:
        command.downgrade(CFG, BEFORE)

        def old(c: sa.Connection) -> None:
            _see_all(c)
            for statement in _file("kept", "team_a", "general"):
                c.execute(statement)

        _on(url, old)
        before = _shape(url)

        def fail(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            # The version's stamp is the last statement of the upgrade.
            if statement.lstrip().startswith("UPDATE alembic_version_files"):
                raise RuntimeError("broken on purpose")

        event.listen(sa.engine.Engine, "before_cursor_execute", fail)
        try:
            with pytest.raises(Exception, match="broken on purpose"):
                command.upgrade(CFG, "head")
        finally:
            event.remove(sa.engine.Engine, "before_cursor_execute", fail)
        assert _shape(url) == before
        command.upgrade(CFG, "head")
        after = _shape(url)
        assert after["tables"] >= NEW and "maker_id" in after["files"]
        assert _left(url)["files"] == ["kept"]


def _others(shape: dict[str, Any]) -> list[Any]:
    """The policies of the tables the revision before already had."""
    return [g for g in shape["guards"] if not any("written_" in part for part in g)]


def _file(file_id: str, team: str, purpose: str) -> list[Any]:
    common = {"tenant_id": "t_1", "team": team}
    return [
        sa.insert(files).values(
            id=file_id,
            name="a",
            mime="x/y",
            size=1,
            purpose=purpose,
            status="available",
            scan_status="clean",
            sensitivity="internal",
            sensitivity_suggested=False,
            retention_class_id="standard",
            immutable=False,
            storage_backend="rows",
            storage_container="",
            storage_key="",
            declared_size=1,
            uploaded_by="a@x",
            uploaded_at=T0,
            version_count=1,
            source_scope="upload",
            source_key_hash=file_id,
            **common,
        ),
        sa.insert(file_versions).values(
            file_id=file_id,
            version=1,
            digest=file_id,
            size=1,
            storage_key=file_id,
            uploaded_by="a@x",
            uploaded_at=T0,
            current=True,
            scan_status="clean",
            **common,
        ),
        sa.insert(file_blobs).values(digest=file_id, file_id=file_id, **common),
    ]


def _seed(held: str | None) -> list[Any]:
    """In each of two teams a document, a picture, a made file and an ordinary file the document shows, and a released
    hold on the first team's document; `held` names the purpose of the second team's file under an active hold."""
    out: list[Any] = []
    for team in ("team_a", "team_b"):
        for purpose in (*PURPOSES, "general"):
            out += _file(f"{purpose}_{team}", team, purpose)
        out.append(
            sa.insert(file_references).values(
                file_id=f"general_{team}",
                ref_type="written",
                ref_id=f"written_document_{team}",
                tenant_id="t_1",
                team=team,
                owner_service="files",
                name="A document",
                added_at=T0,
            )
        )
    hold = {"tenant_id": "t_1", "placed_by": "a@x", "placed_at": T0, "reason": "a complaint"}
    out.append(
        sa.insert(file_legal_holds).values(
            id="h_0", team="team_a", file_id="written_document_team_a", released_at=T0, released_by="a@x", **hold
        )
    )
    if held:
        out.append(sa.insert(file_legal_holds).values(id="h_1", team="team_b", file_id=f"{held}_team_b", **hold))
    return out


@contextmanager
def _sql_server_migrator(url: str) -> Generator[str]:
    """Every connection made inside the block acts as a user with no login, in the scratch database alone, that is a
    member of db_owner and is held to the row policies.

    What this does not show: a deployment's ops_migrator is a login that owns the database and is dbo in it. A step
    that works only as dbo, or that needs something of the login itself, is not covered."""
    user = f"ops_migrator_{uuid.uuid4().hex[:8]}"

    def make(c: sa.Connection) -> None:
        c.execute(sa.text(f"CREATE USER [{user}] WITHOUT LOGIN"))
        c.execute(sa.text(f"ALTER ROLE db_owner ADD MEMBER [{user}]"))

    def held(c: sa.Connection) -> tuple[Any, ...]:
        c.execute(sa.text(f"EXECUTE AS USER = N'{user}'"))
        seen = c.execute(sa.text("SELECT USER_NAME(), IS_MEMBER('db_owner'), COUNT(*) FROM files")).one()
        c.execute(sa.text("REVERT"))
        return tuple(seen)

    def take(connection: Any, _record: Any) -> None:
        cursor = connection.cursor()
        cursor.execute(f"EXECUTE AS USER = N'{user}'")
        cursor.close()

    _on(url, make)
    # A db_owner, and still shown none of the rows that are there.
    assert _on(url, held) == (user, 1, 0)
    event.listen(sa.pool.Pool, "connect", take)
    try:
        yield user
    finally:
        event.remove(sa.pool.Pool, "connect", take)


@contextmanager
def _owner(url: str, monkeypatch: pytest.MonkeyPatch) -> Generator[str]:
    """Runs migrations as one that may change the tables and is held to their row security, as a deployment's migrator
    is; the suite's own PostgreSQL login would pass it and hide a step that sees no rows."""
    if url.startswith("mssql"):
        with _sql_server_migrator(url) as user:
            yield user
        return
    role = f"ops_migrator_{uuid.uuid4().hex[:8]}"
    parsed = sa.engine.make_url(url)

    def give(to: str) -> None:
        def work(c: sa.Connection) -> None:
            for table in sa.inspect(c).get_table_names():
                c.execute(sa.text(f'ALTER TABLE "{table}" OWNER TO "{to}"'))

        _on(url, work)

    def run(*statements: str) -> None:
        def work(c: sa.Connection) -> None:
            for statement in statements:
                c.execute(sa.text(statement))

        _on(url, work)

    run(
        f"CREATE ROLE {role} LOGIN PASSWORD 'pw' NOBYPASSRLS NOSUPERUSER",
        f"GRANT USAGE, CREATE ON SCHEMA public TO {role}",
    )
    try:
        give(role)
        run(f"GRANT SELECT, INSERT, UPDATE, DELETE ON alembic_version_files TO {role}")
        monkeypatch.setenv(
            "OPS_DATABASE_URL", parsed.set(username=role, password="pw").render_as_string(hide_password=False)
        )
        yield role
    finally:
        monkeypatch.setenv("OPS_DATABASE_URL", url)
        assert parsed.username
        give(parsed.username)
        run(f"DROP OWNED BY {role}", f"DROP ROLE {role}")


def _left(url: str) -> dict[str, list[str]]:
    def look(c: sa.Connection) -> dict[str, list[str]]:
        _see_all(c)
        columns = {"files": "id"} | dict.fromkeys(
            ("file_versions", "file_blobs", "file_references", "file_legal_holds"), "file_id"
        )
        reads = {table: sa.text(f"SELECT {column} FROM {table}") for table, column in columns.items()}  # noqa: S608
        return {table: sorted(str(r[0]) for r in c.execute(read)) for table, read in reads.items()}

    return _on(url, look)


@pytest.mark.parametrize("held", [*PURPOSES, None])
def test_going_back_leaves_no_written_file_unless_one_is_held_and_then_changes_nothing(
    database_url: str, monkeypatch: pytest.MonkeyPatch, held: str | None
) -> None:
    with _scratch(database_url, monkeypatch) as url:
        # The policies before the step's own code has put any back.
        original = _shape(url)
        command.downgrade(CFG, BEFORE)
        earlier = _shape(url)
        command.upgrade(CFG, "head")

        def seed(c: sa.Connection) -> None:
            _see_all(c)
            for statement in _seed(held):
                c.execute(statement)

        _on(url, seed)
        rows, shape = _left(url), _shape(url)
        assert len(rows["files"]) == 8, rows
        logins: set[str | None] = set()

        def seen(connection: sa.Connection, *_rest: Any) -> None:
            if connection.dialect.name != "mssql":
                logins.add(connection.engine.url.username)
                return
            # Asked of the database, on the statement's own connection.
            cursor = connection.connection.cursor()
            cursor.execute("SELECT USER_NAME()")
            row = cursor.fetchone()
            cursor.close()
            assert row is not None
            logins.add(str(row[0]))

        with _owner(url, monkeypatch) as login:
            event.listen(sa.engine.Engine, "before_cursor_execute", seen)
            try:
                if held:
                    with pytest.raises(Exception, match="under legal hold"):
                        command.downgrade(CFG, BEFORE)
                else:
                    command.downgrade(CFG, BEFORE)
            finally:
                event.remove(sa.engine.Engine, "before_cursor_execute", seen)
        # Every statement of the downgrade ran as the one held to the row policies.
        assert logins == {login}
        after = _shape(url)
        if held:
            assert (_left(url), after) == (rows, shape)
            return
        general = ["general_team_a", "general_team_b"]
        assert _left(url) == {
            "files": general,
            "file_versions": general,
            "file_blobs": general,
            "file_references": [],
            "file_legal_holds": [],
        }
        assert after == earlier
        # The downgrade sets policies aside and puts them back with backfill_ddl(kind="team"). On PostgreSQL it lifts
        # forced row security and `kind` plays no part; on SQL Server `kind` names the policy put back, and "tenant"
        # would open every team's rows to the tenant. "team" is the default, so only another value changes anything.
        assert _others(after) == _others(original)


def test_two_teams_number_one_chat_each_and_going_back_numbers_them_as_one(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key over both teams let one team's row refuse another's save. Going back to it numbers the person's rows in
    one row of numbers, so that step is not stopped by what was saved since."""
    same = {"tenant_id": "t_1", "thread_id": "thr_1", "maker_id": "usr_1", "number": 1}

    def numbers(c: sa.Connection) -> list[tuple[str, int]]:
        _see_all(c)
        read = sa.select(written_threads.c.item_id, written_threads.c.number)
        return sorted((str(a), int(b)) for a, b in c.execute(read))

    def seed(c: sa.Connection) -> None:
        _see_all(c)
        for n, team in enumerate(("team_a", "team_b")):
            row = {**same, "team": team, "item_id": f"fil_{n}", "created_at": T0.replace(day=n + 1)}
            c.execute(sa.insert(written_threads).values(**row))

    with _scratch(database_url, monkeypatch) as url:
        _on(url, seed)
        assert _on(url, numbers) == [("fil_0", 1), ("fil_1", 1)]
        with _owner(url, monkeypatch):
            command.downgrade(CFG, "20261227_0900_written_rows")
        assert _on(url, numbers) == [("fil_0", 1), ("fil_1", 2)]
