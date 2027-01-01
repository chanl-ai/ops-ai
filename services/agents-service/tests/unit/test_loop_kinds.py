"""Automatic mode and the loop kinds, one test per failure mode of the acceptance table in
docs/design/agents-v2/automatic-mode-and-loop-kinds.md: a write before any plan, a lookup that plans, a workspace the
spec lacks, a `single` agent that plans, a quality bar that never stops, and a change sent before the plan that is
never sent again though the reply says it waits for approval. And the documents beside the chat: one read again in a
reply is told as it was before the person typed in it; an edit the model sends twice ends the reply's changes, so the
other document of the message is never changed."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Literal

import pytest

from ops_agent_kernel import ask as asking
from ops_agent_kernel import judge
from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import (
    Interrupted,
    KernelEvent,
    ModeChanged,
    PlanChanged,
    TextDelta,
    TextReplaced,
    TurnFinished,
)
from ops_agent_kernel.kernel import BUDGET_REACHED, UNFINISHED, run_turn
from ops_agent_kernel.modes import PLAN_FIRST
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Reply, ToolCall, tool_names
from ops_agent_kernel.types import Interrupt, LoopSettings, Resume, ToolGrant, TurnRequest, TurnResult
from ops_agents.graphs.handovers import Handovers, HandoverTools
from ops_agents.graphs.handovers import grants as handover_grants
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
from tests.unit.test_plan_tool import rows
from tests.unit.test_skill_steps_kernel import program, stepped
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


NOT_SENT = "A change in this reply was not sent, and nobody was asked to approve it."
WAITS = "The hold is waiting for approval."
SENT_BY_ITSELF = replace(HOLD, requires_approval=False)
NOTE = replace(SENT_BY_ITSELF, name="add_note", server="Notes")
CHECK = replace(SENT_BY_ITSELF, name="start_check", server="Checks")
FIND = ToolGrant("get_wire", "Payments Hub", "Read a wire", "read", {"type": "object"})
PLANNED = [ToolCall("plan", PLAN)]
HELD = [ToolCall("place_wire_hold", HOLD_ARGS)]
NOTED = ToolCall("add_note", {"text": "New payee"})
CHECKED = ToolCall("start_check", {})
READ = ToolCall("get_wire", {"id": "W-1"})
READ_FIRST = program({"do": "Read the wire.", "use": {"kind": "tool", "id": FIND.name}})
STEPS = stepped("sk_wire", 1, "Read a wire", "read-a-wire", READ_FIRST)
BEGIN = ToolCall("switch_skill", {"slug": STEPS.slug})
HELD_LONGER = [ToolCall("place_wire_hold", {**HOLD_ARGS, "hours": 48})]
SPENT = Reply(status=429, error={"error": {"code": "budget_reached", "message": "Spent."}})


def in_turn(*answers: list[ToolCall] | str | Reply) -> tuple[ModelEndpoint, list[list[Json]]]:
    """A model that gives the next of `answers` to each request, and the messages of each request."""
    left, sent = [*answers], list[list[Json]]()

    def script(messages: list[Json], tools: list[Json]) -> Reply:
        sent.append(messages)
        said = left.pop(0) if left else "One call too many."
        if isinstance(said, Reply):
            return said
        return Reply(said) if isinstance(said, str) else Reply(tool_calls=said)

    return model_on(script), sent


def on_screen(events: list[KernelEvent]) -> str:
    text = ""
    for e in events:
        if isinstance(e, TextReplaced):
            text = e.text
        elif isinstance(e, TextDelta):
            text += e.delta
    return text


REFUSED = "I could not submit it."
NO_WAY = "I could not find a way to hold it."


async def test_a_change_the_reply_only_talks_about_is_sent_and_waits_for_its_approval() -> None:
    answers = [HELD, REFUSED, PLANNED, WAITS, HELD]
    model, sent = in_turn(*answers)
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213")
    events, result = await run(req, KernelPorts(model=model, tools=RecordingTools(), knowledge=FixedKnowledge([])))
    assert result.status == "interrupted" and any(isinstance(e, Interrupted) for e in events), result.text
    assert result.text == "" == on_screen(events), "none of the words that stood in for the change are kept"
    told = trailing_tool_results(sent[answers.index(PLANNED) + 1])[0]
    assert "place_wire_hold" in told, "the plan's result names the change still to send"
    plan = next(r for r in result.tool_calls if r.tool == "plan")
    assert "place_wire_hold" not in str(plan.output), "only the model reads it"


@pytest.mark.parametrize(
    ("answers", "asks"),
    [
        ([HELD, PLANNED, WAITS, NO_WAY], 1),
        ([HELD, REFUSED, NO_WAY], 1),
    ],
    ids=["after the plan", "with no plan written"],
)
async def test_a_change_the_model_never_sends_is_told_as_not_sent_and_its_step_as_not_finished(
    answers: list[Any], asks: int
) -> None:
    model, sent = in_turn(*answers)
    tools = RecordingTools()
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213")
    events, result = await run(req, KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([])))
    assert result.text == f"{NO_WAY}\n\n{NOT_SENT}" == on_screen(events), result.text
    assert len(sent) == result.usage.requests == len(answers) and tools.calls == []
    assert len({text for m in sent if UNFINISHED in (text := last_user_text(m))}) == asks
    for plan in (r for r in result.tool_calls if r.tool == "plan"):
        assert plan.view is not None and rows(plan.view["part"])[0]["title"] == "Check the wire: not finished"


class Answers(RecordingTools):
    """Notes asks for a sign-in, a check goes on after its call, and any other call is made."""

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        if tool == NOTE.name:
            return ToolOutcome(False, {"error": "Sign in to Notes."}, asks_person=True)
        if tool == CHECK.name:
            return ToolOutcome(True, {"status": "running"}, run_id="run_1", not_ended="Check, run_1")
        return await super().execute(tool, arguments, key=key, approval_token=approval_token)


@pytest.mark.parametrize(
    ("answers", "more"),
    [
        ([HELD, PLANNED, "Which wire?"], {}),
        ([HELD, PLANNED, HELD_LONGER, "The hold is in place."], {}),
        ([[*HELD, CHECKED], PLANNED, [CHECKED], "The check goes on."], {}),
        ([[*HELD, NOTED], PLANNED, [NOTED], "Sign in to Notes to go on."], {}),
        ([HELD, PLANNED, '{"held": false}'], {"output_schema": {"type": "object"}}),
    ],
    ids=[
        "a question back",
        "sent with corrected input",
        "a run that goes on",
        "a sign-in asked for",
        "an answer that must match a schema",
    ],
)
async def test_a_reply_with_no_change_left_to_send_makes_no_extra_model_call(
    answers: list[Any], more: dict[str, Any]
) -> None:
    model, sent = in_turn(*answers)
    req = TurnRequest("t1", "th1", SETTINGS, [SENT_BY_ITSELF, NOTE, CHECK, FIND], user_turn="Hold wire W-88213")
    _, result = await run(replace(req, **more), KernelPorts(model=model, tools=Answers(), knowledge=FixedKnowledge([])))
    written = [a.text if isinstance(a, Reply) else a for a in answers if isinstance(a, Reply | str)]
    assert len(sent) == len(answers) and result.text == "\n\n".join(written), result.text


@pytest.mark.parametrize(
    ("answers", "limits"),
    [
        ([HELD, PLANNED, WAITS], {"max_steps": 4}),
        ([HELD, PLANNED, [ToolCall("place_wire_hold", {"wireId": "[account]"})], WAITS, WAITS], {}),
        ([HELD, PLANNED, SPENT, SPENT], {}),
    ],
    ids=[
        "the last step",
        "a masked value",
        "the budget",
    ],
)
async def test_a_reply_that_can_send_nothing_more_says_which_change_was_not_sent(
    answers: list[Any], limits: dict[str, Any]
) -> None:
    model, sent = in_turn(*answers)
    tools = Answers()
    settings = replace(SETTINGS, **limits)
    req = TurnRequest("t1", "th1", settings, [SENT_BY_ITSELF, FIND], user_turn="Hold wire W-88213")
    events, result = await run(req, KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([])))
    assert len(sent) == len(answers) and "place_wire_hold" not in [c[0] for c in tools.calls]
    said = answers[-1] if isinstance(answers[-1], str) else BUDGET_REACHED
    assert result.text == f"{said}\n\n{NOT_SENT}" == on_screen(events), result.text


def _as_kept_before(pause: Interrupt) -> Interrupt:
    """A pause as an older release of the loop library kept it: the paused step in the pause's context."""
    kept = json.loads(pause.history)
    state = kept["snapshot"]["data"]["interrupt_state"]
    step = state.pop("pending_tool_execution")
    state["context"] |= {"tool_use_message": step["assistant_message"], "tool_results": step["completed_tool_results"]}
    return replace(pause, history=json.dumps(kept).encode())


