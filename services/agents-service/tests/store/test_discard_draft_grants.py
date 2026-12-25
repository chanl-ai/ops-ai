"""Discarding an agent's draft under the service's own database role, by failure mode: the role holding no DELETE on
`eval_runs`, so a discard of a draft that has runs (or none) is refused by the database and answers 500; a discard that
removes the live version's runs with the draft's; and the same role deleting another team's runs. Runs on PostgreSQL
as the tenant role the requests use, and on SQL Server as its runtime login."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.evals import EvalStore, eval_runs
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

ROOT = Path(__file__).resolve().parents[2]
TEAM, OTHER_TEAM = "team_cards", "team_lending"
SPEC: dict[str, Any] = {"name": "Card desk", "role": "r", "model": "m"}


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


def _run(agent_id: str, version: int) -> dict[str, Any]:
    return {
        "id": new_id("evr"),
        "team_id": TEAM,
        "kind": "agent",
        "asset_id": agent_id,
        "version": version,
        "live_version": None,
        "trigger": "manual",
        "passed": 1,
        "total": 1,
        "live_passed": None,
        "regressions": 0,
        "duration_ms": 5,
        "cost_usd": 0.0,
        "results": [],
        "started_by": "maya@x.example",
        "ran_at": now_iso(),
    }


async def _live_with_draft(agents: AgentRegistry) -> str:
    """A published agent (version 1 live) with a draft (version 2) opened over it."""
    name = f"Card desk {uuid4().hex[:8]}"
    agent_id = await agents.create({**SPEC, "name": name}, by="maya@x.example", team_id=TEAM, published=True)
    assert await agents.save(agent_id, {**SPEC, "name": name, "role": "changed"}, by="maya@x.example") == 2
    return agent_id


async def test_discarding_a_draft_with_eval_runs_removes_its_runs_and_keeps_the_live_versions(
    engine: AsyncEngine,
) -> None:
    agents, evals = AgentRegistry(engine), EvalStore(engine)
    with isolation.scope(f"t_{uuid4().hex[:10]}", TEAM):
        agent_id = await _live_with_draft(agents)
        live_run, draft_run = _run(agent_id, 1), _run(agent_id, 2)
        await evals.add_run(live_run)
        await evals.add_run(draft_run)
        assert await agents.discard_draft(agent_id, by="maya@x.example") == 1
        assert await evals.run(draft_run["id"]) is None, "the discarded draft's run is gone"
        assert (await evals.run(live_run["id"]) or {}).get("id") == live_run["id"], "the live version's run stays"


async def test_discarding_a_draft_with_no_eval_runs_succeeds(engine: AsyncEngine) -> None:
    agents = AgentRegistry(engine)
    with isolation.scope(f"t_{uuid4().hex[:10]}", TEAM):
        agent_id = await _live_with_draft(agents)
        assert await agents.discard_draft(agent_id, by="maya@x.example") == 1


async def test_the_role_deletes_no_eval_run_of_another_team(engine: AsyncEngine) -> None:
    tenant = f"t_{uuid4().hex[:10]}"
    agents, evals = AgentRegistry(engine), EvalStore(engine)
    with isolation.scope(tenant, TEAM):
        agent_id = await _live_with_draft(agents)
        theirs = _run(agent_id, 2)
        await evals.add_run(theirs)
    with isolation.scope(tenant, OTHER_TEAM):
        # No team in the WHERE clause, so only the database's own team policy can keep the row.
        async with agents.tx() as c:
            done = await c.execute(sa.delete(eval_runs).where(eval_runs.c.asset_id == agent_id))
        assert done.rowcount == 0, "another team's run was deleted"
    with isolation.scope(tenant, TEAM):
        assert (await evals.run(theirs["id"]) or {}).get("id") == theirs["id"]
