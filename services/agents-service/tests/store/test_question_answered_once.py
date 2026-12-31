"""The database refuses a second run that answers one "which one?" question, on PostgreSQL and SQL Server: the run that
takes the thread next reads the recorded answer. A retry of the answering run is not a second answer, and an answer
whose message was since replaced no longer counts."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.events import EventLog
from ops_agents.store.graphs import GraphStore, QuestionTaken
from ops_agents.store.leases import Leases
from ops_agents.store.tenancy import tenant_scope
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings
from ops_store import isolation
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


async def test_a_second_answer_is_refused_by_the_run_it_would_start(engine: AsyncEngine) -> None:
    tenant, thread = f"t{uuid4().hex[:12]}", new_id("thr")
    with tenant_scope(tenant), isolation.scope(tenant, "team_a"):
        store, leases = GraphStore(engine), Leases(engine, "test", 30)
        await store.create_thread(thread, "g", {}, "team_a", now_iso())

        async def answer(kind: str, message: str) -> str:
            run = new_id("run")
            generation = await leases.acquire(thread, run)
            said = {"input": {"answered": {"questionId": "q_one"}, "user_message_id": message}}
            try:
                await store.start_run(run, thread, kind, now_iso(), said, generation=generation)
            finally:
                await leases.release(thread, run)
            return run

        first = await answer("input", "m1")
        with pytest.raises(QuestionTaken):
            await answer("input", "m2")
        await answer("retry", "m1")
        await EventLog(engine).append(
            thread_id=thread,
            team_id="team_a",
            run_id=None,
            type_="superseded",
            data={"messageIds": ["m1"], "byRun": first},
        )
        await answer("input", "m3")
