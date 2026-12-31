"""A chat and the workflow runs its replies start, through the chat's own routes on the real agent graph, the real
workflow tool and the runs table, by failure mode: the reply that started a run ended at an approval, a refusal, a
question, a Stop or its time limit, and the same call in the next message starts a second run; the call cut off by the
time limit is stored as never run though its run exists; a run that ended while the reply waited for an approval is
not read when the reply goes on; an agent that writes no plan, a reply made again, a chat past twenty messages or a
helper agent's call each lose the run and start another; a call the person asks for again after the run ended, or with
other inputs, or in another chat, is answered with somebody else's run; a run that waits for a person is told to the
model as finished. Two same calls at one moment are in test_same_call_at_one_moment.py, on both databases."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass, field, replace
from typing import Any, cast

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall, last_user_text, system_text, tool_names
from ops_agent_kernel.types import TurnRequest, TurnResult
from ops_agents.activities.tools import LocalToolExecutor
from ops_agents.api import child_runs
from ops_agents.api.deps import Runtime
from ops_agents.graphs import agent_wrapper
from ops_agents.graphs.common import kernel_turn
from ops_engine.store.tables import engine_runs
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_engine_workflow_tool import publish
from tests.api.test_workflow_call_next_message import ENDS, worked
from tests.conftest import SEED, FakeGraphModels, decide, empty_engine, sse_events, started
from tests.engine.test_wait_and_reminders import REVIEW, flow
from tests.unit.test_plan_tool import plan_call

Desk = tuple[AsyncClient, Runtime]
AGENT, HELPER = "ag_dispute", "ag_branch"
WORKFLOW = "report"
TOOL = f"workflow__{WORKFLOW}"
# A two-step plan whose first step is being worked: the workflow's call is made under it.
PLAN = plan_call("doing", "todo")
CALL = [PLAN, ToolCall(TOOL, {})]
# A write of the agent's that waits for somebody's approval.
WRITE = ToolCall("request_document", {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"})
QUESTION: Json = {"question": "Who gets it?", "fields": [{"key": "who", "label": "Who", "type": "text"}]}
NOT_RUN = "Not run:"
# What follows the workflow's call in the reply that started the run, by how that reply ends.
ENDINGS = ("an approval", "a refusal", "a question", "a Stop")


@dataclass
class Hold:
    """A model answer that is given only once `release` is set; `reached` says the model was asked for it."""

    answer: list[ToolCall]
    reached: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)


class Down:
    """The model provider fails on this request and on every one after it, until the next message's lines."""


Line = list[ToolCall] | str | Hold | Down


@dataclass
class Lines:
    """The scripted model of a chat: each model call of a reply takes the next line (tool calls, or the words it ends
    on). A change refused for want of a plan is made again under PLAN, as a model told so does. With no line left, and
    for a call that offers no tools (what the chat learns, a summary), the suite's own script answers. `sent` holds
    each request since the last `then`, oldest first, as (its instructions, the tools it offers)."""

    queue: list[Line] = field(default_factory=list[Line])
    inner: Any = None
    sent: list[tuple[str, set[str]]] = field(default_factory=list[tuple[str, set[str]]])

    def then(self, *lines: Line) -> None:
        self.queue[:] = lines
        self.sent.clear()

    def __call__(self, messages: list[Json], tools: list[Json]) -> Answer | Awaitable[Answer]:
        if not tools or last_user_text(messages).startswith("<remember>"):
            return cast(Answer, self.inner(messages, tools))
        self.sent.append((system_text(messages), set(tool_names(tools))))
        if refused := conftest.plan_first_refused(messages):
            return Reply(tool_calls=[PLAN, *refused])
        if not self.queue or last_user_text(messages).startswith("call "):
            # A helper agent's turn: its question names the call it makes.
            return cast(Answer, self.inner(messages, tools))
        if isinstance(self.queue[0], Down):
            raise RuntimeError("the model provider is down")
        line = self.queue.pop(0)
        assert not isinstance(line, Down)
        if isinstance(line, Hold):
            return self._held(line)
        return line if isinstance(line, str) else Reply(tool_calls=line)

    async def _held(self, line: Hold) -> Answer:
        line.reached.set()
        await line.release.wait()
        return Reply(tool_calls=line.answer)


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Lines:
    lines = Lines(inner=conftest.scripted)
    monkeypatch.setattr(conftest, "scripted", lines)
    return lines


