"""A run that reaches its End, through the worker on PostgreSQL and SQL Server, by failure mode: the run is marked
failed though every step passed; and it is marked done while a run it started still waits on a person."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import parse
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.store.tables import engine_runs
from ops_service_kit.ids import new_id
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.engine.test_worker import CountingTools, drain, worker
from tests.run_rows import write_run

FLOW = parse(
    {
        "schemaVersion": 2,
        "id": "straight_through",
        "nodes": [
            {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
            {"id": "end", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "done"}},
        ],
        "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "end", "port": "in"}}],
    }
)


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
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


@pytest.mark.parametrize(
    ("child", "ends"), [(None, "succeeded"), ("waiting", "waiting")], ids=["alone", "with-a-child"]
)
async def test_a_run_that_reaches_its_end_takes_the_status_its_child_runs_leave_it(
    engine: AsyncEngine, child: str | None, ends: str
) -> None:
    tx, run_id = EngineTransactions(engine), new_id("wfrun")
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        version, _ = await DefinitionStore(tx).publish(
            FLOW.id, name="Straight", definition=FLOW.wire(), digest=FLOW.digest(), now="now", by="a@x", stage="live"
        )
        row: dict[str, Any] = {"id": run_id, "team_id": "team_a", "workflow_id": FLOW.id, "version": version}
        row |= {"digest": FLOW.digest(), "run_key": run_id, "mode": "live", "input": {}, "created_by": "a@x"}
        await write_run(tx, row)
        if child:
            started = row | {"id": new_id("wfrun"), "run_key": f"{run_id}:0", "created_by": f"run:{run_id}"}
            started |= {"tenant_id": tx.tenant(), "status": child, "created_at": "now", "updated_at": "now"}
            async with tx.tenant_tx() as c:
                await c.execute(engine_runs.insert().values(**started))
        await drain(worker(engine, CountingTools(), InMemorySaver()))
        run = await RunStore(tx).get(run_id) or {}
    assert (run["status"], run["outcome"]) == (ends, "done"), run
