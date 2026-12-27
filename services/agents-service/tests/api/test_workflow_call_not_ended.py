"""A workflow called from chat whose run has not ended when the call answers, by failure mode: the plan's step that
made the call is ticked as done and the plan closed; the skill's step that made the call passes and the next step
runs; the next message reads the run as still going when it may have ended, or loses the line that says not to start
it again; a run that waits on a run it started is told as waiting for something outside; the model calls the
workflow again in the same reply and starts another run, or the call refused for it is stored as a failed call and
drawn "The tool call failed."; a repeated call, or a rerun after a review, passes the skill's step with no result."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

import pytest
from httpx import AsyncClient

from ops_agent_kernel import plan as planner
from ops_agent_kernel.events import ToolOutput, TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import ToolCall as Asked
from ops_agent_kernel.types import RanCall, ToolGrant, TurnRequest, TurnResult
from ops_agents.api import child_runs
from ops_agents.api.chat_history import history_entry
from ops_agents.api.child_runs import ChildRuns
from ops_agents.api.deps import Runtime
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_contracts.chat import ChatMessage, ToolCall
from ops_contracts.skill_run import called_as
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object
from tests.api.test_engine_workflow_tool import (
    call_with_a_worker,
    publish,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.engine.test_start_workflow import REVIEWED_CASE, intake
from tests.engine.test_wait_and_reminders import REVIEW, flow, wait
from tests.unit.test_plan_tool import SETTINGS, NoKnowledge, hint_title, plan_call, rows, scripted
from tests.unit.test_skill_steps_kernel import Script, agent, ended, program, run_of, stepped

Stack = tuple[AsyncClient, Runtime]
SEND = ToolGrant("send_report", "mail", "Sends the report.", "write", {"type": "object", "properties": {}})
# How a call that was refused before it ran is stored: the console hides a failed call whose error starts with this
# (apps/console/src/lib/tool-calls.ts, wasNotRun) and draws every other failed call "The tool call failed.".
NOT_RUN = "Not run:"


@dataclass
class Started:
    """A real workflow, and the kernel's tool port over it: a call of its tool starts the workflow and answers as a
    chat's call does; any other tool answers at once. `chat` is the conversation the calls are made in, when they are
    made in one; `asked` holds each call's arguments, newest last, and `sent` the time each message was sent."""

    workflow: str
    start: Callable[[str], Awaitable[ToolOutcome]]
    statuses: list[str] = field(default_factory=list[str])
    others: list[str] = field(default_factory=list[str])
    chat: str = "th_none"
    asked: list[Json] = field(default_factory=list[Json])
    sent: list[str] = field(default_factory=list[str])

    @property
    def tool(self) -> str:
        return called_as("workflow", self.workflow)

    @property
    def grant(self) -> ToolGrant:
        return ToolGrant(self.tool, "workflows", "Runs it.", "workflow", {"type": "object", "properties": {}})

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if tool != self.tool:
            self.others.append(tool)
            return ToolOutcome(True, {"sent": True})
        self.asked.append(arguments)
        outcome = await self.start(key)
        # A call refused before it ran names no run and no status.
        self.statuses.append(str(outcome.output.get("status")))
        return outcome


async def not_ended(run: str, stack: Stack, monkeypatch: pytest.MonkeyPatch) -> Started:  # noqa: F811
    _, rt = stack
    if run == "still going":
        report = flow("slow_report", wait(seconds=600), {"out": "done"})
        await publish(rt, report)
        monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)

        async def unworked(key: str) -> ToolOutcome:
            with tenant_scope(LOCAL_TENANT):
                return await ChildRuns(rt).run(
                    workflow=report.id, arguments={}, key=key, parent_thread_id="th_none", parent_run_id=None
                )

        return Started(report.id, unworked)
    review = flow("checked_report", REVIEW, {"approve": "ok", "reject": "no"})
    return Started(review.id, lambda key: call_with_a_worker(rt, monkeypatch, review, key=key))