@pytest.mark.parametrize(
    ("in_the_step", "left", "older"),
    [(HELD, True, False), ([NOTED, *HELD], False, True)],
    ids=["not sent", "sent, in a pause kept by an older release"],
)
async def test_after_an_approval_a_second_change_is_asked_for_and_named_only_when_it_was_not_sent(
    in_the_step: list[ToolCall], left: bool, older: bool
) -> None:
    model, _ = in_turn([*HELD, NOTED], PLANNED, in_the_step)
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD, NOTE], user_turn="Hold wire W-88213 and note it")
    ports = KernelPorts(model=model, tools=RecordingTools(), knowledge=FixedKnowledge([]))
    _, paused = await run(req, ports)
    assert paused.interrupt is not None and paused.interrupt.pending_call.tool == "place_wire_hold"
    if older:
        paused = replace(paused, interrupt=_as_kept_before(paused.interrupt))
        assert paused.interrupt is not None
    waits, done = "The note is waiting for approval.", "The hold is in place."
    model, sent = in_turn(waits, done) if left else in_turn(done)
    resumed = replace(req, turn_id="t2", user_turn=None, resume=Resume(paused.interrupt, "approved", "tok"))
    _, result = await run(resumed, replace(ports, model=model))
    assert result.text == (f"{done}\n\n{NOT_SENT}" if left else done), result.text
    asked = [last_user_text(messages) for messages in sent[1:]]
    assert ["add_note" in a and "place_wire_hold" not in a for a in asked] == [True] * left
    # Each call costs 10 tokens in and 5 out, and is counted in the part of the reply that made it.
    spent = [(r.usage.requests, r.usage.input_tokens, r.usage.output_tokens) for r in (paused, result)]
    assert spent == [(3, 30, 15), (len(sent), 10 * len(sent), 5 * len(sent))], spent