@pytest.fixture
async def desk(database_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Desk]:
    """The service on empty tables with a live one-step workflow no worker takes: a call of it answers at once with a
    run still queued, and the run goes on until `worked`. The chat's agent and a helper agent hold it as a tool."""
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with empty_engine(database_url) as engine, started(engine, settings, FakeGraphModels()) as (app, c):
        rt = cast(Runtime, app.state.runtime)
        end = {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ENDS["finishes"]}
        await publish(rt, flow(WORKFLOW, end, {}))
        monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
        hold(rt, AGENT, f"workflow:{WORKFLOW}", f"agent:{HELPER}")
        hold(rt, HELPER, f"workflow:{WORKFLOW}")
        yield c, rt


def hold(rt: Runtime, agent: str, *tools: str, **more: Any) -> None:
    """The agent holds `tools` too, and enough tool calls for a reply of several."""
    at = next(i for i, a in enumerate(rt.catalog.agents) if a.id == agent)
    was = rt.catalog.agents[at]
    rt.catalog.agents[at] = was.model_copy(update={"tools": [*was.tools, *tools], "max_tool_calls": 12, **more})


async def chat(c: AsyncClient, agent: str = AGENT) -> str:
    made = await c.post("/chat/threads", json={"agentId": agent, "kbIds": []})
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["id"])


async def say(c: AsyncClient, thread: str, text: str, **body: Any) -> list[dict[str, Any]]:
    """One message of the person's, and the frames of its reply."""
    res = await c.post(
        f"/chat/threads/{thread}/messages", json={"content": text, **body}, headers={"Accept": "text/event-stream"}
    )
    assert res.status_code == 200, res.text
    return sse_events(res.text)


def calls(events: list[dict[str, Any]], tool: str = TOOL) -> list[dict[str, Any]]:
    """The reply's finished calls of `tool`."""
    return [e["call"] for e in events if e["type"] == "tool_end" and e["call"]["name"] == tool]


def run_named(call: dict[str, Any]) -> object:
    """The run a finished call's answer names; None when it names none."""
    output = call.get("output")
    return cast(dict[str, Any], output).get("runId") if isinstance(output, dict) else None


def card(events: list[dict[str, Any]], kind: str) -> tuple[str, dict[str, Any]]:
    """The reply's one card of `kind`, as (the route its answer goes to, the card)."""
    found = [e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == kind]
    assert len(found) == 1, f"the reply shows one {kind} card: {[e['type'] for e in events]}"
    return f"/messages/{events[0]['messageId']}/widgets/{found[0]['id']}/actions", found[0]


async def runs(rt: Runtime) -> list[tuple[str, str]]:
    """Every run of the workflow there is, as (id, status), oldest first."""
    async with rt.db.connect() as conn:
        found = (await conn.execute(engine_runs.select().where(engine_runs.c.workflow_id == WORKFLOW))).all()
    return [(str(r.id), str(r.status)) for r in sorted(found, key=lambda r: str(r.created_at))]


async def started_one(c: AsyncClient, rt: Runtime, model: Lines, thread: str, *after: list[ToolCall] | str) -> str:
    """The chat's first message, whose reply plans, calls the workflow and goes on as `after` says. The run's id."""
    model.then(CALL, *(after or ("The report is not ready yet.",)))
    events = await say(c, thread, "Make the report, then send it.")
    [(run, status)] = await runs(rt)
    assert status == "queued" and [run_named(x) for x in calls(events)] == [run], calls(events)
    return run


async def assert_the_same_call_meets(c: AsyncClient, rt: Runtime, model: Lines, thread: str, run: str) -> None:
    """The next message makes the same call: no second run, and its answer is the run the chat already has."""
    model.then([ToolCall(TOOL, {})], "The report is not ready yet.")
    events = await say(c, thread, "Is it done?")
    assert await runs(rt) == [(run, "queued")], f"the same call started another run: {await runs(rt)}"
    answered = [(x["status"], run_named(x)) for x in calls(events)]
    assert answered == [("success", run)], f"the same call was not answered with the chat's run: {calls(events)}"


