"""Who decides a workflow run's review, through the routes a person uses: whoever asked for the run does so only while
they hold Approvals decide, by hand, through an agent or through the runs above it, and every other reviewer does."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store import DefinitionStore, RunStore
from ops_service_kit.ids import new_id
from tests.api.test_action_roles import KEY, REVIEWER
from tests.api.test_whom_a_tool_call_acts_for import (
    AGENT,
    ANA,
    TEAM,
    Desk,
    _refund_check,  # pyright: ignore[reportPrivateUsage]
    _send,  # pyright: ignore[reportPrivateUsage]
    _thread,  # pyright: ignore[reportPrivateUsage]
    desk,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.conftest import sse_events
from tests.engine.test_lifecycle_rights import TENANT, person
from tests.engine.test_worker import CountingTools, drain, worker
from tests.run_rows import write_run

WORKFLOW = "refund_check"
THROUGH_THE_AGENT = f"{ANA} via agent:{AGENT}"
# Starts workflows and decides reviews in the team, without Approvals decide; and the same person holding it.
ASKER = person("ana", TEAM, "admin", unticked=(("approvals", "decide"),))
ASKER_HOLDING_APPROVALS = person("ana", TEAM, "admin")


async def _run(app: FastAPI, created_by: str, *, amount: int = 250, team: str = TEAM) -> str:
    """A live run of the workflow, which waits for its review when the amount is over 100."""
    tx = EngineTransactions(app.state.runtime.db)
    with tenant_scope(TENANT):
        live = await DefinitionStore(tx).serving(WORKFLOW, team=TEAM)
        assert live is not None
        run_id = new_id("wfrun")
        pin = {"workflow_id": WORKFLOW, "version": live.version, "digest": live.digest}
        given = {"input": {"customerId": "C-1042", "amount": amount}, "created_by": created_by}
        await write_run(tx, {"id": run_id, "run_key": run_id, "team_id": team, "mode": "live", **pin, **given})
    return run_id


async def _work(app: FastAPI) -> None:
    await drain(worker(app.state.runtime.db, CountingTools(), InMemorySaver()))


async def _offered(c: AsyncClient, run_id: str, who: dict[str, str]) -> bool:
    res = await c.get(f"/reviews/{run_id}", headers=who)
    assert res.status_code == 200, res.text
    review: dict[str, Any] = res.json()["data"]
    assert review["status"] == "pending", review
    return bool(review["canDecide"])


async def _refused_as_own(c: AsyncClient, run_id: str, who: dict[str, str]) -> None:
    """Nothing is offered, and one decision and a bulk one are both refused."""
    assert await _offered(c, run_id, who) is False
    one = await c.post(f"/reviews/{run_id}/decision", json={"decision": "approved"}, headers=who)
    assert (one.status_code, one.json()["error"]["code"]) == (403, "own_request"), one.text
    bulk = await c.post("/reviews/bulk-decision", json={"ids": [run_id], "decision": "approved"}, headers=who)
    assert bulk.status_code == 200 and bulk.json()["data"]["updated"] == [], bulk.text
    assert [s["id"] for s in bulk.json()["data"]["skipped"]] == [run_id], bulk.text


async def test_a_run_asked_for_through_an_agent_is_decided_as_one_started_by_hand(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, tools, app = desk
    await _refund_check(c, app, monkeypatch)
    thread = await _thread(c, ASKER)
    ask = f'call workflow__{WORKFLOW} {{"customerId": "C-1042", "amount": 250}}'
    assert await _send(c, thread, ask, ASKER) == "done", tools.seen
    with tenant_scope(TENANT):
        [asked] = await RunStore(EngineTransactions(app.state.runtime.db)).list(workflow_id=WORKFLOW)
    assert asked.created_by.startswith(f"{ANA} via agent:"), asked.created_by
    by_hand = await _run(app, ANA)
    await _work(app)
    for run_id in (by_hand, asked.id):
        await _refused_as_own(c, run_id, ASKER)
        assert await _offered(c, run_id, REVIEWER) is True
    # Another reviewer decides one, and the person who asked decides the other while they hold Approvals decide.
    for run_id, decider in ((by_hand, REVIEWER), (asked.id, ASKER_HOLDING_APPROVALS)):
        assert await _offered(c, run_id, decider) is True
        done = await c.post(f"/reviews/{run_id}/decision", json={"decision": "approved"}, headers=decider)
        assert done.status_code == 200, done.text


async def test_a_run_started_by_runs_is_decided_as_one_the_first_runs_person_started(
    desk: Desk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, _, app = desk
    await _refund_check(c, app, monkeypatch)
    first = await _run(app, THROUGH_THE_AGENT, amount=50)
    second = await _run(app, f"run:{first}", amount=50)
    third = await _run(app, f"run:{second}")
    # A run above that is gone, or another team's, names nobody of this run's.
    elsewhere = await _run(app, ANA, amount=50, team="team_other")
    unnamed = [await _run(app, f"run:{above}") for above in ("wfrun_gone", elsewhere)]
    await _work(app)
    await _refused_as_own(c, third, ASKER)
    assert await _offered(c, third, REVIEWER) is True
    for run_id in unnamed:
        assert await _offered(c, run_id, ASKER) is True


async def test_an_earlier_workflows_review_is_not_decided_by_the_person_who_started_it(desk: Desk) -> None:  # noqa: F811
    c, tools, app = desk
    email = {"sender": "maria.lopez@example.com", "subject": "Disputed charge", "body": "Charged twice for 4411."}

    async def started(who: dict[str, str]) -> str:
        made = await c.post("/v1/threads", json={"graph": "dispute_email", "metadata": {}}, headers=who)
        assert made.status_code == 201, made.text
        thread = str(made.json()["data"]["threadId"])
        ran = await c.post(f"/v1/threads/{thread}/runs/stream", json={"input": {"email": email}}, headers=who)
        assert sse_events(ran.text)[-1]["data"]["status"] == "interrupted", ran.text
        return thread

    by_hand, by_a_key = await started(ASKER), await started(KEY)
    chat = await _thread(c, ASKER)
    ask = "Start workflow dispute_email: I was charged twice for order 4411 and want the second charge reversed."
    assert await _send(c, chat, ask, ASKER) == "done", tools.seen
    [asked] = [t.id for t in await app.state.runtime.graph_store.thread_rows("dispute_email") if t.parent_thread_id]
    for thread in (by_hand, asked):
        await _refused_as_own(c, thread, ASKER)
        assert await _offered(c, thread, REVIEWER) is True
    # A program started this one, so it is nobody's own.
    assert await _offered(c, by_a_key, ASKER) is True
    for thread, decider in ((by_hand, REVIEWER), (asked, ASKER_HOLDING_APPROVALS)):
        done = await c.post(f"/reviews/{thread}/decision", json={"decision": "rejected"}, headers=decider)
        assert done.status_code == 200, done.text
