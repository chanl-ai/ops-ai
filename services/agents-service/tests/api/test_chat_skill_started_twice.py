"""The runs a skill's step starts in a chat, by failure mode: the skill is started again for another customer, in the
same reply or a later one, and the first start's run passes the new start's step or refuses its call; a step the skill
goes back to is passed by the run of the visit before; a failed run whose result is too long to keep is counted as
another failed attempt with the next message; a reply that failed after its run was written loses the run, so the step
starts it again; a step whose call met an open run nobody's step had waits for ever once that run ended, or a call no
step made takes the step's run away from it; one attempt starts two runs, or its own run does not pass it; the agent a
reply is handed over to starts the skill for another customer and its call is refused for the first agent's run. Driven
through the chat's routes on the real agent graph, workflow tool and runs table."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel.testing import ToolCall
from ops_agent_kernel.types import TurnRequest, TurnResult
from ops_agents.activities.catalog import SkillPinRule, SpecLoop
from ops_agents.api import child_runs
from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from ops_agents.graphs import agent_wrapper
from ops_agents.graphs.common import kernel_turn
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_contracts.skill_run import RESULT_MAX
from ops_engine.store import TERMINAL
from ops_engine.store.tables import engine_runs
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from tests.api.test_chat_workflow_runs import (
    AGENT,
    HELPER,
    TOOL,
    WORKFLOW,
    Desk,
    Down,
    Hold,
    Lines,
    calls,
    chat,
    desk,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    hold,
    messages,
    model,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    run_named,
    runs,
    say,
)
from tests.api.test_engine_workflow_tool import publish
from tests.api.test_workflow_call_next_message import person, worked
from tests.engine.test_wait_and_reminders import REVIEW, flow

SKILL = "sk_report"
# Step 2's tool: offered only once step 1 has passed.
SEND = "lookup_customer"
STEP_1: Json = {"do": "Make the customer's report.", "use": {"kind": "workflow", "id": WORKFLOW}}
STEP_2: Json = {"do": "Read the customer's record.", "use": {"kind": "tool", "id": SEND}}
PIN: Json = {
    "skillId": SKILL,
    "version": 1,
    "name": "Report on a customer",
    "slug": "report-on-a-customer",
    "useWhen": "Somebody asks for a customer's report.",
    "loading": "on_match",
    "instructions": "One customer at a time.",
}
START = [ToolCall("switch_skill", {"slug": PIN["slug"]})]
GIVE_UP = [ToolCall("exit", {"name": "failed", "reason": "Not needed now."})]
FIRST, SECOND = {"customer": "Priya Natarajan"}, {"customer": "Tomas Okafor"}
# A step 2 whose check never holds, and sends the skill back to step 1.
BACK_TO_1: Json = {
    "check": {"text": "result.cleared is true", "by": "rule"},
    "ifNot": {"action": "goto", "step": 1},
}


def report_for(customer: dict[str, str]) -> list[ToolCall]:
    return [ToolCall(TOOL, dict(customer))]


async def chat_with_the_skill(c: AsyncClient, rt: Runtime, **step_2: Any) -> str:
    """A chat whose agent has the skill, its step 2 changed by `step_2`."""
    steps = [STEP_1, {**STEP_2, **step_2}]
    hold(rt, AGENT, skills=[SkillPinRule.model_validate({**PIN, "steps": steps})])
    return await chat(c)


async def first_start(c: AsyncClient, rt: Runtime, model: Lines, thread: str, *then: list[ToolCall]) -> str:  # noqa: F811
    """The skill started for the first customer, whose step 1 started a run that goes on; that run's id."""
    model.then(START, report_for(FIRST), *then, "The report is not ready yet.")
    events = await say(c, thread, "Report on Priya Natarajan.")
    [(run, status)] = await runs(rt)
    assert (status, [run_named(x) for x in calls(events)]) == ("queued", [run]), calls(events)
    return run


