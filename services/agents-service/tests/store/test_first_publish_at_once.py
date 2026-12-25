"""Two first publishes of one workflow id, by failure mode: the second request's version committed between two of the
first request's reads, so the first misses the match it looked for, sees a version already stored, and stores the same
content again as the next version. The other publish is committed after each statement of the first in turn, on its
own connection, so the test names no step of the publish: wherever the other commit lands, the same content is one
version both callers get, and different content is the next version."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.util import await_only

from ops_agents.store.agent_registry import digest_of
from ops_agents.store.engine import EngineTransactions
from ops_engine.store import DefinitionStore
from ops_engine.store.tables import engine_definitions
from ops_store import isolation

TEAM = "team_cards"
# More statements than a publish runs: the gaps are tried until one is past its last statement.
MOST_GAPS = 20
# How long the other publish may wait on the first one's lock before it is taken to be shut out of that gap.
LOCKED_OUT_S = 3


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


def _definition(workflow_id: str, name: str) -> dict[str, Any]:
    return {"schemaVersion": 2, "id": workflow_id, "name": name, "nodes": [], "connections": {}}


async def _raced(engine: AsyncEngine, gap: int, *, same: bool) -> tuple[bool, list[int], list[int]]:
    """One first publish of a new workflow id, with another request's publish (the same content, or different)
    committed right after the first one's `gap`th statement on the versions table. Returns whether the first publish
    ran that many statements, the version each caller got, and the versions stored. When the first publish holds a
    lock the other waits on, the other cannot commit in that gap, so it runs once the first is done."""
    store = DefinitionStore(EngineTransactions(engine))
    wid = f"card_disputes_{uuid4().hex[:8]}"
    mine = _definition(wid, "Card disputes")
    theirs = mine if same else _definition(wid, "Card disputes, reworded")
    seen = {"statements": 0, "watching": True, "reached": False}
    got: list[int] = []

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
            with suppress(TimeoutError):
                await_only(asyncio.wait_for(other(), LOCKED_OUT_S))

    event.listen(engine.sync_engine, "after_cursor_execute", between)
    try:
        with isolation.scope(f"t_{uuid4().hex[:10]}", TEAM):
            first, _ = await store.publish(
                wid, name=mine["name"], definition=mine, digest=digest_of(mine), now="n", by="maya", team=TEAM
            )
            seen["watching"] = False
            if not got:
                await other()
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
