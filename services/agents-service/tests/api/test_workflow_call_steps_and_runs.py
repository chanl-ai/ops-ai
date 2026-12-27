"""The step that started a workflow run, and that run, in a chat of the person's, on the kernel's turn over the real
workflow tool and the runs table, by failure mode: the run does not say which chat and which skill step started it, so
no later reply finds it; a plan step that started two runs is ticked when one of them ends; a read made beside the run
ticks the step though the run goes on; a run that waits for a set time or for runs it started is read as passed, as a
wait for a person is; a step whose run was cancelled is drawn as one whose run failed."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel import plan as planner
from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.testing import ToolCall as Asked
from ops_agent_kernel.types import TurnRequest
from ops_agents.api.deps import Runtime
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.store import RunStore
from ops_engine.store.tables import engine_runs
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object
from tests.api.test_engine_workflow_tool import (
    call_with_a_worker,
    publish,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_workflow_call_next_message import (
    ENDS,
    assert_open,
    called_from_a_chat,
    held_on_the_workflow,
    next_message,
    plan_part,
    replied,
    runs_of,
    shown,
    started_with_no_worker,
    worked,
)
from tests.api.test_workflow_call_not_ended import Started
from tests.engine.test_start_workflow import REVIEWED_CASE, intake
from tests.engine.test_wait_and_reminders import REVIEW, flow, wait
from tests.unit.test_plan_tool import READ, SETTINGS, plan_call, scripted
from tests.unit.test_skill_steps_kernel import run_of

Stack = tuple[AsyncClient, Runtime]
OPEN = replace(SETTINGS, max_tool_calls=None, max_steps=12)
ASK = "Make the report, then send it."


async def stored(rt: Runtime, called: Started) -> list[Any]:
    """The workflow's run rows as the table holds them."""
    async with rt.db.connect() as c:
        return list((await c.execute(engine_runs.select().where(engine_runs.c.workflow_id == called.workflow))).all())