@pytest.mark.parametrize(
    ("answers", "declined", "tries", "left"),
    [
        ([HELD, PLANNED], "plan", [], False),
        ([[*PLANNED, *HELD]], "plan", [HELD], False),
        ([[*HELD, NOTED], PLANNED, HELD], "place_wire_hold", [], True),
    ],
    ids=[
        "the plan",
        "the plan sent with its change, which the model tries again",
        "a change, with another not sent",
    ],
)
async def test_after_a_decline_nothing_is_asked_for_again_and_only_what_nobody_was_asked_about_is_named(
    answers: list[Any], declined: str, tries: list[Any], left: bool
) -> None:
    model, _ = in_turn(*answers)
    loop = LoopSettings(review_plan=declined == "plan")
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD, NOTE], user_turn="Hold wire W-88213 and note it", loop=loop)
    ports = KernelPorts(model=model, tools=RecordingTools(), knowledge=FixedKnowledge([]))
    _, paused = await run(req, ports)
    assert paused.interrupt is not None and paused.interrupt.pending_call.tool == declined
    model, sent = in_turn(*tries, "I left it as it is.", [*PLANNED, *HELD, NOTED])
    resumed = replace(req, turn_id="t2", user_turn=None, resume=Resume(paused.interrupt, "rejected"))
    events, result = await run(resumed, replace(ports, model=model))
    assert not any(isinstance(e, Interrupted) for e in events), [last_user_text(m) for m in sent]
    assert len(sent) == len(tries) + 1
    assert result.text == ("I left it as it is." + f"\n\n{NOT_SENT}" * left) == on_screen(events), result.text


