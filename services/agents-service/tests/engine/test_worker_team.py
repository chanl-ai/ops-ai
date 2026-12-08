"""A run's tool calls carry its team: the worker's pass sets the run's team, so the service token a tool call
mints (`app.service_token_for`, `current_team()`) names it, as a person's request does. Failure mode: a worker pass
acts for no team, so tools-service cannot tell which team's mailbox a reply may leave from. And a run whose row names
no team acts for every team of its tenant, tool calls included, instead of failing."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.api.worker import enter_run
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import current_team, tenant_scope
from ops_engine.ports import ToolResult
from ops_engine.store import RunStore
from ops_engine.worker import Worker
from tests.engine.test_worker import (  # noqa: F401
    CountingTools,  # pyright: ignore[reportUnusedImport]
    drain,  # pyright: ignore[reportUnusedImport]
    engine,  # pyright: ignore[reportUnusedImport]
    start,  # pyright: ignore[reportUnusedImport]
    worker,  # pyright: ignore[reportUnusedImport]
)


class TeamTools(CountingTools):
    def __init__(self) -> None:
        super().__init__()
        self.teams: list[str | None] = []

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        self.teams.append(current_team())
        return await super().call(operation, input, key, generation, token)


async def test_a_runs_tool_call_acts_in_the_runs_team(engine: AsyncEngine) -> None:  # noqa: F811
    tools = TeamTools()
    w: Worker = worker(engine, tools, InMemorySaver())
    w.host.enter_run = enter_run
    await start(engine, f"t-{uuid4().hex[:8]}", {"customerId": "C-1", "amount": 250})
    await drain(w)
    assert tools.teams and set(tools.teams) == {"team_a"}


# Strict: it passes, and so fails the run, the moment the worker refuses such a run; the marker goes with that change.
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="a run with no team still acts for every team")
async def test_a_run_with_no_team_fails_before_its_first_tool_call(engine: AsyncEngine) -> None:  # noqa: F811
    tools, tenant = TeamTools(), f"t-{uuid4().hex[:8]}"
    w: Worker = worker(engine, tools, InMemorySaver())
    run_id = await start(engine, tenant, {"customerId": "C-1", "amount": 250}, team="")
    await drain(w)
    with tenant_scope(tenant):
        run = await RunStore(EngineTransactions(engine)).get(run_id) or {}
    failure: dict[str, Any] = run.get("failure") or {}
    assert run.get("status") == "failed", run.get("status")
    assert failure.get("code") == "team_required", failure
    assert tools.teams == [], "a run with no team made a tool call"