@pytest.mark.parametrize("made_by", ["a skill step", "a plan step"])
async def test_a_run_remembers_the_chat_and_the_attempt_at_a_skill_step_that_started_it(
    made_by: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    attempt: str | None = None
    if made_by == "a skill step":
        called, _, result = await held_on_the_workflow("finishes", stack, monkeypatch)
        # Read from the record as the chat stores it: the id is what a later reply knows its run by.
        running = json_object(run_of(result).model_dump(mode="json", by_alias=True)["running"])
        attempt = str(running.get("attemptId") or "")
        assert 0 < len(attempt) <= 64, f"the skill's record holds no id for the attempt at its step: {sorted(running)}"
    else:
        called = await started_with_no_worker("finishes", stack, monkeypatch)
        model, _ = scripted([plan_call("doing", "todo"), Asked(called.tool, {})], "Not ready.")
        await replied(TurnRequest("t1", "r1", OPEN, [called.grant], user_turn=ASK), model, called)
    [row] = await stored(rt, called)
    # A call no skill step made names no attempt.
    kept = (row.chat_id, row.chat_step)
    assert kept == (called.chat, attempt), f"the run does not say what started it: {kept}"


@pytest.mark.parametrize("first", ["still waits", "ended"])
async def test_a_plan_step_that_started_two_runs_is_ticked_only_when_both_have_ended(
    first: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    # Both are called under step 1 with no worker. A worker then takes both: the second ends at once, the first ends
    # too or, when it still waits, stops at a pause of ten minutes.
    step = (
        wait(seconds=600)
        if first == "still waits"
        else {"id": "out", "type": "ops.flow.end", "typeVersion": 1, "parameters": ENDS["finishes"]}
    )
    slow = flow("slow_report", step, {"out": "done"} if first == "still waits" else {})
    await publish(rt, slow)
    two = await started_with_no_worker("finishes", stack, monkeypatch)
    one = await called_from_a_chat(slow.id, stack, chat=two.chat)

    class Both:
        async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
            port = one if tool == one.tool else two
            return await port.execute(tool, arguments, key=key, approval_token=approval_token)

    model, _ = scripted([plan_call("doing", "todo"), Asked(one.tool, {}), Asked(two.tool, {})], "Not ready.")
    req = TurnRequest("t1", "r1", OPEN, [one.grant, two.grant], user_turn=ASK)
    result = await replied(req, model, Both())  # pyright: ignore[reportArgumentType]
    assert (one.statuses, two.statuses) == (["queued"], ["queued"]), (one.statuses, two.statuses)
    await worked(rt)
    ended = {"still waits": "waiting", "ended": "succeeded"}[first]
    assert [s for _, s in await runs_of(rt, one)] == [ended] and [s for _, s in await runs_of(rt, two)] == ["succeeded"]
    model, _ = scripted("Here is where it stands.")
    again = await replied(await next_message(result, two, rt, "Is it done?", after=req), model, two)
    part = plan_part(again)
    if first == "ended":
        assert shown(part)[0][1] == "done", f"both of step 1's runs ended: {shown(part)}"
    else:
        assert shown(part)[0][1] != "done", f"step 1 is done though one of its two runs has not ended: {shown(part)}"
    assert_open(part)


async def test_a_read_made_beside_the_run_does_not_tick_the_step_that_waits_on_it(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await started_with_no_worker("finishes", stack, monkeypatch)
    model, _ = scripted(
        [plan_call("doing", "todo", "todo"), Asked(called.tool, {})], [Asked(READ.name, {"q": "x"})], "Not ready."
    )
    result = await replied(TurnRequest("t1", "r1", OPEN, [called.grant, READ], user_turn=ASK), model, called)
    assert called.statuses == ["queued"] and called.others == [READ.name], (called.statuses, called.others)
    states = [state for _, state in shown(plan_part(result))]
    assert states[0] != "done", f"step 1 is done on a read while its run goes on: {states}"
    assert states[1:] == ["pending", "pending"], f"a later step was started before step 1's run ended: {states}"


WAITS = {
    "a set time": ("time", True),
    "runs it started": ("runs", True),
    "a person": ("person", False),
}


@pytest.mark.parametrize("waits_for", list(WAITS))
async def test_a_run_that_waits_holds_its_step_unless_it_waits_for_a_person(
    waits_for: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    kind, holds = WAITS[waits_for]
    if kind == "time":
        definition = flow("timed_pause", wait(seconds=600), {"out": "done"})
    elif kind == "runs":
        await publish(rt, REVIEWED_CASE)
        definition = intake({"workflow": "case"})
    else:
        definition = flow("checked_pause", REVIEW, {"approve": "ok", "reject": "no"})
    outcome = await call_with_a_worker(rt, monkeypatch, definition, key="turn_1:call_1")
    assert outcome.ok is True and outcome.output.get("waitingFor") == kind, outcome.output
    # What the kernel holds a step on: a call that worked and whose run has not ended.
    assert bool(outcome.not_ended) is holds, f"a run that waits for {waits_for}: not_ended={outcome.not_ended!r}"


@pytest.mark.parametrize("ending", ["cancelled", "failed"])
async def test_a_step_whose_run_did_not_finish_says_how_it_ended(
    ending: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called = await started_with_no_worker("fails", stack, monkeypatch)
    model, _ = scripted([plan_call("doing", "todo"), Asked(called.tool, {})], "Not ready.")
    first = TurnRequest("t1", "r1", OPEN, [called.grant], user_turn=ASK)
    result = await replied(first, model, called)
    [(run, _)] = await runs_of(rt, called)
    if ending == "cancelled":
        with tenant_scope(LOCAL_TENANT):
            _, changed = await RunStore(EngineTransactions(rt.db)).cancel(run, reason="by_user")
        assert changed, "the run was cancelled while it was queued"
    else:
        await worked(rt)
    assert [status for _, status in await runs_of(rt, called)] == [ending]
    model, _ = scripted("Here is where it stands.")
    again = await replied(await next_message(result, called, rt, "Is it done?", after=first), model, called)
    title, state = shown(plan_part(again))[0]
    # Not on the planner yet for a cancelled run: read by name so the missing note fails the test with why.
    note = getattr(planner, {"cancelled": "RUN_CANCELLED", "failed": "RUN_FAILED"}[ending], None)
    assert note == {"cancelled": "its run was cancelled", "failed": "its run failed"}[ending], note
    assert (state, title.endswith(f": {note}")) == ("failed", True), f"step 1 after its run {ending}: {title!r} {state}"
