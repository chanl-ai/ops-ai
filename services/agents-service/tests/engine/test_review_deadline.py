"""A review step's deadline on the real worker, on PostgreSQL: a step set to expire leaves on its timeout port
once its deadline passes, and a person who decides first wins. By failure mode: nothing ever expires the step; a
timeout queued for a review the person already decided resumes the run a second time; an answer given after the
deadline is taken because the workers were behind, or is dropped with no word to whoever gave it. No test waits for the
clock: the deadline is a day away, and a test that needs it past moves the queued timeout."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api import engine_reviews
from ops_agents.api.engine_resume import TimeLimitPassedError, resumed
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import parse
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.store.tables import engine_work
from ops_service_kit.errors import Conflict
from ops_service_kit.ids import new_id
from tests.engine.test_worker import CountingTools, M, drain, worker
from tests.run_rows import write_run

# A day: however slow the machine, it never passes while a test runs.
SLA_HOURS = 24.0

FLOW = parse(
    {
        "schemaVersion": 2,
        "id": "deadline_check",
        "nodes": [
            {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
            {
                "id": "review",
                "type": "ops.flow.humanReview",
                "typeVersion": 1,
                "parameters": {"title": "Check it", "slaHours": SLA_HOURS, "onTimeout": "expire"},
            },
            {"id": "ok", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "approved"}},
            {"id": "no", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "rejected"}},
            {"id": "late", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "expired"}},
        ],
        "connections": [
            {"from": {"node": "start", "port": "payload"}, "to": {"node": "review", "port": "in"}},
            {"from": {"node": "review", "port": "approve"}, "to": {"node": "ok", "port": "in"}},
            {"from": {"node": "review", "port": "reject"}, "to": {"node": "no", "port": "in"}},
            {"from": {"node": "review", "port": "timeout"}, "to": {"node": "late", "port": "in"}},
        ],
    }
)


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


async def start(engine: AsyncEngine, tenant: str) -> str:
    tx = EngineTransactions(engine)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            FLOW.id, name="Deadline", definition=FLOW.wire(), digest=FLOW.digest(), now="now", by="a@x", stage="live"
        )
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {
                "id": run_id,
                "team_id": "team_a",
                "workflow_id": FLOW.id,
                "version": version,
                "digest": FLOW.digest(),
                "run_key": run_id,
                "mode": "live",
                "input": {},
                "created_by": "a@x",
            },
        )
        return run_id


async def ended(engine: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    with tenant_scope(tenant):
        return await RunStore(EngineTransactions(engine)).get(run_id) or {}


async def deadline_passes(engine: AsyncEngine, tenant: str, run_id: str) -> None:
    """Makes the review's queued timeout due now, as the clock does when its deadline passes."""
    w = engine_work
    queued = sa.and_(w.c.run_id == run_id, w.c.kind == "timeout", w.c.status == "queued")
    with tenant_scope(tenant):
        async with EngineTransactions(engine).tenant_tx() as c:
            ((due_at, payload),) = (await c.execute(sa.select(w.c.available_at, w.c.payload).where(queued))).all()
            assert due_at - time.time() == pytest.approx(SLA_HOURS * 3600, abs=600), "it is due at the deadline"
            await c.execute(w.update().where(queued).values(available_at=0, payload={**payload, "due": 0.0}))


async def test_a_review_past_its_deadline_leaves_on_timeout(engine: AsyncEngine) -> None:
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant)
    w = worker(engine, CountingTools(), saver)
    await drain(w)
    assert (await ended(engine, tenant, run_id))["status"] == "waiting"
    await drain(w)
    assert (await ended(engine, tenant, run_id))["status"] == "waiting", "the timeout waits for its deadline"
    await deadline_passes(engine, tenant, run_id)
    await drain(w)
    run = await ended(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "expired")


