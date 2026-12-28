"""First reads of a team's task types or case types at once, on PostgreSQL and SQL Server: the API and the worker both
seed a team on its first read, both find none, and the second insert of each seed fails on the type key. A request
that seeds a team commits only when it ends, or rolls back, while other requests already read the types."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api.case_type_seeds import seeded_case_types
from ops_agents.api.case_type_seeds import seeds as case_seeds
from ops_agents.api.task_type_seeds import seeded_store
from ops_agents.store import typed_records
from ops_agents.store.tenancy import tenant_scope
from ops_agents.store.typed_records import VersionedRecords
from ops_agents.task_types import seeds as task_seeds
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

ROOT = Path(__file__).resolve().parents[2]
TEAM = "team_ops"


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
def both_read_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Holds each of the first two reads of a team's seeds until both have read, so both find none to start from."""
    gate = asyncio.Barrier(2)
    read = typed_records.read_rows
    held = 0

    async def read_then_wait(*args: Any, **kw: Any) -> Any:
        nonlocal held
        rows = await read(*args, **kw)
        held += 1
        if held <= 2:
            await asyncio.wait_for(gate.wait(), 10)
        return rows

    monkeypatch.setattr(typed_records, "read_rows", read_then_wait)


both_kinds = pytest.mark.parametrize(
    ("first_read", "seeds"),
    [(seeded_store, task_seeds), (seeded_case_types, case_seeds)],
    ids=["task_types", "case_types"],
)


@both_kinds
async def test_first_reads_at_once_seed_each_type_once(
    engine: AsyncEngine,
    both_read_none: None,
    first_read: Callable[[AsyncEngine, str], Awaitable[VersionedRecords]],
    seeds: Callable[[], list[Json]],
) -> None:
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        store, _ = await asyncio.gather(first_read(engine, TEAM), first_read(engine, TEAM))
        wanted = {str(s["id"]): int(str(s["version"])) for s in seeds()}
        assert {r.id for r in await store.rows()} == set(wanted)
        for type_id, version in wanted.items():
            detail = await store.get(type_id)
            assert (detail.published_version, [v.version for v in detail.versions]) == (version, [version]), type_id


@both_kinds
async def test_types_seeded_by_a_request_are_there_for_others_before_it_ends_and_if_it_fails(
    engine: AsyncEngine,
    first_read: Callable[[AsyncEngine, str], Awaitable[VersionedRecords]],
    seeds: Callable[[], list[Json]],
) -> None:
    async def another_request() -> set[str]:
        async with isolation.request_transaction():
            return {r.id for r in await (await first_read(engine, TEAM)).rows()}

    wanted = {str(s["id"]) for s in seeds()}
    during: set[str] = set()
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        with pytest.raises(RuntimeError, match="the first request fails"):
            async with isolation.request_transaction():
                await first_read(engine, TEAM)
                during = await asyncio.wait_for(asyncio.create_task(another_request()), 10)
                raise RuntimeError("the first request fails")
        after = await another_request()
    assert (during, after) == (wanted, wanted)
