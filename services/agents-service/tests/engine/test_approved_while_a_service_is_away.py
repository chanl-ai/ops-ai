"""A run's step approved on its card while tools-service is away, by failure mode: a second press during the wait counts
again or is refused; someone who may not decide the step is answered during it; the outage ends the run or
sends the write twice; or the card, or a late rejection, does not say what was decided once the run has gone on."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from ops_agents.api import hitl_facade
from ops_agents.api.auth import Principal
from ops_agents.store.reviews import review_approvals
from ops_agents.store.tenancy import tenant_scope
from ops_service_kit.errors import Conflict, Forbidden
from tests.engine.answer_flows import Served, in_tenant, run_of
from tests.engine.approved_writes import ApprovedWrites
from tests.engine.review_flows import paused
from tests.engine.test_approved_write_sent_again import AWAY, FLOW, TEXT
from tests.engine.test_worker import VIEWER, M, drain


async def test_an_approval_given_during_an_outage_is_kept_once_and_its_run_goes_on(
    served: Served, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, run_id, _, w = await paused(served.engine, FLOW)
    w.host.ports.tools = tools = ApprovedWrites(served, tenant, AWAY)

    async def press(decision: str = "approved", by: Principal = M) -> str:
        with tenant_scope(tenant):
            review = await hitl_facade.decide(
                served.rt, by, card, decision=decision, reason="Checked", step_up_token=None
            )
        return str(review["status"])

    async def pressed_again(_: float) -> None:
        assert await press() == "approved"
        with pytest.raises(Forbidden):
            await press(by=VIEWER)

    # The step's wait before its next try: both press the card while the service is away.
    monkeypatch.setattr("ops_engine.compiler.sleep", pressed_again)
    with tenant_scope(tenant):
        shown = await hitl_facade.review_for(served.rt, M, run_id)
    card = str(shown["id"])
    assert await press() == "approved"
    await drain(w)

    run = await run_of(served.engine, tenant, run_id)
    assert (run["outcome"], len(tools.calls)) == ("written", 2), run
    assert tools.wrote == [(f"{run_id}:note:1:2", TEXT)], tools.wrote
    a = review_approvals.c
    async with in_tenant(served.engine, tenant) as c:
        kept = (await c.execute(sa.select(a.approver).where(a.thread_id == run_id))).all()
    assert [k.approver for k in kept] == ["m@x"]
    with tenant_scope(tenant):
        after = await hitl_facade.review_for(served.rt, M, card)
    assert (after["status"], after.get("decidedBy")) == ("approved", "m@x"), after
    with pytest.raises(Conflict, match="already decided: approved") as late:
        await press("rejected")
    assert late.value.code == "already_decided", late.value
