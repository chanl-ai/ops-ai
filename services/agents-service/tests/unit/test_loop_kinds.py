"""Automatic mode and the loop kinds, one test per failure mode of the acceptance table in
docs/design/agents-v2/automatic-mode-and-loop-kinds.md: a write before any plan, a lookup that plans, a workspace the
spec lacks, a `single` agent that plans, and a quality bar that never stops. And the documents beside the chat: one read
again in a reply is told as it was before the person typed in it; an edit the model sends twice ends the reply's
changes, so the other document of the message is never changed."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ops_agent_kernel import judge
from ops_agent_kernel.events import Interrupted, KernelEvent, ModeChanged, PlanChanged, TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.modes import PLAN_FIRST
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Reply, ToolCall, tool_names
from ops_agent_kernel.types import LoopSettings, ToolGrant, TurnRequest, TurnResult
from ops_service_kit.http import Json
from tests.conftest import (
    last_user_text,
    model_on,
    model_steps,
    returned,
    scripted,
    scripted_model,
    trailing_tool_results,
)
from tests.unit.test_kernel import HOLD, LIMITS, SETTINGS, FixedKnowledge, RecordingTools
from tests.unit.test_tool_cache import OneChat

HELPER = ToolGrant(
    "agent__ag_credit_policy",
    "agents",
    "Ask Credit Policy",
    "read",
    {"type": "object", "properties": {"question": {"type": "string"}}},
)
WORKSPACE = ToolGrant("run_command", "workspace", "Run a command in the workspace", "write", {"type": "object"})
PLAN: Json = {
    "title": "Hold the wire",
    "why": "The person asked for a change to a wire.",
    "steps": [
        {"title": "Check the wire", "status": "doing"},
        {"title": "Place the hold", "status": "todo"},
        {"title": "Tell the person", "status": "todo"},
    ],
}
HOLD_ARGS = {"wireId": "W-88213", "hours": 24, "reason": "New payee"}


async def run(req: TurnRequest, ports: KernelPorts) -> tuple[list[KernelEvent], TurnResult]:
    events = [e async for e in run_turn(req, ports)]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    return events, last.result


async def test_a_write_before_any_plan_is_refused_and_the_plan_shows_before_the_pause() -> None:
    told: list[Any] = []

    def script(messages: list[Json], tools: list[Json]) -> Reply:
        if not (results := trailing_tool_results(messages)):
            return Reply(tool_calls=[ToolCall("place_wire_hold", HOLD_ARGS)])
        told.append(results)
        return Reply(tool_calls=[ToolCall("plan", PLAN), ToolCall("place_wire_hold", HOLD_ARGS)])

    tools = RecordingTools()
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213")
    events, result = await run(req, KernelPorts(model=model_on(script), tools=tools, knowledge=FixedKnowledge([])))
    assert PLAN_FIRST in told[0][0]
    assert tools.calls == []
    assert result.status == "interrupted" and result.plan_required
    kinds = [type(e).__name__ for e in events if isinstance(e, PlanChanged | ModeChanged | Interrupted)]
    assert kinds.index("PlanChanged") < kinds.index("Interrupted")


async def test_a_document_that_opens_beside_the_chat_needs_no_plan_and_draws_no_card() -> None:
    class Files(RecordingTools):
        async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
            await super().execute(tool, arguments, key=key, approval_token=approval_token)
            return ToolOutcome(True, {"id": "fil_1"}, view={"part": {"shape": "record", "data": {"id": "fil_1"}}})

    def script(messages: list[Json], tools: list[Json]) -> Reply:
        if trailing_tool_results(messages):
            return Reply("It is open beside the chat.")
        return Reply(tool_calls=[ToolCall("create_document", {"title": "Site visit"})])

    free = ToolGrant("create_document", "Files", "Write a document", "write", {"type": "object"}, False, True)
    asked = "Write up the site visit"
    tools = Files()
    ports = KernelPorts(model=model_on(script), tools=tools, knowledge=FixedKnowledge([]))
    _, result = await run(TurnRequest("t1", "th1", SETTINGS, [free], user_turn=asked), ports)
    assert [c[0] for c in tools.calls] == ["create_document"]
    assert not result.plan_required and [r.view for r in result.tool_calls] == [None]

    # A team that made it wait for approval still sees the plan first.
    held = Files()
    ports = KernelPorts(model=model_on(script), tools=held, knowledge=FixedKnowledge([]))
    waits = replace(free, requires_approval=True)
    _, result = await run(TurnRequest("t2", "th2", SETTINGS, [waits], user_turn=asked), ports)
    assert held.calls == [] and result.plan_required


async def test_a_document_read_again_in_one_reply_is_told_as_it_reads_now() -> None:
    reads = ["Cash is 12% of the portfolio.", "Cash is 14%, as the person typed."]

    class Files(RecordingTools):
        async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
            await super().execute(tool, arguments, key=key, approval_token=approval_token)
            return ToolOutcome(True, {"id": "fil_1", "revision": len(self.calls), "text": reads[len(self.calls) - 1]})

    told: list[Any] = []

    def script(messages: list[Json], tools: list[Json]) -> Reply:
        told.extend(returned(messages))
        if model_steps(messages) < len(reads):
            return Reply(tool_calls=[ToolCall("view_document", {"id": "fil_1"})])
        return Reply("Cash is 14% now.")

    view = ToolGrant("view_document", "Files", "Read a document", "read", {"type": "object"}, False, True)
    tools = Files()
    # With the chat's kept reads, as a chat runs: a kept one would answer the second read too.
    ports = KernelPorts(model=model_on(script), tools=tools, knowledge=FixedKnowledge([]), tool_caches=OneChat())
    await run(TurnRequest("t1", "th1", SETTINGS, [view], user_turn="Is the cash figure right now?"), ports)
    assert [[r in str(said) for r in reads] for said in told] == [[True, False], [False, True]], told


async def test_an_edit_sent_twice_is_made_once_and_the_other_document_of_the_message_is_still_changed() -> None:
    asked = ["fil_review", "fil_review", "fil_note"]

    def script(messages: list[Json], tools: list[Json]) -> Reply:
        step = model_steps(messages)
        if "edit_document" not in tool_names(tools) or step == len(asked):
            return Reply("The review and the note are changed.")
        return Reply(tool_calls=[ToolCall("edit_document", {"id": asked[step], "baseRevision": 1, "ops": []})])

    edit = ToolGrant("edit_document", "Files", "Change a document", "write", {"type": "object"}, False, True)
    tools = RecordingTools()
    ports = KernelPorts(model=model_on(script), tools=tools, knowledge=FixedKnowledge([]))
    await run(TurnRequest("t1", "th1", SETTINGS, [edit], user_turn="Date the review and the note today"), ports)
    assert [c[1]["id"] for c in tools.calls] == ["fil_review", "fil_note"], tools.calls


async def test_a_lookup_is_answered_directly_in_one_model_request() -> None:
    # The seeded lookup: the daily wire limit, answered from the knowledge block.
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn="What is the daily wire limit?", kb_ids=["kb_people"])
    ports = KernelPorts(model=scripted_model(), tools=RecordingTools(), knowledge=FixedKnowledge([LIMITS]))
    events, result = await run(req, ports)
    assert [m.mode for m in result.modes] == ["direct"]
    assert [e.mode for e in events if isinstance(e, ModeChanged)] == ["direct"]
    assert result.usage.requests == 1


def offering(seen: list[set[str]]) -> Any:
    def script(messages: list[Json], tools: list[Json]) -> str:
        seen.append(tool_names(tools))
        return "Done."

    return script


async def test_with_no_sandbox_in_the_spec_the_turn_holds_no_workspace_tool() -> None:
    seen: list[set[str]] = []
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD, WORKSPACE], user_turn="Reconcile the file")
    await run(req, KernelPorts(model=model_on(offering(seen)), tools=RecordingTools(), knowledge=FixedKnowledge([])))
    assert "place_wire_hold" in seen[0] and "run_command" not in seen[0]


async def test_a_single_agent_is_offered_no_plan_and_no_helper() -> None:
    seen: list[set[str]] = []
    req = TurnRequest(
        "t1", "th1", SETTINGS, [HOLD, HELPER], user_turn="Hold wire W-88213", loop=LoopSettings(kind="single")
    )
    _, result = await run(
        req, KernelPorts(model=model_on(offering(seen)), tools=RecordingTools(), knowledge=FixedKnowledge([]))
    )
    assert "place_wire_hold" in seen[0]
    assert not {"plan", HELPER.name} & seen[0]
    assert [(m.mode, m.fixed) for m in result.modes] == [("direct", True)]


async def test_a_judge_that_always_fails_stops_after_max_rounds_and_says_the_bar_was_not_met() -> None:
    judged: list[str] = []

    def script(messages: list[Json], tools: list[Json]) -> Any:
        text = last_user_text(messages)
        if text.startswith(judge.PROMPT_HEAD):
            judged.append(text)
        return scripted(messages, tools)

    # The rubric quotes words no answer holds, so the scripted judge always says no (conftest.judged).
    loop = LoopSettings(rubric='The reply says "refund approved".', max_rounds=2)
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn="Where is my refund?", loop=loop)
    _, result = await run(
        req, KernelPorts(model=model_on(script), tools=RecordingTools(), knowledge=FixedKnowledge([]))
    )
    assert len(judged) == 3
    assert result.status == "completed" and result.bar_met is False


async def test_a_call_limit_the_specs_loop_sets_caps_the_turn_in_place_of_the_agents() -> None:
    lookup = ToolGrant("get_wire", "payments", "Read a wire", "read", {"type": "object"})

    def two_reads(messages: list[Json], tools: list[Json]) -> Reply | str:
        if trailing_tool_results(messages):
            return "Done."
        return Reply(tool_calls=[ToolCall("get_wire", {"id": "W-1"}), ToolCall("get_wire", {"id": "W-2"})])

    tools = RecordingTools()
    req = TurnRequest(
        "t1", "th1", SETTINGS, [lookup], user_turn="Read W-1 and W-2", loop=LoopSettings(max_tool_calls=1)
    )
    await run(req, KernelPorts(model=model_on(two_reads), tools=tools, knowledge=FixedKnowledge([])))
    assert [c[1]["id"] for c in tools.calls] == ["W-1"], tools.calls