async def after_a_declined_plan(*answers: Any) -> tuple[Any, list[list[Json]], TurnResult]:
    """A hold and a note whose plan the person declined with a reason, and what the reply then does with `answers` up
    to its next pause: how to go on from there once that is approved, what the model was sent, and the pause."""
    model, _ = in_turn([*HELD, NOTED], PLANNED)
    reviewed = LoopSettings(review_plan=True)
    req = TurnRequest("t1", "th1", SETTINGS, [SENT_BY_ITSELF, NOTE], user_turn="Hold W-88213, note it", loop=reviewed)
    tools = RecordingTools()
    ports = KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([]))
    _, first = await run(req, ports)
    assert first.interrupt is not None and first.interrupt.pending_call.tool == "plan"
    model, sent = in_turn(*answers)
    declined = Resume(first.interrupt, "rejected", "Change the hold.")
    _, second = await run(replace(req, turn_id="t2", user_turn=None, resume=declined), replace(ports, model=model))
    assert second.interrupt is not None and second.interrupt.pending_call.tool == "plan", second.text

    async def approved(*then: Any) -> tuple[list[list[Json]], TurnResult, list[tuple[str, dict[str, Any]]]]:
        assert second.interrupt is not None
        model, asked = in_turn(*then)
        going_on = replace(req, turn_id="t3", user_turn=None, resume=Resume(second.interrupt, "approved"))
        _, last = await run(going_on, replace(ports, model=model))
        return asked, last, [(name, given) for name, given, *_ in tools.calls]

    return approved, sent, second


async def test_a_change_of_a_declined_plan_stays_declined_once_another_plan_is_approved() -> None:
    approved, _, _ = await after_a_declined_plan(PLANNED)
    asked, result, made = await approved([NOTED], "The note is in place.", HELD, "Both are in place.")
    told = trailing_tool_results(asked[0])
    assert "place_wire_hold" not in str(told), f"the approved plan's result asks for the declined change: {told}"
    assert [name for name, _ in made] == ["add_note"], made
    assert (len(asked), result.text) == (2, "The note is in place."), result.text


async def test_after_a_declined_plan_its_change_is_told_as_declined_and_a_changed_one_can_be_planned() -> None:
    approved, sent, _ = await after_a_declined_plan(HELD, HELD_LONGER, PLANNED)
    [again] = trailing_tool_results(sent[1])
    assert "The person declined the plan" in again and PLAN_FIRST not in again, again
    [changed] = trailing_tool_results(sent[2])
    assert PLAN_FIRST in changed, changed
    asked, result, made = await approved(HELD_LONGER, "It is held for 48 hours.")
    assert "place_wire_hold" in str(trailing_tool_results(asked[0])), "the changed hold is still to send"
    assert [given["hours"] for _, given in made] == [48], made
    assert (len(asked), result.text) == (2, "It is held for 48 hours."), result.text


async def test_an_approved_plan_names_only_the_unsent_changes_the_agent_can_still_make() -> None:
    model, _ = in_turn([*HELD, NOTED], PLANNED)
    reviewed = LoopSettings(review_plan=True)
    req = TurnRequest("t1", "th1", SETTINGS, [SENT_BY_ITSELF, NOTE], user_turn="Hold W-88213, note it", loop=reviewed)
    ports = KernelPorts(model=model, tools=RecordingTools(), knowledge=FixedKnowledge([]))
    _, paused = await run(req, ports)
    assert paused.interrupt is not None and paused.interrupt.pending_call.tool == "plan"
    model, sent = in_turn([NOTED], "The note is in place.")
    resumed = replace(req, turn_id="t2", user_turn=None, tools=[NOTE], resume=Resume(paused.interrupt, "approved"))
    await run(resumed, replace(ports, model=model))
    told = str(trailing_tool_results(sent[0]))
    assert "add_note" in told and "place_wire_hold" not in told, told