def send_the_report(called: Started) -> TurnRequest:
    """A turn whose agent has a two-step skill: the workflow makes the report, then a tool sends it."""
    steps = program(
        {"do": "Make the report.", "use": {"kind": "workflow", "id": called.workflow}},
        {"do": "Send the report.", "use": {"kind": "tool", "id": SEND.name}},
    )
    skill = stepped("sk_report", 1, "Send a report", "send-a-report", steps)
    settings = agent([skill], max_tool_calls=None, max_steps=12)
    return TurnRequest("t1", "r1", settings, [called.grant, SEND], user_turn="Send the report.")


async def answered(req: TurnRequest, model: Script, called: Started) -> TurnResult:
    ports = KernelPorts(model=model.build(), tools=called, knowledge=NoKnowledge())
    last = [e async for e in run_turn(req, ports)][-1]
    assert isinstance(last, TurnFinished), last
    return last.result


def assert_still_on_step_1(result: TurnResult, called: Started) -> None:
    record = run_of(result)
    assert ended(record) == [], "the skill neither finished nor failed while the run goes on"
    assert record.running is not None and record.running.step == 1, record.running
    assert called.others == [], "step 2 ran before step 1's run ended"


async def test_a_plan_step_whose_run_is_still_going_is_not_ticked_and_the_plan_stays_open(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    model, _ = scripted([plan_call("doing", "todo"), Asked(called.tool, {})], "The report is not ready yet.")
    req = TurnRequest("t1", "r1", SETTINGS, [called.grant], user_turn="Make the report, then send it.")
    drawn: list[Json] = []
    last: object = None
    async for e in run_turn(req, KernelPorts(model=model, tools=called, knowledge=NoKnowledge())):
        if isinstance(e, ToolOutput) and e.call.tool == "plan" and e.call.view:
            drawn.append(json_object(copy.deepcopy(e.call.view["part"])))
        last = e
    assert isinstance(last, TurnFinished), last
    # The call worked and its run goes on: a call that failed leaves the same plan, and is another case.
    assert called.statuses == ["queued"], called.statuses
    assert [r.status for r in last.result.tool_calls if r.tool == called.tool] == ["ok"], last.result.tool_calls
    shown = [(hint_title(d), [s["state"] for s in rows(d)]) for d in drawn]
    assert ("Check the loan files", ["done", "running"]) not in shown, f"step 1 ticked on a run still going: {shown}"
    # The step waits on its run, not on the person and not on a failure: it is still being worked, the next not started.
    part = drawn[-1]
    assert shown[-1] == ("Check the loan files", ["running", "pending"]), shown
    assert "waiting for you" not in str(rows(part)[0]["title"]), rows(part)
    assert planner.from_part(part) is not None, "the next message goes on with the plan"


async def test_a_skill_step_whose_run_is_still_going_stays_the_current_step(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    model = Script(("switch_skill", {"slug": "send-a-report"}), (called.tool, {}), (SEND.name, {}), "Not ready yet.")
    result = await answered(send_the_report(called), model, called)
    # The call worked and its run goes on: a call that failed holds the step too, and is another case.
    assert called.statuses == ["queued"], called.statuses
    assert [r.status for r in result.tool_calls if r.tool == called.tool] == ["ok"], result.tool_calls
    assert_still_on_step_1(result, called)
    after = model.offered[2:]
    assert after and not any(SEND.name in tools for tools in after), f"step 2's tool was offered: {model.offered}"


async def test_a_second_call_with_other_inputs_starts_no_second_run(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    model = Script(
        ("switch_skill", {"slug": "send-a-report"}),
        (called.tool, {"customer": "Priya Natarajan"}),
        (called.tool, {"customer": "Tomas Okafor"}),
        "Not ready yet.",
    )
    result = await answered(send_the_report(called), model, called)
    assert called.statuses == ["queued"], f"runs started in one reply: {called.statuses}"
    assert called.tool in model.offered[1], model.offered
    after = model.offered[2:]
    assert after and not any(called.tool in tools for tools in after), f"offered again: {model.offered}"
    assert_still_on_step_1(result, called)


async def test_a_second_call_refused_in_the_same_reply_is_stored_as_a_call_that_was_not_run(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    model = Script(
        ("switch_skill", {"slug": "send-a-report"}),
        (called.tool, {"customer": "Priya Natarajan"}),
        (called.tool, {"customer": "Tomas Okafor"}),
        "Not ready yet.",
    )
    result = await answered(send_the_report(called), model, called)
    records = [r for r in result.tool_calls if r.tool == called.tool]
    assert [r.status for r in records] == ["ok", "error"], records
    said = str(json_object(records[1].output).get("error") or "")
    assert said.startswith(NOT_RUN), f"the refused call is drawn as a tool call that failed: {said!r}"


async def test_three_calls_in_one_model_step_start_one_run(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    calls = [(called.tool, {"customer": name}) for name in ("Priya Natarajan", "Tomas Okafor", "Mei Lin")]
    model = Script(("switch_skill", {"slug": "send-a-report"}), calls, "Not ready yet.")
    await answered(send_the_report(called), model, called)
    assert called.statuses == ["queued"], f"runs started in one model step: {called.statuses}"


async def test_the_same_call_twice_at_once_does_not_pass_the_step_with_no_result(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    # Both in one model step: the second waits for the first and is answered from its record.
    twice = [(called.tool, {"customer": "Priya Natarajan"})] * 2
    model = Script(("switch_skill", {"slug": "send-a-report"}), twice, (SEND.name, {}), "Not ready yet.")
    result = await answered(send_the_report(called), model, called)
    assert called.statuses == ["queued"], called.statuses
    assert_still_on_step_1(result, called)


async def test_a_rerun_after_a_review_does_not_pass_the_step_with_no_result(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended("still going", stack, monkeypatch)
    req = send_the_report(called)
    switch = ("switch_skill", {"slug": "send-a-report"})
    first = await answered(req, Script(switch, (called.tool, {}), "Not ready yet."), called)
    ran = [
        RanCall(r.key, r.tool, r.input_hash, r.output, r.not_ended) for r in first.tool_calls if r.tool == called.tool
    ]
    assert [bool(r.not_ended) for r in ran] == [True], ran
    model = Script(switch, (called.tool, {}), (SEND.name, {}), "Not ready yet.")
    again = await answered(replace(req, ran_calls=ran), model, called)
    assert called.statuses == ["queued"], f"the rerun started the run again: {called.statuses}"
    assert_still_on_step_1(again, called)


@pytest.mark.parametrize("run", ["still going", "waits for a review"])
async def test_the_next_message_reads_where_the_run_was_and_not_to_start_it_again(
    run: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended(run, stack, monkeypatch)
    outcome = await called.start("turn_1:call_1")

    def line(given: Json) -> str:
        """The call as the next turn's prompt holds it, from the reply that stored it."""
        call = ToolCall(
            id="c1",
            name=called.tool,
            server="workflows",
            input=given,
            output=outcome.output,
            status="success",
            duration_ms=1,
        )
        reply = ChatMessage(id="m2", role="assistant", content="Not ready yet.", at="t", tool_calls=[call])
        reads = history_entry(reply)["reads"]
        assert isinstance(reads, list) and len(reads) == 1, reads
        return str(reads[0])

    said = line({"customer": "Priya Natarajan"})
    assert not re.search(r"\bis still going|\bIt goes on|\bIt waits", said), said
    assert "when this call returned" in said and "may have ended since" in said, said
    assert said.index("Do not start it again") < said.index("when this call returned"), said
    # A long input takes most of the line, which is cut at its end.
    long: Json = {"customer": "x" * (500 - len(json.dumps({"customer": ""})))}
    assert "Do not start it again" in line(long), line(long)


async def test_a_run_that_waits_on_a_run_it_started_says_so(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    await publish(rt, REVIEWED_CASE)
    # Its own steps end at once; the run it started waits for a person.
    outcome = await call_with_a_worker(rt, monkeypatch, intake({"workflow": "case"}), key="turn_1:call_1")
    assert outcome.ok is True and outcome.output["status"] == "waiting", outcome.output
    assert outcome.output["waitingFor"] == "runs" and "reviewId" not in outcome.output, outcome.output
    told = str(outcome.for_model)
    assert "runs it started" in told and "outside" not in told, told
