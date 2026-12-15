"""First reads of a team's task types or case types at once, on PostgreSQL: the API and the worker both seed a team on
its first read, both find none, and the second insert of each seed fails on the type key."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api.case_type_seeds import seeded_case_types
from ops_agents.api.case_type_seeds import seeds as case_seeds
from ops_agents.api.task_type_seeds import seeded_store
from ops_agents.store import typed_records
from ops_agents.store.tenancy import tenant_scope
from ops_agents.store.typed_records import VersionedRecords
from ops_agents.task_types import seeds as task_seeds
from ops_service_kit.http import Json

TEAM = "team_ops"


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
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


@pytest.mark.parametrize(
    ("first_read", "seeds"),
    [(seeded_store, task_seeds), (seeded_case_types, case_seeds)],
    ids=["task_types", "case_types"],
)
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