async def test_a_change_sent_before_an_approval_and_again_after_it_does_not_stand_for_another() -> None:
    model, _ = in_turn([*HELD, *HELD_LONGER], PLANNED, HELD, [NOTED])
    req = TurnRequest("t1", "th1", SETTINGS, [SENT_BY_ITSELF, replace(NOTE, requires_approval=True)], user_turn="Hold")
    ports = KernelPorts(model=model, tools=RecordingTools(), knowledge=FixedKnowledge([]))
    _, paused = await run(req, ports)
    assert paused.interrupt is not None and paused.interrupt.pending_call.tool == NOTE.name
    model, _ = in_turn(HELD, "Both holds are in place.", "Only the first hold is in place.")
    resumed = replace(req, turn_id="t2", user_turn=None, resume=Resume(paused.interrupt, "approved"))
    _, result = await run(resumed, replace(ports, model=model))
    assert result.text == f"Only the first hold is in place.\n\n{NOT_SENT}", result.text


LOOKS = "Let me look that up."
OPEN = "It is open."
LOOKED = Reply(LOOKS, [READ])
WRITE = replace(SENT_BY_ITSELF, name="write_file", server="Files")
WRITTEN = ToolCall("write_file", {})
ASKS_AGAIN, CHANGED = "Please ask again", "may have been made"
PASSED_ON = [ToolCall("hand_over", {"agentId": "ag_desk", "message": "A disputed wire"})]
DRAWN = [ToolCall("present", {"shape": "rows", "data": [{"wire": "W-1", "state": "Open"}]})]


async def going_on(
    answers: list[Any],
    decision: Literal["approved", "rejected"] | None,
    tools: list[ToolGrant],
    *,
    before: Sequence[ToolCall] = (),
    **limits: Any,
) -> tuple[list[KernelEvent], TurnResult, list[list[str]], list[str]]:
    """A reply with `answers`, or what is left of one, after the calls `before`, once the person decided on its hold:
    its events and result, the tools offered on each request, and the calls that ran."""
    ran = Answers()
    req = TurnRequest("t1", "th1", replace(SETTINGS, **limits), tools, user_turn="Is wire W-1 open?")
    first, _ = in_turn([*PLANNED, *before, *HELD])
    ports = KernelPorts(model=first, tools=ran, knowledge=FixedKnowledge([]))
    if decision is not None:
        _, paused = await run(req, ports)
        assert paused.interrupt is not None, paused
        req = replace(req, turn_id="t2", user_turn=None, resume=Resume(paused.interrupt, decision, "tok"))
    left, offered = [*answers], list[list[str]]()

    def script(messages: list[Json], given: list[Json]) -> Reply:
        offered.append(sorted(tool_names(given)))
        said = left.pop(0) if left else "One call too many."
        return said if isinstance(said, Reply) else Reply(said) if isinstance(said, str) else Reply(tool_calls=said)

    events, result = await run(req, replace(ports, model=model_on(script)))
    return events, result, offered, [name for name, *_ in ran.calls]


async def test_an_answer_with_no_words_is_asked_for_once_more_and_earlier_words_stay() -> None:
    events, result, offered, _ = await going_on([LOOKED, "", OPEN], None, [HOLD, FIND])
    assert result.status == "completed" and result.text == f"{LOOKS}\n\n{OPEN}" == on_screen(events), result
    assert len(offered) == result.usage.requests == 3


@pytest.mark.parametrize(
    ("answers", "decision", "limits", "says"),
    [
        (["", ""], None, {}, ASKS_AGAIN),
        ([""], None, {"max_steps": 1}, ASKS_AGAIN),
        ([[*PLANNED, WRITTEN], "", [CHECKED], ""], None, {}, CHANGED),
        (["", HELD_LONGER, ""], "approved", {}, CHANGED),
        (["", ""], "rejected", {}, ASKS_AGAIN),
        (["", [CHECKED], ""], "rejected", {"before": [WRITTEN]}, CHANGED),
    ],
    ids=[
        "twice nothing",
        "no step left to ask in",
        "a change made before it",
        "a change approved before it",
        "a change declined before it",
        "a change made before the one declined",
    ],
)
async def test_a_reply_that_ends_with_no_answer_says_so_and_never_makes_a_change_again(
    answers: list[Any],
    decision: Literal["approved", "rejected"] | None,
    limits: dict[str, Any],
    says: str,
) -> None:
    events, result, offered, ran = await going_on(answers, decision, [HOLD, FIND, CHECK, WRITE], **limits)
    assert (result.status, result.error_code, result.text) == ("failed", "reply_empty", ""), result
    assert on_screen(events) == "" and len(offered) == len(answers)
    plans = [r.view for r in result.tool_calls if r.tool == "plan"]
    assert len(plans) == (says is CHANGED or decision is not None) and "'running'" not in str(plans), plans
    assert [w for w in (ASKS_AGAIN, CHANGED) if w in (result.error or "")] == [says], result.error
    changed = [name for name in ran if name != FIND.name]
    assert len(changed) == (says is CHANGED) and not any(isinstance(e, Interrupted) for e in events), changed
    if changed:
        assert not {HOLD.name, FIND.name, CHECK.name, WRITE.name} & set(offered[-1]), offered[-1]


