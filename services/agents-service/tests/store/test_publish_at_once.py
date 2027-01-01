"""A publish at the same moment as another write to the same workflow, by failure mode.

Two first publishes of one workflow id: the second request's version committed between two of the first request's
reads, so the first misses the match it looked for, sees a version already stored, and stores the same content again
as the next version. The other publish is committed after each statement of the first in turn, on its own connection,
so the test names no step of the publish: wherever the other commit lands, the same content is one version both callers
get, and different content is the next version.

A publish of a new version beside an approval, an archive or a delete of the same workflow: each side holding one
version's row and waiting for the other's, so the database ends one of them as a deadlock. The publish is started
first and the other write is started only once the publish holds its place: waiting on a row the test holds, or held
open before its commit with whatever lock it took. The database is asked who waits, the test fails when the two never
meet, and both must finish."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Literal
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.util import await_only

from ops_agents.store.agent_registry import digest_of
from ops_agents.store.engine import EngineTransactions
from ops_engine.store import DefinitionStore
from ops_engine.store.tables import engine_definitions
from ops_store import isolation
from ops_store.dialect import locked

from .test_stale_saves import (
    Held,
    url,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)

TEAM = "team_cards"
# More statements than a publish runs: the gaps are tried until one is past its last statement.
MOST_GAPS = 20
# How long a started writer is given to finish or to start waiting on a lock, and both writers to finish once the
# held row is let go. A writer that does neither in time is carried on with, so the test ends either way.
QUEUED_S = 5
DONE_S = 30
# A row rewritten this many times in one transaction has used up its page and every freed slot before its neighbour.
MOST_REWRITES = 500
# The sessions of this database now waiting on a lock another session holds.
WAITING = {
    "postgresql": "select count(*) from pg_stat_activity "
    "where datname = current_database() and wait_event_type = 'Lock'",
    "mssql": "select count(*) from sys.dm_exec_requests where blocking_session_id <> 0 and database_id = db_id()",
}


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:  # noqa: F811
    e = create_async_engine(url)
    yield e
    await e.dispose()


@pytest.fixture
async def table_order(url: str) -> AsyncIterator[AsyncEngine]:  # noqa: F811
    """An engine whose PostgreSQL sessions read rows in the order the table holds them, the plan PostgreSQL picks for
    itself when it expects that to be cheaper than the index. SQL Server is left to its own plan."""
    e = create_async_engine(url)

    def no_index(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        for setting in ("enable_indexscan", "enable_indexonlyscan", "enable_bitmapscan"):
            cursor.execute(f"set {setting} = off")
        cursor.close()
        # Committed, or the settings go when the connection's first transaction is rolled back.
        dbapi_connection.commit()

    if e.dialect.name == "postgresql":
        event.listen(e.sync_engine, "connect", no_index)
    yield e
    await e.dispose()


def _definition(workflow_id: str, name: str) -> dict[str, Any]:
    return {"schemaVersion": 2, "id": workflow_id, "name": name, "nodes": [], "connections": {}}


async def _raced(engine: AsyncEngine, gap: int, *, same: bool) -> tuple[bool, list[int], list[int]]:
    """One first publish of a new workflow id, with another request's publish (the same content, or different)
    committed right after the first one's `gap`th statement on the versions table. Returns whether the first publish
    ran that many statements, the version each caller got, and the versions stored. When the first publish holds a
    lock the other waits on, the other cannot commit in that gap: it is left waiting, never cancelled (a cancelled call
    runs on in its thread on SQL Server), and finishes once the first is done."""
    store = DefinitionStore(EngineTransactions(engine))
    wid = f"card_disputes_{uuid4().hex[:8]}"
    mine = _definition(wid, "Card disputes")
    theirs = mine if same else _definition(wid, "Card disputes, reworded")
    seen = {"statements": 0, "watching": True, "reached": False}
    got: list[int] = []
    started: list[asyncio.Task[None]] = []

    async def other() -> None:
        version, _ = await store.publish(
            wid, name=theirs["name"], definition=theirs, digest=digest_of(theirs), now="n", by="omar", team=TEAM
        )
        got.append(version)

    def between(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not seen["watching"] or engine_definitions.name not in statement:
            return
        seen["statements"] += 1
        if seen["statements"] == gap:
            seen["watching"], seen["reached"] = False, True
            started.append(asyncio.get_running_loop().create_task(other()))
            await_only(_settled(engine, *started))

    event.listen(engine.sync_engine, "after_cursor_execute", between)
    try:
        with isolation.scope(f"t_{uuid4().hex[:10]}", TEAM):
            first, _ = await store.publish(
                wid, name=mine["name"], definition=mine, digest=digest_of(mine), now="n", by="maya", team=TEAM
            )
            seen["watching"] = False
            await asyncio.wait_for(started[0] if started else other(), DONE_S)
            stored = sorted(v.version for v in await store.versions(wid))
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", between)
    return bool(seen["reached"]), [first, *got], stored


async def test_a_first_publish_another_request_commits_into_stores_the_same_content_once(engine: AsyncEngine) -> None:
    same: dict[int, tuple[list[int], list[int]]] = {}
    different: dict[int, tuple[list[int], list[int]]] = {}
    for gap in range(1, MOST_GAPS):
        reached, got, stored = await _raced(engine, gap, same=True)
        if not reached:
            break
        same[gap] = (got, stored)
        _, got, stored = await _raced(engine, gap, same=False)
        different[gap] = (sorted(got), stored)
    assert same, "the publish ran no statement on the versions table, so no gap was tried"
    # By gap: the version each caller got, then the versions stored.
    assert different == dict.fromkeys(different, ([1, 2], [1, 2]))
    assert same == dict.fromkeys(same, ([1, 1], [1]))


async def _settled(engine: AsyncEngine, *writers: asyncio.Task[Any]) -> None:
    """Returns once each writer is done or waiting on a lock, by the database's own count of waiting sessions, or
    after QUEUED_S."""
    for _ in range(QUEUED_S * 50):
        if await _waiting(engine) >= sum(not w.done() for w in writers):
            return
        await asyncio.sleep(0.02)


async def _waiting(engine: AsyncEngine) -> int:
    """One look on a connection of its own: PostgreSQL keeps a transaction's first reading of pg_stat_activity, so a
    second look in the same one never sees a session that started waiting after it."""
    async with engine.connect() as c:
        return int((await c.execute(sa.text(WAITING[engine.dialect.name]))).scalar() or 0)


async def _queued(engine: AsyncEngine, at_least: int, *, or_set: asyncio.Event | None = None) -> bool:
    """Whether, within QUEUED_S, the database reports that many sessions waiting on a lock (a row's or a workflow's),
    or `or_set` is set."""
    for _ in range(QUEUED_S * 50):
        if (or_set is not None and or_set.is_set()) or await _waiting(engine) >= at_least:
            return True
        await asyncio.sleep(0.02)
    return False


Writer = Literal["approve", "archive", "delete"]


@pytest.mark.parametrize("writer", ["approve", "archive", "delete"])
async def test_a_publish_beside_another_write_to_the_same_versions_ends_neither_as_a_deadlock(
    table_order: AsyncEngine, writer: Writer
) -> None:
    engine = table_order
    store = DefinitionStore(EngineTransactions(engine))
    t = engine_definitions
    wid = f"loan_intake_{uuid4().hex[:8]}"

    at_commit, commit = asyncio.Event(), asyncio.Event()

    async def publish(name: str, through: DefinitionStore = store) -> int:
        d = _definition(wid, name)
        version, _ = await through.publish(
            wid, name=name, definition=d, digest=digest_of(d), now="n", by="maya", team=TEAM
        )
        return version

    async def other() -> Any:
        if writer == "approve":
            return await store.go_live(wid, 2)
        if writer == "archive":
            return await store.set_archived(wid, True, by="omar", now="n", team=TEAM)
        return await store.delete_draft(wid, team=TEAM)

    with isolation.scope(f"t_{uuid4().hex[:10]}", TEAM):
        assert [await publish("Loan intake"), await publish("Loan intake, reworded")] == [1, 2]
        await store.go_live(wid, 1)
        if engine.dialect.name == "postgresql":
            # Version 1 is rewritten until the table holds its row after version 2's: a write that takes the rows as
            # the table holds them then takes version 2 first, and a publish takes version 1 first. In one transaction:
            # once committed, a rewrite's old copy is freed and the row can stay on its page, before version 2's.
            mine = t.c.workflow_id == wid
            async with store.tx.tenant_tx() as c:
                for _ in range(MOST_REWRITES):
                    held = (await c.execute(sa.select(t.c.version).where(mine).order_by(sa.text("ctid")))).scalars()
                    if list(held) == [2, 1]:
                        break
                    await c.execute(t.update().where(mine, t.c.version == 1).values(name=t.c.name))
                else:
                    pytest.fail("version 1's row was never stored after version 2's, so the writers could not cross")
        # The pool's connections are opened first, so neither writer is still connecting when it should be waiting.
        opened = [await engine.connect() for _ in range(4)]
        for connection in opened:
            await connection.close()
        async with store.tx.tenant_tx() as c:
            # The whole row: SQL Server can answer a key column from an index and lock only that entry.
            await c.execute(locked(sa.select(t).where(t.c.workflow_id == wid, t.c.version == 1), t))
            # A publish that locks the versions' rows waits here on version 1. One that locks the workflow instead
            # runs to its end and is held there, before its commit, still holding that lock.
            held_open = DefinitionStore(Held(engine, at_commit, commit))
            publishing = asyncio.create_task(publish("Loan intake, third wording", held_open))
            assert await _queued(engine, 1, or_set=at_commit), "the publish neither waited nor reached its commit"
            waiting = 0 if at_commit.is_set() else 1
            # The other write then waits too: on version 1 holding what it took on the way, or on the publish's lock.
            writing = asyncio.create_task(other())
            assert await _queued(engine, waiting + 1), "the other write waited on nothing, so the two never met"
        commit.set()
        done = await asyncio.wait_for(asyncio.gather(publishing, writing, return_exceptions=True), DONE_S)
        failed = [f"{type(r).__name__}: {str(r).splitlines()[0][:160]}" for r in done if isinstance(r, BaseException)]
        assert failed == [], failed
        published, wrote = done
        stored = sorted(v.version for v in await store.versions(wid))
        if writer == "delete":
            # Whichever went first, the delete leaves nothing of the two versions it was asked to remove: every
            # version gone, or only what the publish stored afterwards as a new workflow's first.
            assert (wrote, published, stored) in (("deleted", 3, []), ("deleted", 1, [1])), (wrote, published, stored)
            return
        assert (published, stored) == (3, [1, 2, 3])
        first, second = await store.row(wid, 1), await store.row(wid, 2)
        assert first is not None and second is not None
        if writer == "approve":
            assert (wrote, first.stage, second.stage) == (1, "superseded", "live")
        else:
            assert (first.archived_at, second.archived_at) == ("n", "n")