async def stopped_after_the_call(c: AsyncClient, model: Lines, thread: str) -> None:
    """The first message's reply, stopped by the person once the workflow's call has answered."""
    # Held on the model call after the workflow's answer; the read it then asks for is the call a Stop keeps from
    # running.
    held = Hold([ToolCall("lookup_customer", {"query": "C-1042"})])
    model.then(CALL, held)
    sending = asyncio.create_task(say(c, thread, "Make the report, then send it."))
    await asyncio.wait_for(held.reached.wait(), 30)
    listed = (await c.get(f"/v1/threads/{thread}/runs")).json()["data"]
    [running] = [r["runId"] for r in listed if r["status"] == "running"]
    stop = await c.post(f"/v1/threads/{thread}/runs/{running}/cancel")
    assert stop.status_code == 200, stop.text
    held.release.set()
    await asyncio.wait_for(sending, 30)
    replies = [m for m in await messages(c, thread) if m["role"] == "assistant"]
    assert replies[-1].get("stopped") is True, f"the reply was not stopped: {replies[-1:]}"


def stored_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], message.get("toolCalls") or [])


async def messages(c: AsyncClient, thread: str) -> list[dict[str, Any]]:
    read = await c.get(f"/chat/threads/{thread}")
    assert read.status_code == 200, read.text
    return cast(list[dict[str, Any]], read.json()["data"]["messages"])


@pytest.mark.parametrize("ending", ENDINGS)
async def test_the_same_call_after_the_starting_reply_ended_meets_its_run(
    ending: str, desk: Desk, model: Lines
) -> None:
    c, rt = desk
    thread = await chat(c)
    if ending == "a Stop":
        await stopped_after_the_call(c, model, thread)
        [(run, _)] = await runs(rt)
    elif ending == "a question":
        model.then(CALL, [ToolCall("ask_person", QUESTION)])
        url, _ = card(await say(c, thread, "Make the report, then send it."), "form")
        [(run, _)] = await runs(rt)
        answer = await c.post(f"/chat/threads/{thread}{url}", json={"type": "submit", "values": {"who": "Ana"}})
        assert answer.status_code == 200, answer.text
    else:
        model.then(CALL, [WRITE], "Answered.")
        url, _ = card(await say(c, thread, "Make the report, then send it."), "approval")
        [(run, _)] = await runs(rt)
        decision = {"type": "approve"} if ending == "an approval" else {"type": "reject", "reason": "Not now."}
        decided = await c.post(f"/chat/threads/{thread}{url}", json=decision)
        assert decided.status_code == 200, decided.text
    assert await runs(rt) == [(run, "queued")], f"the run as the reply left it: {await runs(rt)}"
    await assert_the_same_call_meets(c, rt, model, thread, run)


