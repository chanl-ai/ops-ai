"""A run's database connection is lost in the middle of a step's own statement, by failure mode: the run ends as failed
although the database is back at once or a moment later, and nothing of the step had run; and a write that reached its
system but could not be recorded ends the run as failed, or is sent again."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_agents.api.engine_host import RunEvents, RunReviews, ThreadLeases
from ops_agents.api.worker import engine_pass, enter_run
from ops_agents.graphs.checkpointer import open_checkpointer
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.leases import Leases
from ops_engine import default_registry
from ops_engine.ports import Access, EnginePorts, ToolResult
from ops_engine.worker import Worker, WorkerHost
from ops_store.database import open_database
from ops_store.testing import lock_awaited
from tests.engine.answer_flows import run_of, waits_at
from tests.engine.test_database_outage import Link, direct, link, until
from tests.engine.test_worker import CountingTools, start

__all__ = ["direct", "link"]

HOLD_STEPS = sa.text("lock table engine_steps in access exclusive mode")


@asynccontextmanager
async def working(link: Link, tools: CountingTools) -> AsyncGenerator[asyncio.Task[None]]:
    """A worker that reaches its database through `link`, taking runs until the block ends."""
    db, stop, owner = open_database(link.url), asyncio.Event(), f"test-{uuid4().hex[:6]}"
    async with open_checkpointer(link.url) as saver:
        host = WorkerHost(
            tx=EngineTransactions(db),
            registry=default_registry(),
            ports=EnginePorts(tools=tools, reviews=RunReviews()),
            leases=ThreadLeases(Leases(db, owner=owner, ttl=2.0)),
            events=RunEvents(EventLog(db)),
            checkpointer=saver,
            run_scope=engine_pass,
            owner=owner,
            enter_run=enter_run,
        )
        loop = asyncio.create_task(Worker(host).run_forever(stop, 0.2))
        try:
            yield loop
        finally:
            stop.set()
            await asyncio.wait_for(loop, 20)
            await db.dispose()


async def settled(direct: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    async def at_rest() -> bool:
        return (await run_of(direct, tenant, run_id)).get("status") in ("succeeded", "failed", "stuck", "waiting")

    await until("the run ends or waits", at_rest, within=60)
    return await run_of(direct, tenant, run_id)


@pytest.mark.parametrize("away_s", [0.0, 2.0])
async def test_a_run_goes_on_after_its_connection_is_lost_in_a_steps_statement(
    link: Link, direct: AsyncEngine, away_s: float
) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await start(direct, tenant, {"customerId": "C-2", "amount": 5})
    async with direct.connect() as held:
        await held.execute(HOLD_STEPS)
        async with working(link, CountingTools()) as loop:
            await lock_awaited(direct, "engine_steps", by=loop)
            link.cut()
            await asyncio.sleep(away_s)
            await link.mend()
            await held.rollback()
            run = await settled(direct, tenant, run_id)
    assert run["status"] == "succeeded", (run["status"], run["error"], run["failure"])


class HeldAfterTheWrite(CountingTools):
    """A write that reaches its system, after which `held` keeps the step from being recorded. The gateway keeps its
    own record of the write, as tools-service does."""

    def __init__(self, held: AsyncConnection) -> None:
        super().__init__()
        self.held, self.written = held, asyncio.Event()

    async def access(self, operation: str) -> Access:
        return "write"

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        result = await super().call(operation, input, key, generation, token)
        if not self.written.is_set():
            await self.held.execute(HOLD_STEPS)
            self.written.set()
        return result

    async def find(self, key: str, operation: str) -> ToolResult | None:
        return ToolResult(True, {"id": "C-1"}) if key in self.calls else None


async def test_a_write_whose_record_was_cut_off_is_sent_once_and_the_run_goes_on(
    link: Link, direct: AsyncEngine
) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await start(direct, tenant, {"customerId": "C-1", "amount": 250})
    async with direct.connect() as held:
        tools = HeldAfterTheWrite(held)
        async with working(link, tools) as loop:
            await asyncio.wait_for(tools.written.wait(), 20)
            await lock_awaited(direct, "engine_steps", by=loop)
            link.cut()
            await link.mend()
            await held.rollback()
            run = await settled(direct, tenant, run_id)
    assert (tools.calls, waits_at(run)) == ([f"{run_id}:lookup:1:1"], ("waiting", "review")), run["failure"]
