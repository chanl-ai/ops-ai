"""The message after a reply whose workflow call answered before its run ended, by failure mode: an answer that made
no call closes the plan on a run nobody read, finishes the step after it, or hides that the run failed; the plan's
prompt says the person has answered a step that waits on a run; a skill held on the workflow's step never moves on
when the run ends, passes over a run that failed, or starts the workflow again with every message; the call refused
because the run goes on is stored as a failed call and drawn "The tool call failed."."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agent_kernel import plan as planner
from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import ToolCall as Asked
from ops_agent_kernel.types import TranscriptMessage, TurnRequest, TurnResult
from ops_agents.activities.catalog import load_catalog
from ops_agents.api import child_runs
from ops_agents.api.auth import Principal
from ops_agents.api.chat_history import history_entry
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_runs import WorkflowStarts
from ops_agents.graphs.common import _call_data  # pyright: ignore[reportPrivateUsage]
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.store.tables import engine_runs
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_service_kit.narrow import json_list, json_object
from tests.api.test_engine_workflow_tool import (
    publish,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_workflow_call_not_ended import (
    NOT_RUN,
    SEND,
    Started,
    answered,
    assert_still_on_step_1,
    send_the_report,
)
from tests.conftest import SEED
from tests.engine.test_wait_and_reminders import flow
from tests.engine.test_worker import CountingTools, drain, worker
from tests.unit.test_plan_tool import SETTINGS, NoKnowledge, hint_title, plan_call, rows, scripted
from tests.unit.test_skill_steps_kernel import Script, ended, run_of

Stack = tuple[AsyncClient, Runtime]
SWITCH = ("switch_skill", {"slug": "send-a-report"})
# How the workflow's run ends once a worker takes it: the parameters of its one End step.
ENDS: dict[str, Json] = {
    "finishes": {"outcome": "made"},
    "fails": {"outcome": "declined", "result": "failed"},
}


async def started_with_no_worker(
    ends: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Started:
    """A workflow that ends as `ends` says the moment a worker takes its run, called from a chat of the person's with
    no worker and no wait: every call answers with a run still queued, and the run goes on until `worked`."""
    _, rt = stack
    report = flow("report", {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ENDS[ends]}, {})
    await publish(rt, report)
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
    return await called_from_a_chat(report.id, stack)


def person() -> Principal:
    """Someone who may run the team's workflows: the person of the chat's turns."""
    return Principal(
        name="jane",
        email="jane@harborpine.example",
        team_id="local",
        tenant_id=LOCAL_TENANT,
        team_ids=("local",),
        role="builder",
        roles={"local": "builder"},
    )


async def called_from_a_chat(workflow: str, stack: Stack, chat: str | None = None) -> Started:  # noqa: F811
    """The tool port over the live `workflow`, its calls made with their own arguments in `chat`, else in a new
    chat."""
    client, rt = stack
    if chat is None:
        made = await client.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]})
        assert made.status_code == 201, made.text
        chat = str(made.json()["data"]["id"])
    asked = list[Json]()

    async def unworked(key: str) -> ToolOutcome:
        with tenant_scope(LOCAL_TENANT), acting_for(person()):
            return await ChildRuns(rt).run(
                workflow=workflow, arguments=asked[-1], key=key, parent_thread_id=chat, parent_run_id=None
            )

    return Started(workflow, unworked, chat=chat, asked=asked, sent=[now_iso()])


async def worked(rt: Runtime, saver: InMemorySaver | None = None) -> None:
    """A worker takes every queued run to its end or its pause, between two messages; `saver` holds the checkpoints a
    paused run goes on from."""
    tx, w = EngineTransactions(rt.db), worker(rt.db, CountingTools(), saver or InMemorySaver())
    w.host.ports.runs = WorkflowStarts(RunStore(tx), DefinitionStore(tx))
    with tenant_scope(LOCAL_TENANT):
        await drain(w)


async def runs_of(rt: Runtime, called: Started) -> list[tuple[str, str]]:
    """Every run of the workflow there is, as (id, status)."""
    async with rt.db.connect() as c:
        found = (await c.execute(engine_runs.select().where(engine_runs.c.workflow_id == called.workflow))).all()
    return [(str(r.id), str(r.status)) for r in found]


async def next_message(
    result: TurnResult, called: Started, rt: Runtime, text: str, *, after: TurnRequest
) -> TurnRequest:
    """The request of the message after the reply `result` to `after`, as the chat builds it: the reply is stored as
    a message from its call records and its running-skill record, and the next turn reads that message's history
    entry and the chat's runs as they stand now: those not ended, those ended since the message before was sent, and
    those the open plan's steps name."""
    reply = AssistantBuilder(
        load_catalog(SEED), MessageDraft(id="m", role="assistant", content=result.text, at=now_iso())
    )
    for record in result.tool_calls:
        reply.apply("tool_call", _call_data(record))
    if result.run is not None:
        reply.apply("skill_run", result.run.model_dump(mode="json", by_alias=True))
    entry = history_entry(reply.message)
    earlier_runs = await runs_of_the_chat(called, rt, json_object(entry.get("plan")))
    called.sent.append(now_iso())
    number = int(after.turn_id.removeprefix("t")) + 1
    said = [TranscriptMessage("user", after.user_turn or ""), TranscriptMessage("assistant", result.text)]
    changes: dict[str, Any] = {
        "turn_id": f"t{number}",
        "run_id": f"r{number}",
        "transcript": [*after.transcript, *said],
        "user_turn": text,
        "carried_plan": entry.get("plan"),
        "carried_run": result.run,
        "earlier_reads": entry.get("reads", []),
        "earlier_runs": earlier_runs,
    }
    return replace(after, **changes)


