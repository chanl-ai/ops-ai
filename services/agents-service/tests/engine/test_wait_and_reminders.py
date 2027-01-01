"""Wait and reminders on the real worker, on both databases, by failure mode: a Wait is woken early, or lost when
the worker restarts; a date already past waits anyway, and a value that is not a date waits for ever; a reminder
never fires, ends the review's wait, or keeps firing after the review is decided; a reminder is missing from
Activity. No test waits on the clock: a pause or a reminder is an hour away and is made due by moving its queued work
row back, so a slow runner cannot see one fall due early."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.api import engine_reviews
from ops_agents.api.service_events import reminders
from ops_agents.store.activity import Activity, Filters, Scope
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.service_events import service_events
from ops_agents.store.tenancy import tenant_scope, tenant_tx
from ops_engine.definition import WorkflowDefinition, parse
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.store.tables import engine_work
from ops_service_kit.ids import new_id
from tests.engine.test_review_rounds import engine, url  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_worker import (
    CountingTools,  # pyright: ignore[reportUnusedImport]
    M,  # pyright: ignore[reportUnusedImport]
    drain,  # pyright: ignore[reportUnusedImport]
    worker,  # pyright: ignore[reportUnusedImport]
)
from tests.run_rows import write_run

# Far longer than any test runs, so only `due_now` makes a reminder fall due.
REMIND_EVERY_HOURS = 1


def flow(wid: str, step: dict[str, Any], ports: dict[str, str]) -> WorkflowDefinition:
    """start → `step` → one End per port, each named for its port's outcome."""
    ends = [{"id": p, "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": o}} for p, o in ports.items()]
    return parse(
        {
            "schemaVersion": 2,
            "id": wid,
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                step,
                *ends,
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": step["id"], "port": "in"}},
                *({"from": {"node": step["id"], "port": p}, "to": {"node": p, "port": "in"}} for p in ports),
            ],
        }
    )


def wait(**params: Any) -> dict[str, Any]:
    return {"id": "pause", "type": "ops.flow.wait", "typeVersion": 1, "parameters": params}


REVIEW = {
    "id": "review",
    "type": "ops.flow.humanReview",
    "typeVersion": 1,
    "parameters": {"title": "Check the levy", "remindEveryHours": REMIND_EVERY_HOURS},
}


async def start(db: AsyncEngine, tenant: str, d: WorkflowDefinition) -> str:
    tx = EngineTransactions(db)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            d.id, name=d.id, definition=d.wire(), digest=d.digest(), now="now", by="a@x", stage="live"
        )
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {
                "id": run_id,
                "team_id": "team_a",
                "workflow_id": d.id,
                "version": version,
                "digest": d.digest(),
                "run_key": run_id,
                "mode": "live",
                "input": {},
                "created_by": "a@x",
            },
        )
        return run_id


async def run_of(db: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    with tenant_scope(tenant):
        return await RunStore(EngineTransactions(db)).get(run_id) or {}


async def reminded(db: AsyncEngine, tenant: str, run_id: str) -> list[str]:
    """The task.reminder event keys recorded for the run, in order."""
    e = service_events
    with tenant_scope(tenant):
        async with tenant_tx(db) as c:
            q = sa.select(e.c.event_key).where(e.c.name == "task.reminder", e.c.event_key.startswith(f"{run_id}:"))
            return sorted(str(k) for k in (await c.execute(q)).scalars())


async def due_now(db: AsyncEngine, tenant: str, run_id: str, kind: str = "remind") -> None:
    """Makes the run's one queued reminder (or `timeout`, a pause's end) due, as if its hour had passed; the next
    reminder is queued an hour after it."""
    w = engine_work
    mine = sa.and_(w.c.run_id == run_id, w.c.kind == kind, w.c.status == "queued")
    with tenant_scope(tenant):
        async with tenant_tx(db) as c:
            moved = await c.execute(sa.update(w).where(mine).values(available_at=w.c.available_at - 4 * 3600))
    assert moved.rowcount == 1, f"{moved.rowcount} rows of {kind} queued"


async def wakeups(db: AsyncEngine, tenant: str, run_id: str) -> int:
    """The delayed wake-ups queued for the run: one per pause for a time."""
    w = engine_work
    with tenant_scope(tenant):
        async with tenant_tx(db) as c:
            q = sa.select(sa.func.count()).where(w.c.run_id == run_id, w.c.kind == "timeout")
            return int((await c.execute(q)).scalar_one())


async def test_a_wait_holds_no_worker_and_goes_on_once_its_time_has_passed_after_a_restart(engine: AsyncEngine) -> None:  # noqa: F811
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant, flow(f"w_{uuid4().hex[:6]}", wait(seconds=3600), {"out": "done"}))
    await drain(worker(engine, CountingTools(), saver))
    assert (await run_of(engine, tenant, run_id))["status"] == "waiting"
    await drain(worker(engine, CountingTools(), saver))
    assert (await run_of(engine, tenant, run_id))["status"] == "waiting", "woken before its time"
    await due_now(engine, tenant, run_id, "timeout")
    await drain(worker(engine, CountingTools(), saver))  # another worker: the first one is gone
    run = await run_of(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "done") and await wakeups(engine, tenant, run_id) == 1, run


