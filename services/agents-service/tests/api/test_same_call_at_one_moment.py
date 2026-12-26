"""Two same calls of one workflow at one moment, on PostgreSQL and SQL Server, by failure mode: the second call of a
chat does not wait for the first, finds no run and starts another; two calls no chat made are answered with one run.
One call after another: a skill step's call meets a plain call's open run and the run is not made the step's.
The first call is held inside its transaction, after its check and before its write, so the calls really overlap."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agent_kernel.ports import ToolOutcome, stepping
from ops_agents.api import child_runs
from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_runs import start_run
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.store import RunStore
from ops_engine.store.tables import engine_runs
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.api.test_chat_workflow_runs import chat
from tests.api.test_engine_workflow_tool import publish
from tests.api.test_workflow_call_next_message import ENDS, person
from tests.conftest import SEED, FakeGraphModels, emptied, started
from tests.engine.test_wait_and_reminders import flow

# How long the second call is given to go past the first one's lock: with no lock it needs a few milliseconds.
OVERLAP_SECONDS = 2.0


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def desk(url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[AsyncClient, Runtime, str]]:
    """The service, and a live workflow no worker takes: a call of it answers at once with a run still queued. The
    workflow is this case's own, since SQL Server is not emptied between cases."""
    engine = create_async_engine(url)
    try:
        if engine.dialect.name == "postgresql":
            await emptied(engine)
        async with started(engine, Settings(database_url=url, seed_dir=SEED), FakeGraphModels()) as (app, c):
            rt = cast(Runtime, app.state.runtime)
            workflow = f"report_{uuid4().hex[:8]}"
            end = {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ENDS["finishes"]}
            await publish(rt, flow(workflow, end, {}))
            monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
            yield c, rt, workflow
    finally:
        await engine.dispose()


async def call(rt: Runtime, workflow: str, thread: str, key: str) -> ToolOutcome:
    with tenant_scope(LOCAL_TENANT), acting_for(person()):
        return await ChildRuns(rt).run(
            workflow=workflow, arguments={}, key=key, parent_thread_id=thread, parent_run_id=None
        )


async def runs(rt: Runtime, workflow: str) -> set[str]:
    with tenant_scope(LOCAL_TENANT):
        async with EngineTransactions(rt.db).tenant_tx() as c:
            return {
                str(r.id) for r in await c.execute(engine_runs.select().where(engine_runs.c.workflow_id == workflow))
            }


async def test_two_same_calls_at_one_moment_start_one_run_for_a_chat(
    desk: tuple[AsyncClient, Runtime, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt, workflow = desk
    thread = await chat(c)
    starts, first_in, second_in, release = start_run, asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        # Reached after the call found no run to meet and before it writes its own, in the call's one transaction.
        if first_in.is_set():
            second_in.set()
        else:
            first_in.set()
            await release.wait()
        return await starts(*args, **kwargs)

    monkeypatch.setattr(child_runs, "start_run", held)
    first = asyncio.create_task(call(rt, workflow, thread, "turn_1:call_1"))
    try:
        await asyncio.wait_for(first_in.wait(), 30)
        second = asyncio.create_task(call(rt, workflow, thread, "turn_2:call_1"))
        passed = asyncio.create_task(second_in.wait())
        await asyncio.wait({second, passed}, timeout=OVERLAP_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        waited = not second.done() and not second_in.is_set()
        passed.cancel()
    finally:
        release.set()
    answers = await asyncio.wait_for(asyncio.gather(first, second), 30)
    found = await runs(rt, workflow)
    assert waited, f"the second call did not wait for the first, and {len(found)} runs were started"
    assert [a.ok for a in answers] == [True, True], [a.output for a in answers]
    assert len(found) == 1, f"two same calls of one chat at one moment started {len(found)} runs"
    assert {str(a.output["runId"]) for a in answers} == found, f"both calls are answered with it: {answers}"


async def test_two_same_calls_no_chat_made_start_a_run_each(desk: tuple[AsyncClient, Runtime, str]) -> None:
    _, rt, workflow = desk
    answers = await asyncio.gather(*(call(rt, workflow, "th_none", f"turn_{n}:call_1") for n in (1, 2)))
    assert [a.ok for a in answers] == [True, True], [a.output for a in answers]
    found = await runs(rt, workflow)
    # Nothing to remember the run by: each call starts its own.
    assert len(found) == 2 and {str(a.output["runId"]) for a in answers} == found, (found, answers)


async def test_a_steps_call_that_meets_a_plain_calls_open_run_makes_it_the_steps(
    desk: tuple[AsyncClient, Runtime, str],
) -> None:
    c, rt, workflow = desk
    thread, step = await chat(c), f"att_{uuid4().hex[:24]}"

    async def kept() -> list[tuple[str, str | None]]:
        with tenant_scope(LOCAL_TENANT):
            return [(r.id, r.chat_step) for r in await RunStore(EngineTransactions(rt.db)).of_chat(thread)]

    run = str((await call(rt, workflow, thread, "turn_1:call_1")).output["runId"])
    assert await kept() == [(run, None)], "a plain call's run is no step's"
    with stepping(step):
        met = await call(rt, workflow, thread, "turn_2:call_1")
    assert (met.ok, met.output.get("runId")) == (True, run), f"the step's call did not meet the run: {met.output}"
    assert await kept() == [(run, step)], "the run the step's call met was not made the step's"
