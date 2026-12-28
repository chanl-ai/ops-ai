"""A write a person approved whose first try never reached the system, by failure mode: the second try goes without an
approval, since that was recorded for the first try's key, so the gateway refuses the write the person approved; or the
approval covers another input than the one approved. On PostgreSQL with the real worker, a recorded decision, and the
approvers read from the route tools-service asks."""

from __future__ import annotations

import pytest

from ops_agents.api.engine_host import ApprovalMinter
from ops_agents.store.tenancy import tenant_scope
from ops_policy import input_hash
from ops_service_kit.http import Json
from tests.approval_minter import GatewayMint
from tests.engine.answer_flows import Served, WorkerDied, decided, end, graph, its_claim_lapses, run_of
from tests.engine.approved_writes import WRITE, ApprovedWrites, listed
from tests.engine.review_flows import paused
from tests.engine.test_worker import drain, worker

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
        await its_claim_lapses(served.engine, run_id)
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
            minter = ApprovalMinter(served.engine, GatewayMint())
            assert await minter.mint(run_id, {"step": key, "tool": WRITE, "input": other}, claimed) is None