async def first_start_over(c: AsyncClient, rt: Runtime, model: Lines, thread: str, run_is: str) -> str:  # noqa: F811
    """The first start, over, with its run open: waiting for a person after the skill finished, or still going after
    the skill was given up."""
    if run_is == "still going":
        return await first_start(c, rt, model, thread, GIVE_UP)
    await publish(rt, flow(WORKFLOW, REVIEW, {"approve": "ok", "reject": "no"}))
    run = await first_start(c, rt, model, thread)
    await worked(rt)
    assert await runs(rt) == [(run, "waiting")], await runs(rt)
    model.then([ToolCall(SEND, {"query": "C-1042"})], "It waits for a colleague.")
    events = await say(c, thread, "Go on.")
    assert [x["status"] for x in calls(events, SEND)] == ["success"], "a wait for a person passes step 1"
    return run


async def next_offered(c: AsyncClient, model: Lines, thread: str) -> set[str]:  # noqa: F811
    """The step's tools the model is offered as the next message starts: step 1's workflow, or step 2's tool."""
    model.then("Here is where it stands.")
    events = await say(c, thread, "Go on.")
    assert model.sent, f"the reply asked the model nothing: {events}"
    return model.sent[0][1] & {TOOL, SEND}


async def inputs(rt: Runtime) -> dict[str, Any]:
    async with rt.db.connect() as conn:
        found = (await conn.execute(engine_runs.select().where(engine_runs.c.workflow_id == WORKFLOW))).all()
    return {str(r.id): r.input for r in found}