async def runs_of_the_chat(called: Started, rt: Runtime, plan: Json) -> list[Any]:
    """The chat's runs a turn is given, read as the turn's person: since the last message was sent, with the runs
    `plan`'s steps name."""
    named = [str(i) for step in json_list(plan.get("steps")) for i in json_list(json_object(step).get("runs"))]
    # Not on ChildRuns yet: read by name so the missing method fails the test with why, not the type check.
    read = getattr(ChildRuns(rt), "of_chat", None)
    assert read is not None, "the next message reads the chat's runs from the runs table (ChildRuns.of_chat)"
    with tenant_scope(LOCAL_TENANT), acting_for(person()):
        return list(await read(called.chat, since=called.sent[-1], ids=named))


async def replied(req: TurnRequest, model: ModelEndpoint, called: Started) -> TurnResult:
    last = [e async for e in run_turn(req, KernelPorts(model=model, tools=called, knowledge=NoKnowledge()))][-1]
    assert isinstance(last, TurnFinished), last
    return last.result


def plan_part(result: TurnResult) -> Json:
    """The plan as the reply shows it when it ends."""
    drawn = [r.view["part"] for r in result.tool_calls if r.tool == "plan" and r.view and "part" in r.view]
    assert drawn, f"the reply shows no plan: {[r.tool for r in result.tool_calls]}"
    return json_object(drawn[-1])


async def asked_is_it_done(
    ends: str,
    between: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TurnResult, list[str]]:
    """A plan whose first step calls the workflow and whose run goes on when the reply ends; then, with the run left
    going or worked to its end, "Is it done?" answered in words with no call. The second reply, and the instructions
    its model was given."""
    _, rt = stack
    called = await started_with_no_worker(ends, stack, monkeypatch)
    model, _ = scripted([plan_call("doing", "todo"), Asked(called.tool, {})], "The report is not ready yet.")
    first = TurnRequest("t1", "r1", SETTINGS, [called.grant], user_turn="Make the report, then send it.")
    result = await replied(first, model, called)
    assert called.statuses == ["queued"], called.statuses
    assert planner.from_part(plan_part(result)) is not None, "the plan is open after the first reply"
    if between == "worked":
        await worked(rt)
    model, seen = scripted("Here is where the report stands.")
    again = await replied(await next_message(result, called, rt, "Is it done?", after=first), model, called)
    assert [r.tool for r in again.tool_calls if r.tool == called.tool] == [], "the answer made no call"
    return again, seen


def shown(part: Json) -> list[tuple[str, str]]:
    return [(str(s["title"]), str(s["state"])) for s in rows(part)]


def assert_open(part: Json) -> None:
    assert not str(hint_title(part)).startswith("Did "), f"the plan closed: {hint_title(part)} {shown(part)}"
    assert planner.from_part(part) is not None, f"the next message has no plan to go on with: {shown(part)}"
    title, state = shown(part)[1]
    assert not title.endswith(planner.SKIPPED) and state != "done", f"step 2 was closed unworked: {shown(part)}"


