"""A plan whose first step calls a workflow that has not ended when, in the same reply, a write stops for approval, by
failure mode: the step's row loses the run it started at the pause, or after the approved write, so no later message
reads that run for the step; the approved reply closes the plan and ticks the step on a run still queued; the step
that waits on its run is drawn as failed while the reply waits for the approval."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from ops_agent_kernel import plan as planner
from ops_agent_kernel.testing import ToolCall as Asked
from ops_agent_kernel.types import Resume, TurnRequest, TurnResult
from ops_agents.api.deps import Runtime
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_list, json_object
from tests.api.test_engine_workflow_tool import stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_workflow_call_next_message import (
    assert_open,
    plan_part,
    replied,
    runs_of,
    shown,
    started_with_no_worker,
)
from tests.api.test_workflow_call_not_ended import SEND, Started
from tests.unit.test_plan_tool import SETTINGS, hint_title, plan_call, rows, scripted

Stack = tuple[AsyncClient, Runtime]


async def assert_one_run_still_queued(rt: Runtime, called: Started) -> None:
    assert called.statuses == ["queued"], f"the workflow was called once and its run goes on: {called.statuses}"
    assert [status for _, status in await runs_of(rt, called)] == ["queued"], await runs_of(rt, called)


async def paused_for_the_send(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Started, TurnResult]:
    """A two-step plan whose first step calls the workflow, its run still queued when the call answers; in the same
    reply the model asks for the send, a write that needs approval, and the reply stops there."""
    _, rt = stack
    called = await started_with_no_worker("finishes", stack, monkeypatch)
    model, _ = scripted([plan_call("doing", "todo"), Asked(called.tool, {})], [Asked(SEND.name, {})], "Not reached.")
    first = TurnRequest("t1", "r1", SETTINGS, [called.grant, SEND], user_turn="Make the report, then send it.")
    paused = await replied(first, model, called)
    assert paused.status == "interrupted" and paused.interrupt is not None, f"the reply did not pause: {paused.status}"
    assert [r.status for r in paused.tool_calls if r.tool == SEND.name] == ["gated"], paused.tool_calls
    assert called.others == [], f"the write ran before it was approved: {called.others}"
    await assert_one_run_still_queued(rt, called)
    return called, paused


async def approved(
    called: Started,
    paused: TurnResult,
    stack: Stack,  # noqa: F811
) -> TurnResult:
    """The reply after the person approved the send: the write runs once and the model answers in words, with the
    workflow's run still queued."""
    _, rt = stack
    assert paused.interrupt is not None
    model, _ = scripted("Sent.")
    go = Resume(paused.interrupt, "approved", approval_token="k")
    after = await replied(TurnRequest("t1", "r1", SETTINGS, [called.grant, SEND], resume=go), model, called)
    assert after.status != "interrupted", f"the approved reply paused again: {after.status}"
    assert called.others == [SEND.name], f"the approved write ran once: {called.others}"
    await assert_one_run_still_queued(rt, called)
    return after


def runs_named(part: Json) -> list[object]:
    """The runs the drawn plan's first step points to, which the next message reads for that step."""
    named = rows(part)[0].get("runIds")
    return list(json_list(named)) if isinstance(named, list) else []


@pytest.mark.parametrize("when", ["at the pause", "after the approved write"])
async def test_the_plan_step_still_names_the_run_that_goes_on(
    when: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, paused = await paused_for_the_send(stack, monkeypatch)
    [(run, _)] = await runs_of(rt, called)
    result = paused if when == "at the pause" else await approved(called, paused, stack)
    part = plan_part(result)
    assert runs_named(part) == [run], f"step 1's row does not name its run: {rows(part)}"
    back = planner.from_part(part)
    assert back is not None, f"the next message has no plan to read the run for: {shown(part)}"
    assert json_object(back["steps"][0]).get("runs") == [run], f"the plan read back lost the step's run: {back}"


async def test_the_approved_reply_leaves_the_plan_open_while_the_run_is_still_queued(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called, paused = await paused_for_the_send(stack, monkeypatch)
    part = plan_part(await approved(called, paused, stack))
    assert shown(part)[0][1] != "done", f"step 1 is done on a run that has not ended: {hint_title(part)} {shown(part)}"
    assert_open(part)


async def test_a_step_that_waits_on_its_run_is_not_drawn_failed_at_the_approval_pause(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, paused = await paused_for_the_send(stack, monkeypatch)
    part = plan_part(paused)
    # Left open: which state the step takes (it is still being worked) and where the words are drawn, on the step's
    # row or on the plan's title. Only that nothing failed, and that the person still reads what the reply waits for.
    assert shown(part)[0][1] != "failed", f"step 1 is drawn failed on a run that goes on: {shown(part)}"
    drawn = [str(hint_title(part)), *(title for title, _ in shown(part))]
    waits = planner.WAITS[planner.APPROVAL]
    assert any(waits in words for words in drawn), f"the plan does not say what it waits for: {drawn}"