async def test_a_past_date_goes_on_at_once_and_one_that_is_not_a_date_leaves_by_error(engine: AsyncEngine) -> None:  # noqa: F811
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    ports = {"out": "done", "error": "bad_date"}
    past = await start(engine, tenant, flow(f"w_{uuid4().hex[:6]}", wait(mode="until", until="2020-01-31"), ports))
    junk = await start(engine, tenant, flow(f"w_{uuid4().hex[:6]}", wait(mode="until", until="soon"), ports))
    await drain(worker(engine, CountingTools(), saver))
    assert (await run_of(engine, tenant, past))["outcome"] == "done"
    assert await wakeups(engine, tenant, past) == 0, "a past date paused instead of going on"
    assert (await run_of(engine, tenant, junk))["outcome"] == "bad_date"


async def test_a_reminder_repeats_while_the_review_waits_and_stops_once_it_is_decided(engine: AsyncEngine) -> None:  # noqa: F811
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant, flow(f"r_{uuid4().hex[:6]}", REVIEW, {"approve": "ok", "reject": "no"}))
    w = worker(engine, CountingTools(), saver)
    w.host.remind = reminders(engine)
    await drain(w)
    for n in (1, 2):
        await due_now(engine, tenant, run_id)
        await drain(w)
        assert await reminded(engine, tenant, run_id) == [f"{run_id}:review:1:{i}" for i in range(1, n + 1)]
        assert (await run_of(engine, tenant, run_id))["status"] == "waiting", "a reminder never ends the wait"
    with tenant_scope(tenant):
        rows = await Activity(engine).page(
            Scope(teams={"reminder": ("team_a",)}, owner="m@x"), Filters(), page=1, page_size=10
        )
    assert [(r.kind, r.status, r.ref_id) for r in rows.rows] == [("reminder", "waiting", run_id)] * 2
    assert (rows.rows[0].title or "").startswith("Reminder: Check the levy, waiting "), rows.rows[0].title
    rt: Any = SimpleNamespace(db=engine, settings=SimpleNamespace(lease_ttl_seconds=6.0))
    with tenant_scope(tenant):
        await engine_reviews.decide(rt, M, run_id, decision="approved", reason=None)
    await drain(w)
    await due_now(engine, tenant, run_id)  # the third reminder, queued before the decision
    await drain(w)
    assert len(await reminded(engine, tenant, run_id)) == 2, "reminded after the decision"
    assert (await run_of(engine, tenant, run_id))["outcome"] == "ok"


async def test_a_reminder_due_after_the_decision_is_not_sent(engine: AsyncEngine) -> None:  # noqa: F811
    # The decision is a work row queued after the next reminder fell due, so the worker claims the reminder first,
    # while the run still reads as waiting.
    tenant, saver = f"t-{uuid4().hex[:8]}", InMemorySaver()
    run_id = await start(engine, tenant, flow(f"r_{uuid4().hex[:6]}", REVIEW, {"approve": "ok", "reject": "no"}))
    w = worker(engine, CountingTools(), saver)
    w.host.remind = reminders(engine)
    await drain(w)
    await due_now(engine, tenant, run_id)
    await drain(w)
    assert await reminded(engine, tenant, run_id) == [f"{run_id}:review:1:1"]
    rt: Any = SimpleNamespace(db=engine, settings=SimpleNamespace(lease_ttl_seconds=6.0))
    with tenant_scope(tenant):
        await engine_reviews.decide(rt, M, run_id, decision="approved", reason=None)
    await due_now(engine, tenant, run_id)
    await drain(w)
    assert await reminded(engine, tenant, run_id) == [f"{run_id}:review:1:1"], "reminded after the decision"
    assert (await run_of(engine, tenant, run_id))["outcome"] == "ok"
