"""The runs a chat started, read from the runs table (`RunStore.of_chat`) on PostgreSQL and SQL Server, by failure
mode: the table has nowhere to keep a run's chat, or no index to find a chat's runs by; a chat's reply is not given a
run that has not ended (queued, waiting or stuck), one that ended since the message before, or one its plan names; it
is given a run that ended before that message, another chat's run, another team's or tenant's, or a run no chat
started, even when that run is named."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.engine import EngineTransactions
from ops_engine.store import RunStore
from ops_engine.store.tables import engine_runs
from ops_store import isolation
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

TEAM, OTHER = "team_ops", "team_lending"
# The message before was sent at SINCE; a run ended before it or after it.
BEFORE, SINCE, AFTER = "2026-11-16T09:00:00.500000Z", "2026-11-16T10:00:00.250Z", "2026-11-16T10:00:01.500000Z"


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


async def test_the_runs_table_keeps_a_runs_chat_and_step_and_finds_a_chats_runs_by_an_index(
    engine: AsyncEngine,
) -> None:
    def read(conn: sa.Connection) -> tuple[dict[str, Any], dict[str, Any]]:
        found = sa.inspect(conn)
        columns = {c["name"]: c for c in found.get_columns("engine_runs")}
        return columns, {str(i["name"]): i for i in found.get_indexes("engine_runs")}

    async with engine.connect() as c:
        columns, indexes = await c.run_sync(read)
    kept = {name: columns[name]["nullable"] for name in ("chat_id", "chat_step") if name in columns}
    # Null on every run no chat started, and on every run from before.
    assert kept == {"chat_id": True, "chat_step": True}, f"engine_runs keeps no chat and step for a run: {kept}"
    index = indexes.get("ix_engine_runs_chat")
    assert index is not None, f"no index finds a chat's runs: {sorted(indexes)}"
    assert index["column_names"] == ["tenant_id", "chat_id"], index


async def run(tx: EngineTransactions, team: str, status: str, chat: str | None, *, ended: str | None = None) -> str:
    """One stored run of `team`, started from `chat` when one is named; its id."""
    run_id = f"wfrun_{uuid4().hex[:12]}"
    row: dict[str, Any] = {
        "id": run_id,
        "tenant_id": tx.tenant(),
        "team_id": team,
        "workflow_id": "report",
        "version": 1,
        "digest": "d",
        "run_key": run_id,
        "mode": "live",
        "status": status,
        "created_by": "a@x.example",
        "created_at": BEFORE,
        "updated_at": ended or BEFORE,
        "finished_at": ended,
        "chat_id": chat,
    }
    async with tx.tenant_tx() as c:
        await c.execute(engine_runs.insert().values(**row))
    return run_id


async def test_a_chat_is_given_its_runs_not_ended_those_ended_since_and_those_named(engine: AsyncEngine) -> None:
    assert "chat_id" in engine_runs.c, "engine_runs has no column for the chat a run was started from"
    tenant, elsewhere, tx = f"t_{uuid4().hex[:10]}", f"t_{uuid4().hex[:10]}", EngineTransactions(engine)
    chat, another = f"th_{uuid4().hex[:8]}", f"th_{uuid4().hex[:8]}"
    with isolation.scope(tenant, TEAM):
        going = [await run(tx, TEAM, status, chat) for status in ("queued", "running", "waiting", "stuck")]
        since = [await run(tx, TEAM, status, chat, ended=AFTER) for status in ("succeeded", "failed", "cancelled")]
        long_ago = await run(tx, TEAM, "succeeded", chat, ended=BEFORE)
        named = await run(tx, TEAM, "failed", chat, ended=BEFORE)
        of_another = await run(tx, TEAM, "queued", another)
        of_no_chat = await run(tx, TEAM, "queued", None)
    with isolation.scope(tenant, OTHER):
        other_team = await run(tx, OTHER, "queued", chat)
    with isolation.scope(elsewhere, TEAM):
        other_tenant = await run(tx, TEAM, "queued", chat)
    with isolation.scope(tenant, TEAM):
        # Not on the store yet: read by name so the missing method fails the test with why, not the type check.
        read = getattr(RunStore(tx), "of_chat", None)
        assert read is not None, "the store reads a chat's runs (RunStore.of_chat)"
        plain = {r.id for r in await read(chat, since=SINCE)}
        with_named = {r.id for r in await read(chat, since=SINCE, ids=[named, of_another, of_no_chat, other_tenant])}
        first_message = {r.id for r in await read(chat)}
        rows = await read(chat, since=SINCE, ids=[named])
    assert plain == {*going, *since}, f"not ended and ended since, of this chat alone: {plain ^ {*going, *since}}"
    assert with_named == {*going, *since, named}, "a named run is given only when it is this chat's"
    assert first_message == set(going), "with no message before, only the runs that have not ended"
    assert not {long_ago, other_team, other_tenant, of_no_chat} & (plain | with_named | first_message)
    assert {(r.chat_id, r.chat_step) for r in rows} == {(chat, None)}, "each run says which chat started it"