async def test_an_answer_while_the_run_still_goes_leaves_the_plan_open(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    again, _ = await asked_is_it_done("finishes", "left going", stack, monkeypatch)
    part = plan_part(again)
    assert shown(part)[0][1] != "done", f"step 1 is done on a run that has not ended: {shown(part)}"
    assert_open(part)


async def test_an_answer_after_the_run_finished_ticks_its_step_and_not_the_one_after(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    again, _ = await asked_is_it_done("finishes", "worked", stack, monkeypatch)
    part = plan_part(again)
    assert shown(part)[0][1] == "done", f"step 1's run finished: {shown(part)}"
    assert_open(part)


async def test_an_answer_after_the_run_failed_shows_its_step_failed_and_the_plan_open(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    again, _ = await asked_is_it_done("fails", "worked", stack, monkeypatch)
    part = plan_part(again)
    assert shown(part)[0][1] == "failed", f"step 1's run failed: {shown(part)}"
    assert_open(part)


async def test_a_step_that_waits_on_a_run_is_not_told_as_answered_by_the_person(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, seen = await asked_is_it_done("finishes", "left going", stack, monkeypatch)
    assert "## Plan in progress" in seen[0], seen[0]
    assert "who has now answered" not in seen[0], seen[0]


async def held_on_the_workflow(
    ends: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Started, TurnRequest, TurnResult]:
    """The two-step skill after its first reply: step 1's workflow was called and its run goes on."""
    called = await started_with_no_worker(ends, stack, monkeypatch)
    first = send_the_report(called)
    result = await answered(first, Script(SWITCH, (called.tool, {}), "Not ready yet."), called)
    assert called.statuses == ["queued"], called.statuses
    assert_still_on_step_1(result, called)
    return called, first, result


async def test_a_skill_goes_on_to_its_next_step_once_the_run_finished_without_starting_it_again(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, first, result = await held_on_the_workflow("finishes", stack, monkeypatch)
    await worked(rt)
    req = await next_message(result, called, rt, "Is it done?", after=first)
    # The send needs no approval here: a write that waits for a person never reaches the tool, and is another case.
    req = replace(req, tools=[called.grant, replace(SEND, requires_approval=False)])
    again = await answered(req, Script((SEND.name, {}), "Sent."), called)
    assert called.others == [SEND.name], f"step 2's tool after step 1's run finished: {called.others}"
    assert ended(run_of(again)) == [("sk_report", "done", 2)], run_of(again)
    assert [status for _, status in await runs_of(rt, called)] == ["succeeded"], await runs_of(rt, called)


@pytest.mark.parametrize("inputs", [{}, {"customer": "Tomas Okafor"}], ids=["the same inputs", "other inputs"])
async def test_calling_the_workflow_again_in_the_next_message_starts_no_second_run(
    inputs: Json,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, first, result = await held_on_the_workflow("finishes", stack, monkeypatch)
    req = await next_message(result, called, rt, "Is it done?", after=first)
    again = await answered(req, Script((called.tool, inputs), "Not ready yet."), called)
    [(run, status)] = await runs_of(rt, called)
    assert status == "queued", status
    assert_still_on_step_1(again, called)
    if inputs:
        return
    # The same call reaches the workflow and is answered with the run the step already has.
    [record] = [r for r in again.tool_calls if r.tool == called.tool]
    assert (record.status, json_object(record.output).get("runId")) == ("ok", run), record


async def test_a_call_refused_in_the_next_message_is_stored_as_a_call_that_was_not_run(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, first, result = await held_on_the_workflow("finishes", stack, monkeypatch)
    req = await next_message(result, called, rt, "Is it done?", after=first)
    again = await answered(req, Script((called.tool, {"customer": "Tomas Okafor"}), "Not ready yet."), called)
    records = [r for r in again.tool_calls if r.tool == called.tool]
    assert [r.status for r in records] == ["error"], records
    said = str(json_object(records[0].output).get("error") or "")
    assert said.startswith(NOT_RUN), f"the refused call is drawn as a tool call that failed: {said!r}"


async def test_a_run_that_ends_after_a_reply_with_no_call_still_passes_its_step(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, first, result = await held_on_the_workflow("finishes", stack, monkeypatch)
    second = await next_message(result, called, rt, "Is it done?", after=first)
    waited = await answered(second, Script("Not yet."), called)
    assert_still_on_step_1(waited, called)
    await worked(rt)
    third = await next_message(waited, called, rt, "And now?", after=second)
    record = run_of(await answered(third, Script("The report is made."), called))
    [(run_id, _)] = await runs_of(rt, called)
    assert record.running is not None and record.running.step == 2, record.running
    passed = record.running.results["1"]
    assert passed.passed is True, passed
    assert json_object(passed.value).get("runId") == run_id and json_object(passed.value).get("status") == "finished", (
        passed.value
    )


async def test_a_run_that_failed_fails_its_step_as_a_failed_call_does(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, first, result = await held_on_the_workflow("fails", stack, monkeypatch)

    async def fails(key: str) -> ToolOutcome:
        return ToolOutcome(False, {"status": "failed", "error": "The workflow run failed."})

    # What the record reads when the call itself fails in a reply.
    in_a_reply = run_of(
        await answered(first, Script(SWITCH, (called.tool, {}), "It failed."), Started(called.workflow, fails))
    )
    assert in_a_reply.running is not None and in_a_reply.running.results["1"].passed is False, in_a_reply
    await worked(rt)
    req = await next_message(result, called, rt, "Is it done?", after=first)
    record = run_of(await answered(req, Script("It failed."), called))
    assert called.others == [], "step 2 ran after step 1's run failed"
    assert [status for _, status in await runs_of(rt, called)] == ["failed"], await runs_of(rt, called)
    assert record.running is not None, record
    step = record.running.results.get("1")
    assert step is not None and step.passed is False, f"step 1 did not take its run's failure: {record.running}"
    assert (ended(record), record.running.step, record.running.attempts) == (
        ended(in_a_reply),
        in_a_reply.running.step,
        in_a_reply.running.attempts,
    ), record


async def test_four_messages_that_each_call_the_workflow_start_one_run(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    called, req, result = await held_on_the_workflow("finishes", stack, monkeypatch)
    for _ in range(3):
        req = await next_message(result, called, rt, "Is it done?", after=req)
        result = await answered(req, Script((called.tool, {}), "Not ready yet."), called)
    assert len(await runs_of(rt, called)) == 1, f"runs after four messages: {await runs_of(rt, called)}"