@pytest.mark.parametrize("decision", ["used", "queued", "queued-by-an-engine-that-wrote-no-moment"])
async def test_a_person_who_decides_first_wins_over_the_deadline(engine: AsyncEngine, decision: str) -> None:
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant)
    w = worker(engine, CountingTools(), saver)
    await drain(w)
    waiting = (await ended(engine, tenant, run_id))["waiting"]
    rt: Any = SimpleNamespace(db=engine, settings=SimpleNamespace(lease_ttl_seconds=6.0))
    with tenant_scope(tenant):
        await engine_reviews.decide(rt, M, run_id, decision="approved", reason=None)
    if decision == "used":
        await drain(w)
    await deadline_passes(engine, tenant, run_id)
    if decision != "used":
        # The service stopped between queueing the decision and recording it on the run; the person sends it again.
        t = engine_work
        answer = sa.and_(t.c.run_id == run_id, t.c.kind == "resume")
        with tenant_scope(tenant):
            async with EngineTransactions(engine).tenant_tx() as c:
                payload = (await c.execute(sa.select(t.c.payload).where(answer))).scalar_one()
                # The deadline is moved to 0, so the decision queued before it is moved too.
                at = {"due": -1.0} if decision == "queued" else {}
                payload = {k: v for k, v in payload.items() if k != "due"} | at
                await c.execute(t.update().where(answer).values(payload=payload))
            await RunStore(EngineTransactions(engine)).update(run_id, status="waiting", waiting=waiting)
            again = await engine_reviews.decide(rt, M, run_id, decision="approved", reason=None)
        assert again["status"] == "approved"
    await drain(w)
    run = await ended(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "approved")


async def test_an_answer_after_the_deadline_is_refused_and_the_step_times_out(engine: AsyncEngine) -> None:
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant)
    w = worker(engine, CountingTools(), saver)
    await drain(w)
    await deadline_passes(engine, tenant, run_id)
    # No worker has come to the deadline yet, so the run still reads as waiting.
    waiting = (await ended(engine, tenant, run_id))["waiting"]
    rt: Any = SimpleNamespace(db=engine, settings=SimpleNamespace(lease_ttl_seconds=6.0))
    with tenant_scope(tenant):
        with pytest.raises(TimeLimitPassedError):
            await resumed(engine, run_id, "team_a", waiting, {"callback": {}}, source="callback")
        with pytest.raises(Conflict) as refused:
            await engine_reviews.decide(rt, M, run_id, decision="approved", reason=None)
    assert refused.value.code == "run_not_waiting"
    await drain(w)
    run = await ended(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "expired")


@pytest.mark.parametrize("first", ["deadline", "answer"])
async def test_an_answer_queued_after_the_deadline_never_goes_before_it_and_decides_nothing(
    engine: AsyncEngine, first: str
) -> None:
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant)
    w = worker(engine, CountingTools(), saver)
    await drain(w)
    await deadline_passes(engine, tenant, run_id)
    waiting = (await ended(engine, tenant, run_id))["waiting"]
    late = {"resume": {"decision": "approved", "by": "m@x"}, "payload": waiting["payload"]}
    late["interruptId"] = waiting["interruptId"]

    async def deadline_due(at: float) -> None:
        t = engine_work
        async with EngineTransactions(engine).tenant_tx() as c:
            await c.execute(t.update().where(t.c.run_id == run_id, t.c.kind == "timeout").values(available_at=at))

    with tenant_scope(tenant):
        await w.queue.enqueue(run_id, "resume", f"resume:{run_id}:late", late)
        if first == "answer":
            # A worker that found the run busy put the deadline's row back for later.
            await deadline_due(time.time() + 3600)
            await drain(w)
            await deadline_due(0.0)
    await drain(w)
    run = await ended(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "expired")
    rt: Any = SimpleNamespace(db=engine, settings=SimpleNamespace(lease_ttl_seconds=6.0))
    with tenant_scope(tenant), pytest.raises(Conflict) as refused:
        await engine_reviews.decide(rt, M, waiting["payload"]["step_id"], decision="approved", reason=None)
    assert refused.value.code == "run_not_waiting", "the late answer reads as the step's decision"
