"""Answers to a waiting run, as the tests of kept answers make them: the app beside the worker, small workflows of
named steps, a decision, an answer through a step's link, and a request slow enough for something else to run after
each of its transactions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_agents.api import engine_reviews
from ops_agents.api.auth import Principal
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_resume import resume_link
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import WorkflowDefinition, parse
from ops_engine.store import RunStore
from ops_engine.store.tables import engine_work
from ops_service_kit.errors import Conflict
from tests.engine.test_worker import M

# A day: however slow the machine, a deadline this far off never passes while a test runs.
DAY_H = 24.0


@dataclass(frozen=True)
class Served:
    """The app on the test database: the runtime its routes act with, and a client on it."""

    engine: AsyncEngine
    rt: Runtime
    client: AsyncClient


def graph(wid: str, steps: dict[str, tuple[str, dict[str, Any]]], *wires: tuple[str, str, str]) -> WorkflowDefinition:
    """A workflow of `steps` (id to type and parameters) after its trigger `start`; a wire is (from, port, to)."""
    every = {"start": ("ops.trigger.request", dict[str, Any]()), **steps}
    return parse(
        {
            "schemaVersion": 2,
            "id": wid,
            "nodes": [{"id": i, "type": t, "typeVersion": 1, "parameters": p} for i, (t, p) in every.items()],
            "connections": [
                {"from": {"node": a, "port": port}, "to": {"node": b, "port": "in"}} for a, port, b in wires
            ],
        }
    )


def end(outcome: str, **more: Any) -> tuple[str, dict[str, Any]]:
    return "ops.flow.end", {"outcome": outcome, **more}


async def run_of(engine: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    with tenant_scope(tenant):
        return await RunStore(EngineTransactions(engine)).get(run_id) or {}


def waits_at(run: dict[str, Any]) -> tuple[str, str | None]:
    """The run's status and the step it waits at."""
    waiting: dict[str, Any] = run["waiting"] or {}
    return run["status"], waiting.get("node")


async def decided(
    served: Served, tenant: str, run_id: str, *, by: Principal = M, inputs: dict[str, Any] | None = None
) -> bool:
    """`by` approves the review the run waits at; whether they were told it was taken."""
    with tenant_scope(tenant):
        try:
            await engine_reviews.decide(served.rt, by, run_id, decision="approve", reason=None, inputs=inputs)
        except Conflict:
            return False
    return True


async def answered_by_link(served: Served, tenant: str, run_id: str) -> bool:
    """An outside system answers the step the run waits at; whether it was told the answer was taken."""
    run = await run_of(served.engine, tenant, run_id)
    key = served.rt.settings.session_token_key.get_secret_value()
    link = resume_link(key, tenant=tenant, team=run["team_id"], run_id=run_id, waiting=run["waiting"], seconds=600)
    reply = await served.client.post(
        link["url"], json={"approved": True}, headers={"Authorization": f"Bearer {link['token']}"}
    )
    assert reply.status_code in (202, 409), reply.text
    return reply.status_code == 202


ANSWERS = {"decision": decided, "link": answered_by_link}


@asynccontextmanager
async def in_tenant(engine: AsyncEngine, tenant: str) -> AsyncGenerator[AsyncConnection]:
    """A transaction inside `tenant`: on SQL Server one that names no tenant sees and writes no row."""
    with tenant_scope(tenant):
        async with EngineTransactions(engine).tenant_tx() as c:
            yield c


async def due_now(engine: AsyncEngine, tenant: str, run_id: str, kind: str) -> None:
    """The run's queued work of `kind` falls due, as the clock makes it."""
    w = engine_work
    async with in_tenant(engine, tenant) as c:
        await c.execute(
            w.update().where(w.c.run_id == run_id, w.c.kind == kind, w.c.status == "queued").values(available_at=0)
        )


class WorkerDied(BaseException):
    """The worker's process ends: nothing in the pass catches it, and its claim and its step's row stay as they are."""


async def its_claim_lapses(engine: AsyncEngine, tenant: str, run_id: str) -> None:
    """The claim a dead worker left on the run runs out, so the next worker takes it."""
    w = engine_work
    async with in_tenant(engine, tenant) as c:
        held = await c.execute(
            w.update().where(w.c.run_id == run_id, w.c.status == "claimed").values(lease_expires_at=0)
        )
        assert held.rowcount == 1, "the dead worker holds no claim, so nothing was tested"


_SLOW: ContextVar[bool] = ContextVar("tests_slow_request", default=False)


@contextmanager
def after_each_commit(
    monkeypatch: pytest.MonkeyPatch, then: Callable[[], Coroutine[Any, Any, None]]
) -> Generator[None]:
    """Inside the block, `then` runs to its end after every transaction this task's request ends, before the request
    goes on. It runs in a context of its own, so it has no caller and its own transactions set off nothing."""
    whole = EngineTransactions.tenant_tx

    @asynccontextmanager
    async def tenant_tx(self: EngineTransactions) -> AsyncGenerator[AsyncConnection]:
        async with whole(self) as c:
            yield c
        if _SLOW.get():
            await asyncio.create_task(then(), context=Context())

    with monkeypatch.context() as patched:
        patched.setattr(EngineTransactions, "tenant_tx", tenant_tx)
        slow = _SLOW.set(True)
        try:
            yield
        finally:
            _SLOW.reset(slow)
