"""A write a person approved whose first try never reached the system, by failure mode: the second try goes without an
approval, since that was recorded for the first try's key, so the gateway refuses the write the person approved; or the
approval covers another input than the one approved. On PostgreSQL and SQL Server with the real worker, a recorded
decision, and the approvers read from the route tools-service asks. And by age: a change is sent again on an approval
older than the platform lets one act for, or the run fails instead of asking for a new one; and a change sent on a
second approval that may have been made takes the error port, or one that never left is lost."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ops_agents.api import engine_reviews
from ops_agents.api.engine_host import ApprovalMinter
from ops_agents.store.reviews import review_approvals
from ops_agents.store.tenancy import tenant_scope
from ops_engine.ports import ToolResult
from ops_policy import input_hash
from ops_service_kit.http import Json
from tests.approval_minter import MAX_AGE_S, GatewayMint
from tests.engine.answer_flows import (
    Served,
    WorkerDied,
    decided,
    due_now,
    end,
    graph,
    in_tenant,
    its_claim_lapses,
    run_of,
    waits_at,
)
from tests.engine.approved_writes import WRITE, ApprovedWrites, listed
from tests.engine.review_flows import paused
from tests.engine.test_worker import M, drain, worker

FLOW = graph(
    "approved_note",
    {
        "review": ("ops.flow.humanReview", {"title": "Write the note", "approves": "note"}),
        "note": (
            "ops.action.tool",
            {
                "operation": WRITE,
                "input": {"customerId": "C-1", "text": "$.input.name"},
                "approvedBy": "review",
            },
        ),
        "done": end("written"),
        "refused": end("refused"),
    },
    ("start", "payload", "review"),
    ("review", "approve", "note"),
    ("note", "ok", "done"),
    ("note", "refused", "refused"),
)


@pytest.mark.parametrize("breaks", [ConnectionError("tools-service is restarting"), WorkerDied()], ids=["cut", "died"])
async def test_an_approved_write_that_never_arrived_is_sent_again_under_its_approval(
    served: Served, monkeypatch: pytest.MonkeyPatch, breaks: BaseException
) -> None:
    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr("ops_engine.compiler.sleep", no_wait)
    tenant, run_id, _, w = await paused(served.engine, FLOW)
    w.host.ports.tools = tools = ApprovedWrites(served, tenant, breaks)
    assert await decided(served, tenant, run_id)
    if isinstance(breaks, WorkerDied):
        with pytest.raises(WorkerDied):
            await drain(w)
        await its_claim_lapses(served.engine, tenant, run_id)
        w = worker(served.engine, tools, w.host.checkpointer)
    await drain(w)

    first, second = f"{run_id}:note:1:1", f"{run_id}:note:1:2"
    approved: Json = {"customerId": "C-1", "text": "Marcus Bell"}
    other: Json = {"customerId": "C-1", "text": "Someone else"}
    run = await run_of(served.engine, tenant, run_id)
    assert (tools.calls, tools.wrote, run["outcome"]) == ([first, second], [(second, approved)], "written"), run
    assert await listed(served, tenant, run_id, second, input_hash(approved)) == ["m@x"]
    # The approval still covers only the input approved: under either key, another one has no approver and no token.
    for key in (first, second):
        assert await listed(served, tenant, run_id, key, input_hash(other)) == []
        claimed: Json = {"step": first, "inputHash": input_hash(other), "approvers": ["m@x"]}
        with tenant_scope(tenant):
            minter = ApprovalMinter(served.engine, GatewayMint(), MAX_AGE_S)
            assert await minter.mint(run_id, {"step": key, "tool": WRITE, "input": other}, claimed) is None


async def aged(served: Served, tenant: str, run_id: str) -> None:
    """Every approval of the run was given two days ago."""
    old, a = (datetime.now(UTC) - timedelta(days=2)).isoformat().replace("+00:00", "Z"), review_approvals
    async with in_tenant(served.engine, tenant) as c:
        await c.execute(a.update().where(a.c.thread_id == run_id).values(approved_at=old))


AWAY = ConnectionError("tools-service is restarting")
TEXT = {"customerId": "C-1", "text": "Marcus Bell"}


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_second_try_on_an_approval_past_its_age_asks_again(
    served: Served, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    async def two_days(_: float) -> None:
        await aged(served, tenant, run_id)

    monkeypatch.setattr("ops_engine.compiler.sleep", two_days)
    named = FLOW.model_copy(deep=True)
    review = next(n for n in named.nodes if n.id == "review")
    review.parameters["notDecidedBy"] = ["maker@x"]
    tenant, run_id, _, w = await paused(served.engine, named)
    w.host.ports.tools = tools = ApprovedWrites(served, tenant, AWAY)
    assert await decided(served, tenant, run_id)
    await drain(w)

    first, second = f"{run_id}:note:1:1", f"{run_id}:note:1:2"
    run = await run_of(served.engine, tenant, run_id)
    assert (waits_at(run), tools.calls) == (("waiting", "note"), [first]), run
    asked = run["waiting"]["payload"]
    # The same call, and the review step's own limit on who may decide it.
    assert (asked["call"]["input"], asked["notDecidedBy"]) == (TEXT, ["maker@x"]), asked
    with tenant_scope(tenant):
        await engine_reviews.decide(served.rt, M, run_id, decision=decision, reason="Checked")
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    sent = decision == "approve"
    assert run["outcome"] == ("written" if sent else "refused"), run
    assert (tools.calls, tools.wrote) == (([first, second], [(second, TEXT)]) if sent else ([first], [])), run


def unanswered(code: str) -> ToolResult:
    return ToolResult(False, {"error": {"code": code, "message": "The bank gave no answer.", "side": "upstream"}})


async def approved_again(
    served: Served, monkeypatch: pytest.MonkeyPatch, then: BaseException | ToolResult
) -> tuple[str, str, Any, ApprovedWrites]:
    """A run whose change was approved again on its second try, and whose second try then met `then`."""

    async def two_days(_: float) -> None:
        await aged(served, tenant, run_id)

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr("ops_engine.compiler.sleep", two_days)
    tenant, run_id, _, w = await paused(served.engine, FLOW)
    w.host.ports.tools = tools = ApprovedWrites(served, tenant, AWAY, then)
    assert await decided(served, tenant, run_id)
    await drain(w)
    monkeypatch.setattr("ops_engine.compiler.sleep", no_wait)
    assert waits_at(await run_of(served.engine, tenant, run_id)) == ("waiting", "note")
    assert await decided(served, tenant, run_id)
    await drain(w)
    return tenant, run_id, w, tools


@pytest.mark.parametrize("then", [AWAY, unanswered("CONNECT_FAILED")], ids=["raised", "answered"])
async def test_a_change_approved_again_that_never_left_goes_out_once(
    served: Served, monkeypatch: pytest.MonkeyPatch, then: BaseException | ToolResult
) -> None:
    tenant, run_id, w, tools = await approved_again(served, monkeypatch, then)
    await due_now(served.engine, tenant, run_id, "resume")
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    assert (run["outcome"], tools.wrote) == ("written", [(f"{run_id}:note:1:3", TEXT)]), run


async def test_a_change_approved_again_that_may_have_been_made_stops_the_run(
    served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, run_id, _, tools = await approved_again(served, monkeypatch, unanswered("UPSTREAM_TIMEOUT"))
    run = await run_of(served.engine, tenant, run_id)
    keys = [f"{run_id}:note:1:1", f"{run_id}:note:1:2"]
    assert (run["status"], tools.calls) == ("failed", keys), run
    assert run["failure"]["code"] == "write_uncertain", run