async def test_a_call_cut_off_by_the_reply_time_limit_is_stored_as_started_and_met_by_the_next_message(
    desk: Desk, model: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt = desk
    thread = await chat(c)

    async def short(node: str, req: TurnRequest, *rest: Any, **named: Any) -> TurnResult:
        return await kernel_turn(node, replace(req, deadline_seconds=1.5), *rest, **named)

    with monkeypatch.context() as limited:
        # The reply may take 1.5 seconds and its call waits 30 for a run nobody works: the limit ends the wait.
        limited.setattr(agent_wrapper, "kernel_turn", short)
        limited.setattr(child_runs, "ENGINE_WAIT_SECONDS", 30.0)
        model.then(CALL, "Not reached.")
        await say(c, thread, "Make the report, then send it.")
    found = await runs(rt)
    assert len(found) == 1, f"the call started its run before the reply was cut off: {found}"
    stored = [x for m in await messages(c, thread) for x in stored_calls(m) if x["name"] == TOOL]
    assert len(stored) == 1, stored
    output = stored[0].get("output")
    said = str(cast(dict[str, Any], output).get("error") or "") if isinstance(output, dict) else str(output or "")
    assert not said.startswith(NOT_RUN), f"a call whose run exists is stored as never run: {stored[0]}"
    await assert_the_same_call_meets(c, rt, model, thread, found[0][0])


def plan_of(message: dict[str, Any]) -> list[tuple[str, str]]:
    """The steps of the plan a message draws."""
    parts = cast(list[dict[str, Any]], message.get("parts") or [])
    return [(r["title"], r["state"]) for p in parts if p["id"] == "wp_plan" for r in p["data"]]


async def test_a_step_whose_change_failed_is_settled_by_the_message_after_its_run_ended(
    desk: Desk, model: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unanswered(_self: LocalToolExecutor, _tool: str, _arguments: Json, **_: Any) -> ToolOutcome:
        return ToolOutcome(False, {"error": {"code": "UPSTREAM_TIMEOUT", "message": "No answer."}})

    monkeypatch.setattr(LocalToolExecutor, "execute", unanswered)
    c, rt = desk
    thread = await chat(c)
    model.then(CALL, [WRITE], "It did not go through.")
    await say(c, thread, "Make the report, then send it.")
    await decide(c, thread)
    steps = [plan_of((await messages(c, thread))[-1])]
    for text in ("Is it done?", "And now?"):
        model.then("Here is where it stands.")
        await say(c, thread, text)
        steps.append(plan_of((await messages(c, thread))[-1]))
        await worked(rt)
    going = [("Step 1: not finished", "running"), ("Step 2", "pending")]
    assert steps == [going, going, [("Step 1: not finished", "failed"), ("Step 2", "pending")]], steps


@pytest.mark.parametrize(
    ("ends", "decisions", "wanted"),
    [
        ("finishes", ["approved"], ("Step 1", "done")),
        ("fails", ["approved"], ("Step 1: its run failed", "failed")),
        ("finishes", ["rejected"], ("Step 1: not approved", "failed")),
        ("finishes", ["approved", "rejected"], None),
    ],
    ids=["it finished", "it failed", "it finished, then a decline", "it finished before the second of two decisions"],
)
async def test_a_run_that_ended_while_the_reply_waited_for_an_approval_is_read_when_it_goes_on(
    ends: str,
    *,
    decisions: list[str],
    wanted: tuple[str, str] | None,
    database_url: str,
    model: Lines,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with empty_engine(database_url) as engine, started(engine, settings, FakeGraphModels()) as (app, c):
        rt = cast(Runtime, app.state.runtime)
        end = {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ENDS[ends]}
        await publish(rt, flow(WORKFLOW, end, {}))
        monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
        hold(rt, AGENT, f"workflow:{WORKFLOW}")
        thread = await chat(c)
        other = ToolCall(WRITE.name, {**WRITE.arguments, "document": "photo ID"})
        model.then(CALL, [WRITE, other][: len(decisions)], "Answered.")
        await say(c, thread, "Make the report, then send it.")
        for decision in decisions[:-1]:
            await decide(c, thread, decision)
        await worked(rt)
        [(_, status)] = await runs(rt)
        assert status == {"finishes": "succeeded", "fails": "failed"}[ends], status
        await decide(c, thread, decisions[-1])
        after = plan_of((await messages(c, thread))[-1])
    assert after[:1] == ([wanted] if wanted else []), f"the plan after the last decision, its run {status}: {after}"


# What the next message's call is, as (a worker ended the run before it, its inputs, the runs there are after it).
CASES: dict[str, tuple[bool, Json, int]] = {
    "the same call while the run goes on": (False, {}, 1),
    "the same call after the run ended": (True, {}, 2),
    "other inputs while the run goes on": (False, {"customer": "Tomas Okafor"}, 2),
}


@pytest.mark.parametrize("loop", ["plans", "writes no plan"])
@pytest.mark.parametrize("case", list(CASES))
async def test_a_call_in_the_next_message_starts_a_run_only_when_it_is_another_call(
    case: str, loop: str, desk: Desk, model: Lines
) -> None:
    c, rt = desk
    worked_between, inputs, wanted = CASES[case]
    if loop == "writes no plan":
        at = next(a for a in rt.catalog.agents if a.id == AGENT)
        hold(rt, AGENT, loop=at.loop.model_copy(update={"kind": "single"}))
    thread = await chat(c)
    model.then([ToolCall(TOOL, {})] if loop == "writes no plan" else CALL, "The report is not ready yet.")
    await say(c, thread, "Make the report.")
    [(first, _)] = await runs(rt)
    if worked_between:
        await worked(rt)
    model.then([ToolCall(TOOL, inputs)], "Here is where it stands.")
    events = await say(c, thread, "Make it again." if wanted == 2 else "Is it done?")
    found = await runs(rt)
    assert len(found) == wanted, f"{case}: {found}"
    answered = [(x["status"], run_named(x)) for x in calls(events)]
    assert answered == [("success", found[-1][0])], f"{case}: the call was not answered with its run: {calls(events)}"
    assert found[0][0] == first


async def test_a_reply_made_again_meets_the_run_the_first_one_started(desk: Desk, model: Lines) -> None:
    c, rt = desk
    thread = await chat(c)
    run = await started_one(c, rt, model, thread)
    reply = (await messages(c, thread))[-1]["id"]
    model.then(CALL, "The report is not ready yet.")
    events = await say(c, thread, "", regenerate=reply)
    assert await runs(rt) == [(run, "queued")], f"the reply made again started another run: {await runs(rt)}"
    assert [run_named(x) for x in calls(events)] == [run], calls(events)


async def test_a_chat_past_twenty_messages_still_meets_its_run(desk: Desk, model: Lines) -> None:
    c, rt = desk
    thread = await chat(c)
    run = await started_one(c, rt, model, thread)
    for _ in range(10):
        model.then("Noted.")
        await say(c, thread, "Thanks.")
    assert len(await messages(c, thread)) == 22
    await assert_the_same_call_meets(c, rt, model, thread, run)


async def test_a_run_a_helper_agent_started_is_met_by_the_chat_that_asked_the_helper(desk: Desk, model: Lines) -> None:
    c, rt = desk
    thread = await chat(c)
    # The helper's own model call is answered by the suite's script, which makes the call its question names.
    ask = {"question": f"call {TOOL} {{}}"}
    model.then([PLAN, ToolCall(f"agent__{HELPER}", ask)], "The helper started the report.")
    events = await say(c, thread, "Have the report made.")
    found = await runs(rt)
    assert len(found) == 1, f"the helper started the workflow once: {found} {[e['type'] for e in events]}"
    await assert_the_same_call_meets(c, rt, model, thread, found[0][0])


async def test_the_same_call_in_another_chat_gets_a_run_of_its_own(desk: Desk, model: Lines) -> None:
    c, rt = desk
    first = await started_one(c, rt, model, await chat(c))
    model.then(CALL, "The report is not ready yet.")
    events = await say(c, await chat(c), "Make the report, then send it.")
    found = await runs(rt)
    assert len(found) == 2 and found[0][0] == first, f"another chat was answered with this chat's run: {found}"
    assert [run_named(x) for x in calls(events)] == [found[1][0]], calls(events)


async def waiting_for_a_person(c: AsyncClient, rt: Runtime, model: Lines) -> tuple[str, str, InMemorySaver]:
    """A chat whose first reply started, under its plan's step 1, a run that then stops at a review: the chat, the run,
    and the checkpoints the run goes on from."""
    await publish(rt, flow(WORKFLOW, REVIEW, {"approve": "ok", "reject": "no"}))
    thread, saver = await chat(c), InMemorySaver()
    run = await started_one(c, rt, model, thread)
    await worked(rt, saver)
    assert await runs(rt) == [(run, "waiting")], await runs(rt)
    return thread, run, saver


def told_of_the_run(model: Lines) -> str:
    """The line on the workflow's run in the instructions the last message's first model request was sent."""
    lines = [x for x in model.sent[0][0].splitlines() if x.startswith(f"- {TOOL}: its run")]
    assert len(lines) == 1, f"the model is told of the run once: {lines}"
    return lines[0]


# "finished" as a claim; the run's own note may say that it had not finished.
SAYS_FINISHED = re.compile(r"(?<!not )\bfinished\b")


async def test_a_run_that_waits_for_a_person_is_told_as_waiting_and_still_passes_its_step(
    desk: Desk, model: Lines
) -> None:
    c, rt = desk
    thread, _, _ = await waiting_for_a_person(c, rt, model)
    model.then("It waits for a colleague.")
    await say(c, thread, "Is it done?")
    parts = cast(list[dict[str, Any]], (await messages(c, thread))[-1].get("parts") or [])
    plans = [p for p in parts if p["id"] == "wp_plan"]
    assert plans and plans[-1]["data"][0]["state"] == "done", f"a wait for a person passes the step: {plans}"
    line = told_of_the_run(model)
    assert SAYS_FINISHED.search(line) is None, f"a run that waits for a person is told as finished: {line}"
    assert "has not ended" in line, f"the model is not told that the run has not ended: {line}"
    assert re.search(r"\bwait\w* for a person", line), f"the model is not told what the run waits for: {line}"


async def test_a_run_is_told_as_finished_once_the_person_answered_and_it_ended(desk: Desk, model: Lines) -> None:
    c, rt = desk
    thread, run, saver = await waiting_for_a_person(c, rt, model)
    decided = await c.post(f"/reviews/{run}/decision", json={"decision": "approve"})
    assert decided.status_code == 200, decided.text
    await worked(rt, saver)
    assert await runs(rt) == [(run, "succeeded")], await runs(rt)
    model.then("It is done.")
    await say(c, thread, "Is it done?")
    line = told_of_the_run(model)
    assert SAYS_FINISHED.search(line) and "has not ended" not in line, f"the run ended: {line}"
