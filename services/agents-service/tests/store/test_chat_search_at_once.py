"""A chat's search row written twice at once, on PostgreSQL and SQL Server: creating a chat and loading the chat list
both write it, neither sees the other's row, and the second insert fails on the chat's key."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ops_agents.store.chat_search import chat_search, index_thread
from ops_agents.store.tenancy import tenant_scope, tenant_tx
from ops_service_kit.ids import now_iso
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield Settings().database_url
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as u:
        if u is None:
            pytest.skip(NO_SQL_SERVER)
        yield u


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


@pytest.fixture
def both_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Holds each of the first two deletes of a search row until both have run, so neither writer sees the other's
    row before it inserts. Without this the second delete waits for the first writer on SQL Server, and no insert
    fails there."""
    gate = asyncio.Barrier(2)
    execute = AsyncConnection.execute
    held = 0

    async def delete_then_wait(self: AsyncConnection, statement: Any, *args: Any, **kw: Any) -> Any:
        nonlocal held
        done = await execute(self, statement, *args, **kw)
        if isinstance(statement, sa.Delete) and statement.table is chat_search:
            held += 1
            if held <= 2:
                await asyncio.wait_for(gate.wait(), 10)
        return done

    monkeypatch.setattr(AsyncConnection, "execute", delete_then_wait)


async def test_two_writers_of_a_chats_search_row_leave_the_later_ones(engine: AsyncEngine, both_deleted: None) -> None:
    thread_id = f"th_{uuid4().hex[:12]}"
    finished: list[str] = []

    async def write(title: str) -> None:
        texts = {"title": title, "agent_name": "Helper", "preview": "", "questions": ""}
        await index_thread(engine, {"thread_id": thread_id, "team_id": "team_ops", "updated_at": now_iso(), **texts})
        finished.append(title)

    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        await asyncio.wait_for(asyncio.gather(write("from the list"), write("from the new chat")), 30)
        async with tenant_tx(engine) as c:
            q = sa.select(chat_search.c.title).where(chat_search.c.thread_id == thread_id)
            assert list((await c.execute(q)).scalars()) == [finished[-1]]
