"""A chat's search row written twice at once, on PostgreSQL and SQL Server: creating a chat and loading the chat list
both write it, neither sees the other's row, and the second insert fails on the chat's key."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.chat_search import chat_search, index_thread
from ops_agents.store.tenancy import tenant_scope, tenant_tx
from ops_service_kit.http import Json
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


async def test_a_second_writer_of_a_chats_search_row_updates_it(engine: AsyncEngine) -> None:
    def row(thread_id: str, title: str) -> Json:
        texts = {"title": title, "agent_name": "Helper", "preview": "", "questions": ""}
        return {"thread_id": thread_id, "team_id": "team_ops", "updated_at": now_iso(), **texts}

    thread_id = f"th_{uuid4().hex[:12]}"
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        async with tenant_tx(engine) as c:
            await c.execute(chat_search.insert().values(**row(thread_id, "from the list")))
            second = asyncio.create_task(index_thread(engine, row(thread_id, "from the new chat")))
            # Long enough for the second writer to reach the key the open transaction holds.
            await asyncio.sleep(0.5)
        await asyncio.wait_for(second, 10)
        async with tenant_tx(engine) as c:
            titles = (
                await c.execute(sa.select(chat_search.c.title).where(chat_search.c.thread_id == thread_id))
            ).scalars()
            assert list(titles) == ["from the new chat"]
