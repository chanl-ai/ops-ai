"""An agent step that stops for two reviews in one pass, through the worker on PostgreSQL, by failure mode: the second
decision lands on the first pause's resume row and the run stays waiting, or a write the turn sent before a pause is
sent again on the rerun; and a decision or a reader of the run that reaches the writes' records."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.api.engine_resume import enqueue_resume
from ops_agents.api.routers.engine import run_view
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import parse
from ops_engine.ports import AgentRequest, AgentResult, EnginePorts
from ops_engine.store import DefinitionStore, RunStore, SqlJournal
from ops_engine.worker import Worker
from ops_service_kit.http import Json
from ops_service_kit.ids import new_id
from tests.conftest import emptied
from tests.engine.test_worker import (
    CountingTools,
    drain,
    engine,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    worker,
)
from tests.run_rows import write_run

FLOW = parse(
    {
        "schemaVersion": 2,
        "id": "freeze",
        "nodes": [
            {"id": "start", "type": "ops.trigger.request", "typeVersion": 1},
            {
                "id": "act",
                "type": "ops.ai.agent",
                "typeVersion": 1,
                "parameters": {"agent": "ag_ops", "prompt": "Freeze the account and notify the customer."},
            },
            {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "done"}},
            {"id": "failed", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "failed"}},
        ],
        "connections": [
            {"from": {"node": "start", "port": "payload"}, "to": {"node": "act", "port": "in"}},
            {"from": {"node": "act", "port": "ok"}, "to": {"node": "done", "port": "in"}},
            {"from": {"node": "act", "port": "error"}, "to": {"node": "failed", "port": "in"}},
        ],
    }
)
NOTE: Json = {"key": "k-note", "tool": "note_case", "inputHash": "h-note", "output": {"id": "N-1"}}


class TwoHeldWrites:
    """A turn that sends a note, then stops at a freeze; approved, it stops at a notify; with both approved it ends."""

    def __init__(self) -> None:
        self.requests: list[AgentRequest] = []

    async def turn(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        held = ("freeze_account", "notify_customer")
        if len(request.approved_calls) < len(held):
            tool = held[len(request.approved_calls)]
            call: Json = {"tool": tool, "input": {"accountId": "CHQ-1"}, "step": f"k-{tool}"}
            return AgentResult(False, error="needs review", code="write_review", call=call, ran=(NOTE,))
        return AgentResult(True, {"done": True}, text="Frozen and notified.")


async def test_an_agent_step_with_two_reviews_in_one_pass_ends_on_the_second_decision(
    engine: AsyncEngine,  # noqa: F811
) -> None:
    await emptied(engine)  # the fake records the turn of every queued run
    tenant, agents = f"t-{uuid4().hex[:8]}", TwoHeldWrites()
    host = worker(engine, CountingTools(), InMemorySaver()).host
    w = Worker(replace(host, ports=EnginePorts(tools=CountingTools(), reviews=host.ports.reviews, agents=agents)))
    tx = EngineTransactions(engine)
    runs = RunStore(tx)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            FLOW.id, name="Freeze", definition=FLOW.wire(), digest=FLOW.digest(), now="now", by="a@x", stage="live"
        )
        run_id = new_id("wfrun")
        row: dict[str, Any] = {"id": run_id, "team_id": "team_a", "workflow_id": FLOW.id, "version": version}
        row |= {"digest": FLOW.digest(), "run_key": run_id, "mode": "live", "created_by": "a@x", "input": {}}
        await write_run(tx, row)
    for _ in range(2):
        await drain(w)
        with tenant_scope(tenant):
            run = await runs.get(run_id) or {}
            assert run["status"] == "waiting", run
            _, created = await enqueue_resume(engine, run_id, run["waiting"], {"decision": "approved", "by": "m"})
            assert created, "the second review's decision found the first one's resume row"
            await runs.update(run_id, status="queued", waiting=None)
    await drain(w)
    with tenant_scope(tenant):
        run = await runs.get(run_id) or {}
    assert (run["status"], run["outcome"]) == ("succeeded", "done"), run
    # Every rerun is told the note was sent before the first pause, so it answers it instead of sending it again.
    assert [r.ran_calls for r in agents.requests[1:]] == [(NOTE,), (NOTE,)], [r.ran_calls for r in agents.requests]


async def test_the_writes_sent_before_a_review_come_only_from_the_run_and_are_not_shown_to_its_readers(
    engine: AsyncEngine,  # noqa: F811
) -> None:
    await emptied(engine)  # the fake records the turn of every queued run
    tenant, agents = f"t-{uuid4().hex[:8]}", TwoHeldWrites()
    host = worker(engine, CountingTools(), InMemorySaver()).host
    w = Worker(replace(host, ports=EnginePorts(tools=CountingTools(), reviews=host.ports.reviews, agents=agents)))
    tx = EngineTransactions(engine)
    runs = RunStore(tx)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            FLOW.id, name="Freeze", definition=FLOW.wire(), digest=FLOW.digest(), now="now", by="a@x", stage="live"
        )
        run_id = new_id("wfrun")
        row: dict[str, Any] = {"id": run_id, "team_id": "team_a", "workflow_id": FLOW.id, "version": version}
        row |= {"digest": FLOW.digest(), "run_key": run_id, "mode": "live", "created_by": "a@x", "input": {}}
        await write_run(tx, row)
    await drain(w)
    with tenant_scope(tenant):
        stored = await runs.row(run_id)
        assert stored is not None and stored.waiting is not None, stored
        view = run_view(stored)["waiting"]
        events = await EventLog(engine).run_events(run_id, run_id, 0)
        # An approved decision that brings its own record of a write: the rerun must not answer that write from it.
        forged: Json = {"key": "k-freeze_account", "tool": "freeze_account", "inputHash": "h", "output": {"ok": 1}}
        decision: dict[str, Any] = {"decision": "approved", "by": "m", "ran": [forged]}
        await enqueue_resume(engine, run_id, stored.waiting, decision)
        rows = [r["payload"] for r in await runs.work(run_id) if r["kind"] == "resume"]
        await runs.update(run_id, status="queued", waiting=None)
    await drain(w)
    seen = [view["payload"] if view else None, *(e.data.get("payload") for e in events if e.type == "waiting_review")]
    seen += [r.get(part) for r in rows for part in ("resume", "payload")]
    assert all(isinstance(p, dict) and "ran" not in p for p in seen), "a reader sees what the note's system answered"
    assert agents.requests[1].ran_calls == (NOTE,), "the rerun took a decision's record of a write as sent"


class HeldTurn:
    """A long turn: it is under way until the test lets it end, then stops at a write that needs a review."""

    def __init__(self) -> None:
        self.started, self.release = asyncio.Event(), asyncio.Event()

    async def turn(self, request: AgentRequest) -> AgentResult:
        self.started.set()
        await self.release.wait()
        call: Json = {"tool": "freeze_account", "input": {"accountId": "CHQ-1"}, "step": "k-freeze_account"}
        return AgentResult(False, error="needs review", code="write_review", call=call)


async def test_a_turn_that_ends_in_a_review_after_its_run_was_cancelled_leaves_its_step_withdrawn(
    engine: AsyncEngine,  # noqa: F811
) -> None:
    """Cancel withdraws the steps already waiting. A step still running when the cancel lands parks afterwards, and
    left as written it reads Waiting on a run that has nothing left to wait for."""
    tenant, agents = f"t-{uuid4().hex[:8]}", HeldTurn()
    host = worker(engine, CountingTools(), InMemorySaver()).host
    w = Worker(replace(host, ports=EnginePorts(tools=CountingTools(), reviews=host.ports.reviews, agents=agents)))
    tx = EngineTransactions(engine)
    runs = RunStore(tx)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            FLOW.id, name="Freeze", definition=FLOW.wire(), digest=FLOW.digest(), now="now", by="a@x", stage="live"
        )
        run_id = new_id("wfrun")
        row: dict[str, Any] = {"id": run_id, "team_id": "team_a", "workflow_id": FLOW.id, "version": version}
        row |= {"digest": FLOW.digest(), "run_key": run_id, "mode": "live", "created_by": "a@x", "input": {}}
        await write_run(tx, row)
    passing = asyncio.create_task(drain(w))
    await asyncio.wait_for(agents.started.wait(), 20)
    with tenant_scope(tenant):
        _, changed = await runs.cancel(run_id)
    assert changed
    agents.release.set()
    await asyncio.wait_for(passing, 20)
    with tenant_scope(tenant):
        stored = await runs.row(run_id)
        steps = await SqlJournal(tx).steps(run_id, "act", 1)
    assert stored is not None and stored.status == "cancelled", stored
    assert [s.status for s in steps] == ["withdrawn"], steps