@pytest.mark.parametrize(
    "answers",
    [[DRAWN, ""], [[*PLANNED, NOTED], ""], [PASSED_ON, ""]],
    ids=["a widget", "a sign-in card", "a hand-over"],
)
async def test_a_reply_that_ends_by_showing_something_or_passing_on_needs_no_words(answers: list[Any]) -> None:
    model, sent = in_turn(*answers)
    req = TurnRequest("t1", "th1", SETTINGS, [NOTE, FIND], user_turn="Is wire W-1 open?")
    ports = KernelPorts(model=model, tools=Answers(), knowledge=FixedKnowledge([]))
    if answers[0] is PASSED_ON:
        req = replace(req, tools=handover_grants({"ag_desk": "Disputes"}))
        ports = replace(ports, tools=HandoverTools(ports.tools, Handovers(4), "ag_fraud", frozenset({"ag_desk"})))
    _, result = await run(req, ports)
    assert (result.status, len(sent)) == ("completed", len(answers)), result


QUICK = ToolCall("present", {"followUps": ["Close it", "Leave it"]})
STEP_DONE = ToolCall("step_done", {})
TELL: Json = {"do": "Tell the person the state."}
TELLS, LOOKS_AND_TELLS = program(TELL), program({"do": "Look it up."}, TELL)


@pytest.mark.parametrize(
    ("answers", "steps", "text"),
    [
        ([Reply(OPEN, [QUICK]), ""], None, OPEN),
        ([[BEGIN], Reply(OPEN, [STEP_DONE]), ""], TELLS, OPEN),
        ([[BEGIN], Reply(LOOKS, [STEP_DONE]), "", OPEN], LOOKS_AND_TELLS, f"{LOOKS}\n\n{OPEN}"),
    ],
    ids=[
        "quick replies",
        "the last step of a skill",
        "a step with another after it is asked on",
    ],
)
async def test_words_beside_a_call_that_only_closes_or_decorates_the_reply_are_its_answer(
    answers: list[Any], steps: Any, text: str
) -> None:
    skills = [replace(STEPS, program=steps)] if steps is not None else []
    events, result, offered, _ = await going_on(answers, None, [FIND], skills=skills)
    assert (result.status, result.text, on_screen(events)) == ("completed", text, text), result
    assert len(offered) == result.usage.requests == len(answers)


DAY: Json = {"key": "visit_day", "label": "Day", "type": "select", "options": ["Thursday", "Friday"], "required": True}
NOTE_TO_US: Json = {"key": "note", "label": "Anything we\n should know", "type": "text"}
AS_DATA = json.dumps({"question": "Which day?", "fields": [DAY, NOTE_TO_US]})
AS_WORDS = "Which day?\n\nDay\n- Thursday\n- Friday\n\nAnything we should know"


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ([f" {AS_DATA}\n"], AS_WORDS),
        ([f"Tell me: {AS_DATA}"], f"Tell me: {AS_DATA}"),
    ],
    ids=["the whole answer", "words around it"],
)
async def test_a_question_written_as_data_is_read_as_its_words(said: list[Any], shown: str) -> None:
    events, result, offered, _ = await going_on([Reply(LOOKS, [READ]), *said], None, [HOLD, FIND])
    assert (result.status, len(offered)) == ("completed", 1 + len(said)), result
    assert on_screen(events) == result.text == f"{LOOKS}\n\n{shown}", result.text
    assert not [c for c in result.tool_calls if c.tool == asking.NAME], "no call is made up for it"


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
