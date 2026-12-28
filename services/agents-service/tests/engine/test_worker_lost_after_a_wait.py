"""A worker that dies in the pass that took a run past a wait, by failure mode: after a time limit, the next worker
drops that row as spent and nothing carries the run on; and after the first of an agent step's two reviews, the next
worker takes the first approval for the second write as well. On PostgreSQL with the real worker."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from ops_agents.api.engine_resume import enqueue_resume
from ops_agents.store.tenancy import tenant_scope
from ops_engine.ports import EventPort, ToolResult
from ops_engine.worker import Worker
from tests.engine.answer_flows import (
    DAY_H,
    Served,
    WorkerDied,
    due_now,
    end,
    graph,
    its_claim_lapses,
    run_of,
    waits_at,
)
from tests.engine.review_flows import paused
from tests.engine.test_agent_step_reviews import FLOW, TwoHeldWrites
from tests.engine.test_worker import CountingTools, drain


async def answered(served: Served, tenant: str, run_id: str) -> bool:
    """The review the run waits at is approved, as a decision queues it."""
    run = await run_of(served.engine, tenant, run_id)
    with tenant_scope(tenant):
        answer: Any = await enqueue_resume(served.engine, run_id, run["waiting"], {"decision": "approved", "by": "m"})
    return True if isinstance(answer, tuple) else answer.created


class DiesInACall(CountingTools):
    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        if not self.calls:
            self.calls.append(key)
            raise WorkerDied
        return await super().call(operation, input, key, generation, token)


async def test_a_run_past_its_time_limit_goes_on_when_its_worker_dies(served: Served) -> None:
    asks = {"title": "Check it", "slaHours": DAY_H, "onTimeout": "expire"}
    flow = graph(
        "expired_then_lookup",
        {
            "review": ("ops.flow.humanReview", asks),
            "lookup": ("ops.action.tool", {"operation": "get_customer", "input": {"customer_id": "C-1"}}),
            "done": end("expired"),
        },
        ("start", "payload", "review"),
        ("review", "timeout", "lookup"),
        ("lookup", "ok", "done"),
    )
    tenant, run_id, _, w = await paused(served.engine, flow)
    w.host.ports.tools = DiesInACall()
    await due_now(served.engine, run_id, "timeout")
    with pytest.raises(WorkerDied):
        await drain(w)
    await its_claim_lapses(served.engine, run_id)
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "expired"), run


class DiesOnceItWaits:
    """The run's events, from a worker that dies as it tells that the run waits for a person."""

    def __init__(self, events: EventPort) -> None:
        self.events, self.died = events, False

    async def append(
        self, run_id: str, team_id: str, type_: str, node: str | None, data: Any, *, generation: int | None = None
    ) -> None:
        if type_ == "waiting_review" and not self.died:
            self.died = True
            raise WorkerDied
        await self.events.append(run_id, team_id, type_, node, data, generation=generation)


async def test_the_approval_of_one_write_never_approves_the_next(served: Served) -> None:
    agents = TwoHeldWrites()
    tenant, run_id, _, w = await paused(served.engine, FLOW, agents=agents)
    assert waits_at(await run_of(served.engine, tenant, run_id)) == ("waiting", "act")
    dying = Worker(replace(w.host, events=DiesOnceItWaits(w.host.events)))
    assert await answered(served, tenant, run_id)
    with pytest.raises(WorkerDied):
        await drain(dying)
    await its_claim_lapses(served.engine, run_id)
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    # How many writes the turn was told are approved, by request: none, then the freeze alone.
    told = [len(r.approved_calls) for r in agents.requests]
    assert (waits_at(run), told) == (("waiting", "act"), [0, 1]), run
    assert await answered(served, tenant, run_id)
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "done"), run