@pytest.mark.parametrize("run_is", ["waiting for a person", "ended since"])
async def test_a_second_start_is_not_passed_by_the_first_starts_run(
    run_is: str,
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    left = "still going" if run_is == "ended since" else run_is
    run = await first_start_over(c, rt, model, thread, left)
    model.then(START, "Which account is it?")
    await say(c, thread, "Now report on Tomas Okafor.")
    if run_is == "ended since":
        await worked(rt)
    assert await runs(rt) == [(run, {"ended since": "succeeded"}.get(run_is, "waiting"))], await runs(rt)
    offered = await next_offered(c, model, thread)
    assert offered == {TOOL}, f"the second start's step 1 was passed by the first start's run: offered {offered}"


@pytest.mark.parametrize("run_is", ["waiting for a person", "still going"])
async def test_a_second_starts_call_gets_a_run_of_its_own_while_the_first_starts_run_is_open(
    run_is: str,
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    first = await first_start_over(c, rt, model, thread, run_is)
    model.then(START, report_for(SECOND), "The report is not ready yet.")
    events = await say(c, thread, "Now report on Tomas Okafor.")
    [call] = calls(events)
    assert call["status"] == "success", f"the second start's call was refused: {call['output']}"
    made = {run: given for run, given in (await inputs(rt)).items() if run != first}
    assert list(made) == [run_named(call)], f"the call is answered with a run of its own: {made} {call['output']}"
    assert [given["customer"] for given in made.values()] == [SECOND["customer"]], made


async def test_one_attempt_holds_one_run_at_a_time_and_is_passed_by_it_when_it_ends(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    run = await first_start(c, rt, model, thread)
    model.then(report_for(SECOND), "One at a time.")
    events = await say(c, thread, "And Tomas Okafor?")
    assert [x["status"] for x in calls(events)] == ["failed"], f"other inputs while the run is open: {calls(events)}"
    assert await runs(rt) == [(run, "queued")], f"one step started a second run: {await runs(rt)}"
    await worked(rt)
    offered = await next_offered(c, model, thread)
    assert offered == {SEND}, f"the step's own run ended and did not pass it: offered {offered}"


@pytest.mark.parametrize("called_in", ["that reply", "the next reply"])
async def test_a_second_start_in_one_reply_gets_a_run_of_its_own(
    called_in: str,
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    again = [START, report_for(SECOND)] if called_in == "that reply" else [START]
    model.then(START, report_for(FIRST), GIVE_UP, *again, "The reports are not ready yet.")
    events = await say(c, thread, "Report on Priya Natarajan, no, on Tomas Okafor.")
    first = run_named(calls(events)[0])
    if called_in == "the next reply":
        model.then(report_for(SECOND), "The report is not ready yet.")
        events = await say(c, thread, "Go on.")
    call = calls(events)[-1]
    assert call["input"] == SECOND, call
    assert call["status"] == "success", f"the second start's call was refused: {call['output']}"
    made = {run: given for run, given in (await inputs(rt)).items() if run != first}
    assert list(made) == [run_named(call)], f"the call is answered with a run of its own: {made} {call['output']}"


async def test_a_second_start_in_one_reply_is_not_passed_by_the_first_starts_run(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    await first_start(c, rt, model, thread, GIVE_UP, START)
    await worked(rt)
    offered = await next_offered(c, model, thread)
    assert offered == {TOOL}, f"the second start's step 1 was passed by the first start's run: offered {offered}"


async def test_the_skill_started_by_the_agent_handed_to_gets_a_run_of_its_own(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    pin = SkillPinRule.model_validate({**PIN, "steps": [STEP_1, STEP_2]})
    hold(rt, AGENT, skills=[pin], loop=SpecLoop(kind="swarm"), handoffs=[HELPER])
    hold(rt, HELPER, SEND, skills=[pin])
    thread = await chat(c)
    # A step that waits for its run lets no other tool be called, so the first agent leaves the skill to hand over.
    hand = [ToolCall("hand_over", {"agentId": HELPER, "message": "Report on Tomas Okafor."})]
    # The second agent reads a profile first, so its workflow call is at another place in its turn than the first
    # agent's and has another key.
    read = [ToolCall("get_customer_profile", {"customerId": "C-1042"})]
    second = [read, START, report_for(SECOND), "The second report is not ready yet."]
    model.then(START, report_for(FIRST), GIVE_UP, hand, "A colleague takes over.", *second)
    events = await say(c, thread, "Report on Priya Natarajan, then have a colleague report on Tomas Okafor.")
    assert [e["to"] for e in events if e["type"] == "handoff"] == [HELPER], events
    assert [x["input"] for x in calls(events)] == [FIRST, SECOND], calls(events)
    one, two = calls(events)
    assert one["status"] == "success" and run_named(one), one
    assert two["status"] == "success", f"the call of the agent handed to was refused: {two['output']}"
    given = {run: made["customer"] for run, made in (await inputs(rt)).items()}
    wanted = {run_named(one): FIRST["customer"], run_named(two): SECOND["customer"]}
    assert given == wanted, f"each agent's call has a run of its own: {given}"


async def test_a_step_gone_back_to_is_not_passed_by_the_run_of_the_visit_before(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt, **BACK_TO_1)
    # The run waits for a person: step 1 passes on it, and it is still open with the message after.
    run = await first_start_over(c, rt, model, thread, "waiting for a person")
    assert model.sent[-1][1] & {TOOL, SEND} == {TOOL}, "step 2's check failed and the skill went back to step 1"
    offered = await next_offered(c, model, thread)
    assert await runs(rt) == [(run, "waiting")], await runs(rt)
    assert offered == {TOOL}, f"step 1 was passed again by the run of the visit before: offered {offered}"


async def failed_with(rt: Runtime, error: str) -> None:
    """Fails the workflow's run with `error` as soon as there is one, as the runner writes it: in one statement."""
    t = engine_runs
    while True:
        async with rt.db.begin() as conn:
            mine = (t.c.workflow_id == WORKFLOW) & t.c.status.not_in(TERMINAL)
            ended = {"status": "failed", "error": error, "finished_at": now_iso(), "updated_at": now_iso()}
            if (await conn.execute(t.update().where(mine).values(**ended))).rowcount:
                return
        await asyncio.sleep(0.05)


async def test_a_failed_run_with_a_long_result_is_one_failed_attempt_however_many_messages_follow(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    model.then(START, report_for(FIRST), "The report failed.")
    # The run fails while its call waits, so the reply counts the attempt itself. Step 1 is tried once more and then
    # the skill ends, which is how a second count shows.
    with monkeypatch.context() as waits:
        waits.setattr(child_runs, "ENGINE_WAIT_SECONDS", 30.0)
        failing = asyncio.create_task(failed_with(rt, "x" * (RESULT_MAX + 500)))
        [call] = calls(await say(c, thread, "Report on Priya Natarajan."))
        await asyncio.wait_for(failing, 5)
    assert call["status"] == "failed" and run_named(call), call
    offered = [await next_offered(c, model, thread) for _ in range(2)]
    assert offered == [{TOOL}, {TOOL}], f"one failed run was counted as two attempts of step 1: offered {offered}"


@pytest.mark.parametrize("fails", ["a model error", "the time limit"])
async def test_a_run_whose_reply_then_failed_still_passes_its_step(
    fails: str,
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)

    async def short(node: str, req: TurnRequest, *rest: Any, **named: Any) -> TurnResult:
        return await kernel_turn(node, replace(req, deadline_seconds=3.0), *rest, **named)

    with monkeypatch.context() as limited:
        if fails == "the time limit":
            limited.setattr(agent_wrapper, "kernel_turn", short)
        # The model fails, or never answers, on the request after the workflow's call.
        model.then(START, report_for(FIRST), Down() if fails == "a model error" else Hold([]))
        await say(c, thread, "Report on Priya Natarajan.")
    failed = (await messages(c, thread))[-1]
    assert failed["role"] == "assistant" and failed.get("error"), f"the reply did not fail: {failed}"
    [(run, status)] = await runs(rt)
    assert status == "queued", status
    await worked(rt)
    offered = await next_offered(c, model, thread)
    assert offered == {SEND}, f"after {fails} the step lost the run it started: offered {offered}"
    assert await runs(rt) == [(run, "succeeded")], f"a second run was started: {await runs(rt)}"


async def test_a_step_takes_over_the_open_run_its_call_meets(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    # A helper agent runs no skill: its call is a plain one, in the same chat.
    ask = {"question": f'call {TOOL} {{"customer": "{FIRST["customer"]}"}}'}
    model.then([ToolCall(f"agent__{HELPER}", ask)], "The helper started the report.")
    await say(c, thread, "Have the report on Priya Natarajan made.")
    [(run, _)] = await runs(rt)
    model.then(START, report_for(FIRST), "The report is not ready yet.")
    [call] = calls(await say(c, thread, "Now go through it step by step."))
    assert (call["status"], run_named(call)) == ("success", run), f"the step's call did not meet the run: {call}"
    assert await runs(rt) == [(run, "queued")], await runs(rt)
    await worked(rt)
    offered = await next_offered(c, model, thread)
    assert offered == {SEND}, f"the run the step's call met has ended and the step still waits: offered {offered}"


async def test_a_plain_call_that_meets_a_steps_open_run_leaves_it_to_the_step(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    thread = await chat_with_the_skill(c, rt)
    run = await first_start(c, rt, model, thread)
    # Through the workflow port: while a step names its tool, no route lets the chat make a call outside the step.
    with tenant_scope(LOCAL_TENANT), acting_for(person()):
        met = await ChildRuns(rt).run(
            workflow=WORKFLOW, arguments=dict(FIRST), key="plain:call_1", parent_thread_id=thread, parent_run_id=None
        )
    assert (met.ok, met.output.get("runId")) == (True, run), f"the plain call did not meet the run: {met.output}"
    await worked(rt)
    offered = await next_offered(c, model, thread)
    assert offered == {SEND}, f"the plain call took the step's run away from it: offered {offered}"
