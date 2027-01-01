"""Console chat on the graph path: a chat thread is a thread on the agent wrapper graph, a message is a run, and the
messages the console shows are rebuilt from the runs' inputs and the thread event log.

One translator, `AssistantBuilder`, turns events into the console's `ChatStreamEvent`s and the assistant message they
add up to. The send route feeds it the run's events live; reading a thread feeds it the stored ones; so what streamed
and what is shown on reload come from the same code.

Message ids are derived, never stored: a user message keeps the id the send route put in the run input, and the
assistant message of a run is `m_<run id>`. Feedback and superseded turns are thread events, latest wins.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast

from pydantic import ConfigDict, Field, TypeAdapter

from ops_access import can
from ops_agent_kernel import plan as planner
from ops_agent_kernel.ask import NAME as ASK_TOOL
from ops_agent_kernel.kernel import SEARCH_KNOWLEDGE
from ops_agent_kernel.plan import NAME as PLAN_TOOL
from ops_agent_kernel.search import NAME as SEARCH_TOOL
from ops_agents.activities.catalog import Catalog
from ops_agents.activities.tools import card_rows, card_words, fill
from ops_contracts.chat import (
    AgentAskedEvent,
    ApprovalState,
    ApprovalWidget,
    BudgetPause,
    ChatMessage,
    ChatStreamEvent,
    ChatThread,
    ChatThreadRow,
    Citation,
    CitationsEvent,
    DocumentQuestion,
    EffectiveSettings,
    FormWidget,
    FormWidgetField,
    GuardrailAudit,
    GuardrailHit,
    HandoffEvent,
    LabelValue,
    LoadedSkill,
    MessageFeedback,
    ModeEvent,
    ModeStep,
    PartEvent,
    PlanEvent,
    PlanStepOut,
    QuestionEvent,
    QuestionReply,
    RecordWidget,
    RememberedItem,
    ReplaceEvent,
    SignedIn,
    StatusEvent,
    StepUsage,
    TextEvent,
    ThreadSettings,
    ToolCall,
    ToolEndEvent,
    ToolGate,
    ToolStartEvent,
    TurnBlocks,
    TurnHandoff,
    TurnHelper,
    TurnPlan,
    WidgetEvent,
    WidgetPart,
)
from ops_contracts.errors import run_error
from ops_contracts.loops import RunTrace
from ops_contracts.skill_run import AGENT_TOOL_PREFIX, SkillRunState, hands_to_agent
from ops_metering import Totals
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.ids import now_iso
from ops_service_kit.narrow import json_list, json_object

from ..activities.gateway import asks_person
from ..graphs.common import item_id
from ..store.chat_list import ChatListQuery, unsummarised_rows
from ..store.chat_search import index_thread, indexed_ids, matching_threads
from ..store.events import EventLog, EventOut
from ..store.graphs import REPLY_KINDS, RunRow, StoredThread
from ..store.reviews import DecisionOut, ReviewStore
from ..store.tenancy import current_team
from ..store.thread_list import ThreadReader
from .auth import Principal, caller_of, graph_target, key_scope
from .chat_answer import CHOICE_GONE
from .chat_history import AWAITING_APPROVAL, PLAN_PART, WRITES_DOCUMENT
from .deps import Runtime
from .event_log import designed_type
from .helper_change import change_in, may_open_helper, on_card
from .memory import fill_remembered
from .review_text import call_label, humanize, input_rows, tool_titles
from .run_person import person_of_thread
from .runs import graph_store
from .tool_access import ToolsUnavailable, policy_of
from .turn_stop import stop_of

CHAT_GRAPH = "agent_wrapper"
NEW_TITLE = "New chat"
# Whom an open approval waits for. THE_TEAM stands for the conversation's team, whose name depends on the reader:
# plan_waits puts what this one may read in its place.
A_REVIEWER = "a reviewer"
THE_TEAM = "the team"


# The runs of REPLY_KINDS that have a question.
ASKED_KINDS = ("input", "retry")


def retry_refusal(message: ChatMessage, *, latest: bool, kind: str | None) -> tuple[str, str] | None:
    """Why Retry may not run `message` again, as (code, sentence), or None when it may: the rules that read the reply
    alone. The retry route refuses with them and the thread read's `canRetry` is their None, so the two agree; a run
    still writing, an open queue row and a wait are the route's own refusals."""
    if not latest:
        return "not_latest_reply", "A later reply has gone on from this one; send the message again."
    if not message.error and not message.error_code:
        return "not_failed", "This reply did not fail."
    if not run_error(message.error_code or "internal_error", message.error or "").retryable:
        return "not_retryable", "Trying this reply again would fail the same way; send the message again."
    # A reply of a resume or a recovery has no stored question to run again under its own turn.
    if kind not in ASKED_KINDS:
        return "not_retryable", "This reply cannot be retried; send the message again."
    return None


def assistant_id(run_id: str) -> str:
    return f"m_{run_id.removeprefix('run_')}"


def _like(cap: str, value: Any) -> str:
    """A new cost cap written with the decimal places of the cap it replaces, so the card reads 7.50, not 7.500000."""
    try:
        places = max(0, -int(Decimal(cap).as_tuple().exponent))
        return f"{Decimal(str(value)):.{places}f}"
    except (InvalidOperation, ValueError, TypeError):
        return str(value)


# The quick reply that reruns a reply on the deeper model (routers/chat.py), and how many quick replies a reply holds.
THINK_HARDER = "Think harder"
# A call answered from what the chat already read, as its label says so in the call log.
EARLIER = ", from earlier in this chat"
MAX_FOLLOW_UPS = 3


class MessageDraft(ChatMessage):
    """A message while a thread read builds it: a run's events fold into it, and the read passes after (feedback,
    usage, remembered items, cards, who may decide) fill it in. A reply carries it as the frozen `ChatMessage` it
    subclasses."""

    model_config = ConfigDict(frozen=False)

    # The bases the turn could search beside its question, for the next turn's own check. Never part of a reply:
    # `settings` names them only to a person who may read knowledge (seen_by).
    searched_bases: list[str] = Field(default_factory=list[str], exclude=True)


def _worth_more_thought(m: MessageDraft) -> bool:
    """A reply that made a plan or two or more calls to a system: an ask a deeper model may answer better."""
    calls = [c for c in m.tool_calls or [] if c.server != "kernel"]
    return any(p.id == PLAN_PART for p in m.parts or []) or len(calls) >= 2


# The kernel's plan statuses (plan.py) as the plan frame names them: a blocked step is still the one being worked.
PLAN_STATUS: dict[str, Literal["pending", "doing", "done", "skipped"]] = {
    "todo": "pending",
    "doing": "doing",
    "blocked": "doing",
    "done": "done",
    "skipped": "skipped",
}


def _asked_app(m: MessageDraft) -> str | None:
    """The app a card of this message asks the person for an account of: the last one, None when no call asked."""
    return next((c.server for c in reversed(m.tool_calls or []) if asks_person(c.output)), None)


def _team_decides(interrupt: Json) -> bool:
    """Whether any reviewer of the conversation's team may decide the step, as hitl_facade.check_thread_decider
    checks. A role or a helper's own reviewers narrow it, and it then names nobody. The team an operation's
    template names decides nothing, so it is never shown."""
    p = json_object(interrupt.get("payload"))
    return not p.get("reviewer_role") and not p.get("nested")


def _decided(step: Json, state: ApprovalState, decider: Json) -> Json:
    """A drawn plan step once its approval stands at `state`: with who decides it while it waits, else with how it was
    decided. A step that waited for a second change of its reply is told by the card of each."""
    if step.get(planner.ROW_WAITS) != planner.APPROVAL:
        return step
    if state in ("approved", "rejected") and step.get(planner.ROW_NOTE) == planner.AGAIN:
        return planner.waited_row(step, planner.SHOWN["todo"], planner.BY_CARD)
    if state == "approved":
        return planner.waited_row(step, planner.SHOWN["done"], planner.APPROVED)
    if state == "rejected":
        return planner.waited_row(step, planner.SHOWN["blocked"], planner.NOT_APPROVED)
    return {**step, planner.ROW_DECIDER: decider}


@dataclass
class AssistantBuilder:
    """One assistant message, built from one run's events."""

    catalog: Catalog
    message: MessageDraft
    decisions: dict[str, DecisionOut] = field(default_factory=dict[str, DecisionOut])
    # Approvers so far per call step, for a money call that needs two before it is decided.
    approvals: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    # The steps as many people have approved as their tool's policy asks, still waiting because the call did not go.
    enough: frozenset[str] = frozenset()
    # Collect what a guardrail kept or took back (guardrail_audit): only for a reader allowed to view the audit, and
    # never on the live stream, whose message goes to the person who asked.
    audit: bool = False
    ended: bool = False
    # Plugin tools' titles (review_text.tool_titles), so a card names a tool as the tools list does.
    titles: dict[str, str] = field(default_factory=dict[str, str])
    # The parts the agent presented itself, as against the tables its tool calls drew.
    presented: set[str] = field(default_factory=set[str])
    # The alias Think harder reruns a reply on; a reply that made a plan or two calls, on another model, offers it.
    think_alias: str = ""
    # The ways of working the turn used, read from its turn event; the done frame carries them.
    modes: list[ModeStep] | None = None
    # Whether the reader may open a helper's steps, given the helper's team (may_open_helper); None with no reader.
    opens: Callable[[str | None], bool] | None = None
    # Whether the reader may open a cited knowledge document (may_open_document); None with no reader.
    reads_knowledge: bool | None = None
    # By paused step, the pause on a helper brought up to the helper's step and change (hitl_facade.drawn_step).
    drawn: dict[str, Json] = field(default_factory=dict[str, Json])

    def _turn(self) -> TurnBlocks:
        return self.message.turn or TurnBlocks()

    def _set_turn(self, **update: object) -> None:
        # Turn blocks are frozen reply parts: each change is a copy.
        self.message.turn = self._turn().model_copy(update=update)

    def _asked(self, call: ToolCall, c: Json) -> list[ChatStreamEvent]:
        """A call to a helper agent, as the person reads it: asked (started), then answered (finished)."""
        if not hands_to_agent(call.name):
            return []
        agent_id = call.name.removeprefix(AGENT_TOOL_PREFIX)
        a = self.catalog.agent(agent_id)
        out = json_object(c.get("output"))
        done = call.status != "running"
        answer = str(out.get("answer") or "") if done else ""
        team = cast(str | None, out.get("teamId"))
        # No reader (a summary, the search index): neither a link nor a refusal is written.
        ran = bool(out.get("threadId") and out.get("runId")) and self.opens is not None
        opens = ran and self.opens is not None and self.opens(team)
        asked = AgentAskedEvent(
            agent_id=agent_id,
            agent_name=a.name if a is not None else str(out.get("agentName") or agent_id),
            question=str(json_object(c.get("input")).get("question") or ""),
            status="finished" if done else "started",
            summary=answer[:280] or None,
            call_id=call.id,
            thread_id=cast(str, out["threadId"]) if opens else None,
            run_id=cast(str, out["runId"]) if opens else None,
            steps_hidden=True if ran and not opens else None,
            team_id=team if ran and not opens else None,
        )
        helper = TurnHelper.model_validate(asked.model_dump(exclude={"type"}))
        turn = self._turn()
        self._set_turn(helpers=[*(h for h in turn.helpers or [] if h.call_id != call.id), helper])
        return [asked]

    def _call(self, c: Json) -> ToolCall:
        status = str(c.get("status") or "")
        gated: ToolGate | None = None
        output: JsonValue = c.get("output")
        definition = self.catalog.tool(str(c.get("tool")))
        if status == "gated":
            # A registry operation has no template: the gate is the approval itself, decided by a reviewer.
            tpl = definition.approval if definition else None
            gated = ToolGate(gate=tpl.gate if tpl else "Approval", reviewers=A_REVIEWER)
            output = {**AWAITING_APPROVAL}
        return ToolCall(
            id=str(c["id"]),
            name=str(c.get("tool")),
            label=f"{call_label(self.catalog, c, self.titles)}{EARLIER if c.get('cached') else ''}",
            server=str(c.get("server") or ""),
            input=json_object(c.get("input")),
            output=output,
            status="running"
            if status == "running"
            else "waiting"
            if status == "gated"
            else "failed"
            if status == "error"
            else "success",
            duration_ms=int(cast(float | str, c.get("durationMs") or 0)),
            gated=gated,
            writes_document=True if c.get("writesDocument") else None,
            signed_in=SignedIn.model_validate(c["signedIn"]) if isinstance(c.get("signedIn"), dict) else None,
        )

    def _worded(self, text: str, tool: str) -> str:
        title = self.titles.get(tool)
        return text.replace(tool, title) if title and tool else text

    def _approval(self, interrupt: Json) -> ApprovalWidget:
        drawn = self.drawn.get(str(interrupt.get("id"))) or interrupt
        p = json_object(drawn.get("payload"))
        definition = self.catalog.tool(str(p.get("tool")))
        tpl = definition.approval if definition else None
        args = json_object(p.get("input"))
        label = call_label(self.catalog, {"tool": p.get("tool"), "input": args}, self.titles)
        words = card_words(tpl, args)
        decision = self.decisions.get(str(interrupt.get("id")))
        step = str(json_object(p.get("call")).get("step"))
        # The recorded decision is checked against the card's states, as the card's own validation did.
        state: ApprovalState = (
            _APPROVAL_STATE.validate_python(decision.decision)
            if decision
            else "awaiting_second"
            if self.approvals.get(step)
            else "pending"
        )
        step_id = str(interrupt.get("id"))
        nested = json_object(p.get("nested"))
        name = (
            str(decision.review.get("helperApprovalId") or step_id)
            if decision
            else str(nested.get("interruptId") or step_id)
        )
        card = ApprovalWidget(
            id=approval_widget_id(str(interrupt.get("id"))),
            approval_id=name,
            title=fill(words.title, args)
            if words
            else label
            if tpl
            else self.titles.get(str(p.get("tool"))) or str(p.get("tool")),
            app=str(p.get("server") or ""),
            tool=str(p.get("tool")),
            tool_label=label,
            as_of=now_iso(),
            review_id=str(p.get("review_id")),
            # From the same words as the rest of the card, not as stored when the call paused: they may have changed.
            action=fill(words.action, args)
            if words
            else self._worded(str(p.get("needed") or p.get("action") or ""), str(p.get("tool"))),
            # The kernel words the wait with the operation's name; a titled tool reads by its title there too.
            summary=fill(words.summary, args)
            if words
            else self._worded(str(p.get("needed") or ""), str(p.get("tool"))),
            # Without a template the reviewer sees every input the call will send, exactly as the model wrote it.
            fields=[LabelValue(label=name, value=value) for name, value in card_rows(words, args, humanize)]
            if words
            else [LabelValue(**row) for row in input_rows(args)],
            risk=tpl.risk if tpl else "high",
            consequence=words.consequence if words else None,
            step_up=bool(p.get("step_up")) or None,
            ask_first=bool(p.get("ask_first")),
            state=state,
            decided_by=decision.decided_by if decision else None,
            reason=decision.reason if decision else None,
            waiting_on=None
            if decision
            else "your answer"
            if p.get("ask_first")
            else "a second approver"
            if state == "awaiting_second" and step not in self.enough
            else THE_TEAM
            if _team_decides(interrupt)
            else A_REVIEWER,
        )
        change = change_in(drawn)
        if change is None:
            return card
        return on_card(card, change, opens=self.opens(change["team"]) if self.opens is not None else None)

    def _plan_waits(self, interrupt: Json, widget: ApprovalWidget) -> list[ChatStreamEvent]:
        """The plan's waiting step with who decides it (plan_waits words it for each reader), or how it was decided:
        the reply the decision resumed goes on in a message of its own."""
        p = json_object(interrupt.get("payload"))
        # As hitl_facade.check_thread_decider checks: the asker alone, else a reviewer of the conversation's team.
        decider: Json = {}
        if p.get("ask_first"):
            decider = {"asker": True}
        elif _team_decides(interrupt):
            decider = {"team": True}
        drawn: list[ChatStreamEvent] = []
        for part in [x for x in self.message.parts or [] if x.id == PLAN_PART]:
            rows: JsonList = [_decided(json_object(s), widget.state, decider) for s in json_list(part.data)]
            redrawn = part.model_copy(update={"data": cast(JsonValue, rows)})
            self.message.parts = [redrawn if x.id == part.id else x for x in self.message.parts or []]
            drawn.append(PartEvent(part=redrawn))
        return drawn

    def apply(self, type_: str | None, data: Any, at: str | None = None) -> list[ChatStreamEvent]:
        m = self.message
        if at:
            m.at = at
        match type_:
            case "status":
                return [StatusEvent(phase=data)]
            case "text":
                m.content += str(data)
                return [TextEvent(delta=str(data))]
            case "text_replaced":
                # A guarded answer replaced after it streamed: the message keeps only the replacement.
                m.content = str(data)
                return [ReplaceEvent(text=str(data))]
            case "tool_call":
                call = self._call(json_object(data))
                if call.server == "kernel" and call.name != SEARCH_TOOL:
                    # The built-in present tool: the answer is the part, so no tool card is shown or kept. A search
                    # of the agent's own tools (search_tools) is shown like any call, so a person sees what it found.
                    view = json_object(data).get("view")
                    ok = json_object(data).get("status") == "ok"
                    if view and ok and "documentQuestion" in json_object(view):
                        asked = DocumentQuestion.model_validate(json_object(view)["documentQuestion"])
                        m.question = asked
                        return [QuestionEvent(id=asked.id, text=asked.text, choices=asked.choices)]
                    if view and ok and "question" in json_object(view):
                        card = json_object(json_object(view)["question"])
                        form = FormWidget(
                            id=f"wg_{call.id}",
                            title=f"A question from {m.agent_name}" if m.agent_name else "A question",
                            app="kernel",
                            tool=ASK_TOOL,
                            tool_label="Asked you",
                            as_of=m.at,
                            description=str(card.get("question") or ""),
                            fields=[FormWidgetField.model_validate(f) for f in json_list(card.get("fields"))],
                            submit_label="Send answer",
                            state="open",
                        )
                        m.widgets = [*(w for w in m.widgets or [] if w.id != form.id), form]
                        return [WidgetEvent(widget=form)]
                    if (
                        view
                        and json_object(data).get("status") == "ok"
                        and isinstance(json_object(view).get("followUps"), list)
                    ):
                        # The reply's quick replies: the latest call's stand, at most three. A reply that asks or reads
                        # back for confirmation is answered by a tap, so the tables its reads drew give way, as they do
                        # for a presented card.
                        m.follow_ups = [str(r) for r in cast(list[Any], json_object(view)["followUps"])][:3]
                        m.parts = [p for p in m.parts or [] if p.id in self.presented] or None
                    if view and json_object(data).get("status") == "ok" and "part" in json_object(view):
                        # The plan is one part a turn, above the answer, that each plan call redraws.
                        planned = call.name == PLAN_TOOL
                        pid = PLAN_PART if planned else f"wp_{call.id}"
                        shape = json_object(json_object(view)["part"])
                        part = WidgetPart.model_validate(
                            {**(planner.drawn_now(shape, _asked_app(m)) if planned else shape), "id": pid}
                        )
                        self.presented.add(part.id)
                        kept = [p for p in m.parts or [] if p.id != part.id]
                        if planned:
                            m.parts = [part, *kept]
                            return [PartEvent(part=part)]
                        if part.kind is not None:
                            # A card the agent built from its reads takes the place of the tables those reads drew;
                            # the stored message the turn ends with (done) drops them from the screen too.
                            kept = [p for p in kept if p.id in self.presented]
                        m.parts = [*kept, part]
                        return [PartEvent(part=part)]
                    return []
                held = m.tool_calls or []
                # A call told again (waiting, now with its run; then ended) is redrawn in its place.
                m.tool_calls = (
                    [call if c.id == call.id else c for c in held]
                    if any(c.id == call.id for c in held)
                    else [*held, call]
                )
                asked = self._asked(call, json_object(data))
                if call.status == "running":
                    return [ToolStartEvent(call=call), *asked]
                out: list[ChatStreamEvent] = [ToolEndEvent(call=call), *asked]
                view = json_object(data).get("view")
                if view and json_object(data).get("status") == "ok" and "part" in json_object(view):
                    # A shaped result (activities/shaper.py): its id is the call's, so a reload keeps the same one.
                    part = WidgetPart.model_validate({**json_object(json_object(view)["part"]), "id": f"wp_{call.id}"})
                    m.parts = [*(p for p in m.parts or [] if p.id != part.id), part]
                    out.append(PartEvent(part=part))
                elif view and json_object(data).get("status") == "ok" and "fields" in json_object(view):
                    # Only a record card is read as one: a stored call with another view (a code tool's run trace)
                    # reloads as its tool card.
                    widget = RecordWidget.model_validate(
                        {
                            **json_object(view),
                            "id": f"wg_{call.id}",
                            "app": call.server,
                            "tool": call.name,
                            "tool_label": call_label(
                                self.catalog, {"tool": call.name, "input": call.input}, self.titles
                            ),
                            "as_of": m.at,
                        }
                    )
                    m.widgets = [*(m.widgets or []), widget]
                    out.append(WidgetEvent(widget=widget))
                return out
            case "citation":
                m.citations = [Citation.model_validate(c) for c in cast(list[Any], data or [])]
                if self.reads_knowledge is not None:
                    # Stamped for this reader at read time, never stored: a later reader may hold other rights.
                    m.citations = stamped_for(m.citations, self.reads_knowledge)
                return [CitationsEvent(citations=m.citations)]
            case "memory":
                saved = cast(list[Any], json_object(data).get("saved") or [])
                m.remembered = [RememberedItem.model_validate(x) for x in saved] or None
                return []
            case "mode":
                d = json_object(data)
                mode = ModeEvent.model_validate({k: d[k] for k in ("mode", "reason", "fixed", "atStep") if k in d})
                turn = self._turn()
                # The first way of working is the one the reply names; the trace lists every one.
                self._set_turn(
                    mode=turn.mode
                    or ModeStep(
                        mode=mode.mode, reason=mode.reason, fixed=mode.fixed, at_step=int(str(d.get("atStep") or 0))
                    )
                )
                return [mode]
            case "answering":
                # Sent before the first word, so a reply that also holds the answer of an agent it was handed to keeps
                # the name of the one that began it; the hand-over line names the next.
                m.agent_id = str(json_object(data).get("agentId"))
                writer = self.catalog.agent_in_flight(m.agent_id)
                m.agent_name = writer.name if writer else None
                return []
            case "handoff":
                # The next agent's answer follows the previous one's line in the same message.
                d = json_object(data)
                handed = HandoffEvent(to=str(d.get("to")), to_name=str(d.get("toName")), message=str(d.get("message")))
                turn = self._turn()
                mark = TurnHandoff(to=handed.to, to_name=handed.to_name, at=len(m.content))
                self._set_turn(handoffs=[*(turn.handoffs or []), mark])
                m.content += "\n\n"
                return [handed, TextEvent(delta="\n\n")]
            case "plan":
                d = json_object(data)
                steps = [
                    PlanStepOut(
                        id=str(i + 1),
                        text=str(json_object(s).get("title") or ""),
                        status=PLAN_STATUS.get(str(json_object(s).get("status")), "pending"),
                        note=cast(str | None, json_object(s).get("note")),
                    )
                    for i, s in enumerate(json_list(d.get("steps")))
                ]
                title = str(d.get("title") or "Plan")
                plan = PlanEvent(title=title, steps=steps, revision=int(str(d.get("revision") or 0)))
                self._set_turn(plan=TurnPlan(title=plan.title, steps=plan.steps, revision=plan.revision))
                return [plan]
            case "skill_loaded":
                m.skills = [*(m.skills or []), LoadedSkill.model_validate(json_object(data))]
                return []
            case "skill_run":
                # The last one of the reply is the record the next reply goes on from.
                m.skill_run = SkillRunState.model_validate(json_object(data))
                return []
            case "guardrail_withheld" | "guardrail_retracted":
                if not self.audit:
                    return []
                d = json_object(data)
                entry = GuardrailAudit(
                    kind="withheld" if type_ == "guardrail_withheld" else "retracted",
                    text=str(d.get("text") or ""),
                    guardrail=GuardrailHit.model_validate(d["guardrail"]) if d.get("guardrail") else None,
                    stop_reason=cast(str | None, d.get("stopReason")),
                    at=at,
                )
                m.guardrail_audit = [*(m.guardrail_audit or []), entry]
                return []
            case "turn":
                d = json_object(data)
                self.modes = [ModeStep.model_validate(json_object(x)) for x in json_list(d.get("modes"))]
                # The turn event as the agent graph writes it: its fields are strings.
                m.model = cast(str | None, d.get("model"))
                if d.get("documentChanged"):
                    m.document_changed = True
                # Thinking again would write the reply again and apply its edit twice.
                again = self.think_alias and m.model != self.think_alias and not m.document_changed
                if again and _worth_more_thought(m):
                    m.follow_ups = [*(m.follow_ups or [])[: MAX_FOLLOW_UPS - 1], THINK_HARDER]
                if d.get("noAnswer"):
                    m.no_answer = True
                # The last turn of the reply says.
                m.document_unchanged = True if d.get("documentUnchanged") else None
                why = d.get("documentUnchangedReason")
                m.document_unchanged_reason = why if why in ("outside_choice", "chosen_part_gone") else None
                if d.get("stopReason") == "cancelled":
                    m.stopped = True  # a person stopped it (POST .../runs/{run}/cancel)
                if d.get("status") == "failed":
                    m.error = cast(str, d.get("error") or "The reply failed.")
                    m.error_code = cast(str | None, d.get("errorCode"))
                if d.get("guardrail"):
                    m.guardrail = GuardrailHit.model_validate(d["guardrail"])
                    m.content = str(d.get("text") or m.content)
                return []
            # A spent budget is logged as `waiting` (event_log.REVIEW_KINDS leaves it out): no review owns it.
            case "waiting" | "waiting_review" if (
                json_object(json_object(data).get("payload")).get("kind") == "budget_exhausted"
            ):
                p = json_object(json_object(data).get("payload"))
                m.budget = BudgetPause(
                    id=str(json_object(data).get("id") or "") or None,
                    limit=cast(Literal["calls", "tokens", "cost"], p.get("limit") or "calls"),
                    spent=str(p.get("spent")),
                    cap=str(p.get("cap")),
                )
                self.ended = True
                return []
            case "budget.answered":
                d = json_object(data)
                if (paused := m.budget) is not None:
                    caps = json_object(d.get("budget"))
                    m.budget = paused.model_copy(
                        update={
                            "state": "continued" if d.get("action") == "continue" else "raised",
                            "answered_by": str(d.get("by") or ""),
                            "new_cap": _like(paused.cap, caps.get("maxCost"))
                            if paused.limit == "cost"
                            else str(caps.get("maxCalls")),
                        }
                    )
                return []
            case "waiting_review":
                widget = self._approval(json_object(data))
                m.widgets = [*(m.widgets or []), widget]
                out = [WidgetEvent(widget=widget), *self._plan_waits(json_object(data), widget)]
                if widget.state in ("approved", "rejected"):
                    # Decided: the held call ran (or was refused) in the reply the decision resumed.
                    ran: Literal["success", "failed"] = "success" if widget.state == "approved" else "failed"
                    m.tool_calls = [
                        c.model_copy(update={"status": ran}) if c.status == "waiting" else c for c in m.tool_calls or []
                    ]
                if widget.ask_first:
                    # The person answers it on the card; no reviewer's gate is named on the held call.
                    m.tool_calls = [c.model_copy(update={"gated": None}) for c in m.tool_calls or []]
                    if not m.content.strip():
                        m.content = f"Before I change anything: {widget.action}. Allow it on the card below."
                        out.append(TextEvent(delta=m.content))
                elif not m.content.strip():
                    # The model went straight to the gated call; say what waits. Every reader gets this line,
                    # so it names no team.
                    change = change_in(self.drawn.get(str(json_object(data).get("id"))) or {})
                    who = change["by"] if change is not None else "I"
                    drafted = f"{who} drafted this for review: {widget.action}."
                    m.content = f"{drafted} It waits for {A_REVIEWER} to approve it."
                    out.append(TextEvent(delta=m.content))
                self.ended = True
                return out
            case "finished":
                self.ended = True
                return []
            case "failed":
                d = json_object(data)
                if not m.error:
                    m.error_code = cast(str | None, d.get("errorCode"))
                m.error = m.error or str(d.get("message") or "The reply failed.")
                self.ended = True
                return []
            case _:
                return []

    def apply_run_event(self, e: Json) -> list[ChatStreamEvent]:
        """A run-stream event (`{event, node, data}`), as `execute` yields it."""
        return self.apply(designed_type(e), e.get("data"))


def approval_widget_id(interrupt_id: str) -> str:
    return f"wg_{interrupt_id[:24]}"


_APPROVAL_STATE: TypeAdapter[ApprovalState] = TypeAdapter(ApprovalState)


async def decisions_of(rt: Runtime, thread_id: str) -> dict[str, DecisionOut]:
    return await ReviewStore(graph_store(rt).engine).decisions_of(thread_id)


async def approvals_of(rt: Runtime, thread_id: str) -> dict[str, list[str]]:
    return await ReviewStore(graph_store(rt).engine).approvals_by_step(thread_id)


async def _approved_so_far(
    rt: Runtime, thread_id: str, decisions: dict[str, DecisionOut], events: list[EventOut]
) -> tuple[dict[str, list[str]], frozenset[str]]:
    """Who approved each step so far, and the undecided steps that have all their approvals. A turn that waits on a
    helper counts the approvals of the helper's change. A policy that cannot be read counts as asking for more: the card
    is words only, and the decision reads the policy itself."""
    from .hitl_facade import (  # noqa: PLC0415 - hitl_facade draws replies through this module
        counted_step,
        helpers_of,
    )

    approvals = await approvals_of(rt, thread_id)
    done: set[str] = set()
    for e in events:
        asked = json_object(e.data) if e.type == "waiting_review" else {}
        call = json_object(json_object(asked.get("payload")).get("call"))
        step = str(call.get("step"))
        if not asked or str(asked.get("id")) in decisions:
            continue
        if json_object(asked.get("payload")).get("nested"):
            helper, theirs = counted_step(await helpers_of(rt, [asked]), {"id": thread_id}, asked)
            call = json_object(json_object(theirs.get("payload")).get("call"))
            approvals[step] = (await approvals_of(rt, helper)).get(str(call.get("step")), [])
        if not approvals.get(step):
            continue
        with suppress(ToolsUnavailable):
            if len(approvals[step]) >= (await policy_of(rt, str(call.get("tool")))).approvers:
                done.add(step)
    return approvals, frozenset(done)


async def messages_of(
    rt: Runtime,
    thread_ids: list[str],
    *,
    audit: bool = False,
    reader: str | None = None,
    me: Principal | None = None,
) -> dict[str, list[MessageDraft]]:
    """Current (non-superseded) messages per thread, rebuilt from runs and events. What a guardrail kept back or took
    back (guardrail_audit) is left out unless `audit`, which only a caller allowed to view the audit may ask for. What
    a reply remembered carries its text only for `reader` when it is that memory's person (memory.fill_remembered)."""
    store = graph_store(rt)
    out: dict[str, list[MessageDraft]] = {}
    if not thread_ids:
        return out
    # The runs before the events: a reply logs its ending frame before its run closes, so a run read as ended here
    # has its ending in the events read after it. The other order can drop a reply that ends between the two reads.
    # An edit or a new ask between the two reads leaves events that name a run the runs read does not hold (`byRun`):
    # both are read once more, since the old messages are replaced by a reply only the newer runs know.
    for again in (True, False):
        runs = {tid: [r for r in await store.runs(tid) if r.kind in REPLY_KINDS] for tid in thread_ids}
        rows = await EventLog(store.engine).for_threads(thread_ids)
        by_thread: dict[str, list[EventOut]] = {t: [] for t in thread_ids}
        for r in rows:
            by_thread[r.thread_id].append(r)
        if not (again and _names_unknown_run(runs, by_thread)):
            break
    for tid in thread_ids:
        out[tid] = await _thread_messages(rt, tid, runs[tid], by_thread[tid], audit=audit, me=me)
    # A reply's memory event holds ids only; what was remembered is read from the memories as they are now.
    await fill_remembered(rt, [m for messages in out.values() for m in messages], reader)
    return out


def _names_unknown_run(runs: dict[str, list[RunRow]], events: dict[str, list[EventOut]]) -> bool:
    """Whether a thread's events say its messages were replaced by a run that is not among the runs read."""
    for tid, known in runs.items():
        ids = {r.id for r in known}
        for e in events[tid]:
            if e.type == "superseded" and (by := json_object(e.data).get("byRun")) and by not in ids:
                return True
    return False


async def left_running(rt: Runtime, thread_id: str, run_id: str) -> bool:
    """Whether a run stored as running is one nobody writes any more: its process died, and its lease on the
    conversation lapsed or went to a later run. The next message is taken then, as `Leases.acquire` takes it. A run
    still being written holds a live lease until it has ended, so a run without one is read once more: one that ended
    since the first read was running at that read."""
    if rt.leases is None:
        return False
    held = await rt.leases.held(thread_id)
    if held is not None and held.run_id == run_id and not held.lapsed:
        return False
    now = await graph_store(rt).run(run_id)
    return now is not None and now.status == "running"


async def _helper_steps(rt: Runtime, events: list[EventOut], decisions: dict[str, DecisionOut]) -> dict[str, Json]:
    """Each card that waits, or waited, on a helper agent, brought up to the step it names and the change that step
    asks for: the one the helper waits on now, or the one decided last."""
    from .hitl_facade import (  # noqa: PLC0415 - hitl_facade draws replies through this module
        decided_step,
        drawn_step,
        step_name,
    )

    drawn: dict[str, Json] = {}
    for e in events:
        if e.type != "waiting_review":
            continue
        interrupt = json_object(e.data)
        step = str(interrupt.get("id"))
        nested = json_object(json_object(interrupt.get("payload")).get("nested"))
        if not nested:
            continue
        decision = decisions.get(step)
        if decision is None:
            drawn[step] = await drawn_step(rt, interrupt)
        else:
            named = str(decision.review.get("helperApprovalId") or step_name(interrupt))
            drawn[step] = await decided_step(rt, interrupt, named)
    return drawn


async def _thread_messages(
    rt: Runtime,
    thread_id: str,
    runs: list[RunRow],
    events: list[EventOut],
    *,
    audit: bool = False,
    me: Principal | None = None,
) -> list[MessageDraft]:
    decisions = await decisions_of(rt, thread_id) if runs else {}
    approvals, enough = await _approved_so_far(rt, thread_id, decisions, events) if runs else ({}, frozenset[str]())
    titles = await tool_titles(rt) if runs else {}
    drawn = await _helper_steps(rt, events, decisions)
    per_run: dict[str, list[Any]] = {}
    superseded: set[str] = set()
    feedback: dict[str, JsonValue] = {}
    # Each question card's answer, by its reply and card, as a later reply's card may have the same id: the first answer
    # stands (the route refuses a second).
    answers: dict[tuple[str, str], Json] = {}
    finished_children: dict[str, list[Any]] = {}
    gone: set[tuple[str, str]] = set()
    for e in events:
        if e.type == "superseded":
            superseded |= set(cast(list[str], json_object(e.data).get("messageIds") or []))
        elif e.type == "child_finished":
            finished_children.setdefault(str(json_object(e.data).get("parentRunId")), []).append(e)
        elif e.type == "feedback":
            feedback[str(json_object(e.data).get("messageId"))] = json_object(e.data).get("feedback")
        elif e.type == CHOICE_GONE:
            gone.add((str(json_object(e.data).get("questionId")), str(json_object(e.data).get("choiceId"))))
        elif e.type == ANSWERED:
            given_answer = json_object(e.data)
            answers.setdefault((str(given_answer.get("messageId")), str(given_answer.get("widgetId"))), given_answer)
        elif e.run_id:
            per_run.setdefault(e.run_id, []).append(e)
    messages: list[MessageDraft] = []
    turn = ""
    # Each run's agent, and the run before the one being read.
    wrote: dict[str, str] = {}
    before: str | None = None
    for run in runs:
        given = json_object(json_object(run.input).get("input"))
        # A resumed run stores no input: it goes on with the turn its graph kept.
        turn = str(given.get("chat_turn") or (run.id if run.kind in ASKED_KINDS or not turn else turn))
        if run.kind == "input" and given.get("user_message_id"):
            messages.append(
                MessageDraft.model_validate(
                    {
                        "id": given["user_message_id"],
                        "role": "user",
                        "content": str(given.get("message") or ""),
                        "at": run.created_at,
                        "attachments": given.get("attachments") or None,
                    }
                )
            )
        reply = MessageDraft(id=assistant_id(run.id), role="assistant", content="", at=run.created_at, run_id=run.id)
        reply.turn_id = turn
        if run.kind in ASKED_KINDS and given.get("settings"):
            settings = EffectiveSettings.model_validate(given["settings"])
            reply.settings = seen_by(me, settings) if me is not None else settings
            reply.searched_bases = settings.knowledge_base_ids
        # A run that goes on after a review or a restart names no agent: it is written by the agent of the run it goes
        # on with, the one a recovery names or else the run before it. From the runs, as one that showed nothing is in
        # no message.
        went_on_with = str(json_object(run.input).get("recovers") or before or "")
        wrote[run.id] = str(given.get("agent_id") or wrote.get(went_on_with) or "")
        before = run.id
        if wrote[run.id]:
            # Who answered, so a reload after a handover still credits the agent that wrote each reply.
            answered = rt.catalog.agent_in_flight(wrote[run.id])
            reply.agent_id, reply.agent_name = wrote[run.id], answered.name if answered else None
        builder = AssistantBuilder(
            rt.catalog,
            reply,
            decisions,
            approvals,
            enough=enough,
            audit=audit,
            titles=titles,
            drawn=drawn,
            think_alias=rt.settings.think_harder_alias,
            opens=(lambda team, me=me: may_open_helper(me, team)) if me is not None else None,
            reads_knowledge=may_open_document(me) if me is not None else None,
        )
        for e in per_run.get(run.id, []):
            builder.apply(e.type, e.data, e.at)
        wrote[run.id] = reply.agent_id or ""
        if builder.ended and run.status == "running":
            # Its ending was logged after the runs were read: the row as it is now, so the reply's seconds are those
            # the next read shows.
            closed = await graph_store(rt).run(run.id)
            runs = [closed if closed is not None and r.id == run.id else r for r in runs]
        if not builder.ended and run.status != "running":
            reply.stopped = True  # the client left mid-reply, or the process died before the run ended
        elif not builder.ended and not await left_running(rt, thread_id, run.id):
            # Still being written. A reader follows the run's frames; a run continued after its process died writes
            # none under this id, so a stream that closes with no ending frame means read the thread again.
            reply.running = True
            if stop_of(await graph_store(rt).meta(thread_id), run.id) is not None:
                reply.stopping = True
        elif not builder.ended:
            reply.stopped = True  # its process died; a run that recovers it writes a reply of its own
        # A reply a person stopped is kept though it said nothing, so the thread shows where it stopped.
        stopped_by_person = bool(reply.stopped and builder.ended)
        shown = (
            reply.content
            or reply.tool_calls
            or reply.widgets
            or reply.question
            or reply.error
            or reply.budget
            or stopped_by_person
        )
        if shown or (run.status == "running" and not reply.stopped):
            messages.append(reply)
        for e in finished_children.get(run.id, []):
            d = json_object(e.data)
            name = str(d.get("workflow") or "").replace("_", " ")
            outcome = f": {d['outcome']}" if d.get("outcome") else ""
            content = f"The {name} workflow ({d.get('childThreadId')}) finished{outcome}."
            messages.append(MessageDraft(id=f"m_{d.get('childThreadId')}", role="assistant", content=content, at=e.at))
    for m in messages:
        if m.id in feedback:
            m.feedback = MessageFeedback.model_validate(feedback[m.id]) if feedback[m.id] else None
        if m.widgets:
            # Widgets are frozen reply parts: an answered question is a copy in the submitted state.
            m.widgets = [
                w.model_copy(
                    update={
                        "state": "submitted",
                        "values": cast(dict[str, str], a["values"]),
                        "result": answered_line(w.fields, a),
                    }
                )
                if isinstance(w, FormWidget) and (a := answers.get((m.id, w.id))) is not None
                else w
                for w in m.widgets
            ]
    _answered_questions(messages, runs, superseded, gone)
    await _with_usage(rt, thread_id, runs, messages)
    shown = [m for m in messages if m.id not in superseded]
    last = shown[-1] if shown else None
    if last is not None and last.role == "assistant" and last.run_id is not None:
        kinds = {r.id: r.kind for r in runs}
        last.can_retry = retry_refusal(last, latest=True, kind=kinds.get(last.run_id)) is None
    return shown


def _answered_questions(
    messages: list[MessageDraft], runs: list[RunRow], superseded: set[str], gone: set[tuple[str, str]]
) -> None:
    """Each "which one?" question with its answer, which the run that took it keeps (one whose message was later
    replaced no longer counts), and the choices found gone."""
    answers: dict[str, Json] = {}
    for run in runs:
        given = json_object(json_object(run.input).get("input"))
        if (a := json_object(given.get("answered"))) and given.get("user_message_id") not in superseded:
            answers.setdefault(str(a.get("questionId")), a)
    for m in messages:
        if (q := m.question) is None:
            continue
        a = answers.get(q.id)
        m.question = q.model_copy(
            update={
                "choices": [
                    c.model_copy(update={"unavailable": "gone"}) if (q.id, c.id) in gone else c for c in q.choices
                ],
                "answer": QuestionReply.model_validate({"choiceId": a.get("choiceId"), "text": a.get("text")})
                if a
                else None,
            }
        )


async def _with_usage(rt: Runtime, thread_id: str, runs: list[RunRow], messages: list[MessageDraft]) -> None:
    """Each reply's model calls, tokens, cost and seconds, from one grouped read of the thread's model call
    records and the run's own start and finish."""
    if rt.usage is None or not runs:
        return
    totals = await rt.usage.totals_by_run(thread_id)
    by_reply = {assistant_id(r.id): r for r in runs}
    for m in messages:
        run = by_reply.get(m.id)
        if run is not None:
            m.usage = reply_usage(run, totals.get(run.id))


def reply_usage(run: RunRow, spent: Totals | None) -> StepUsage | None:
    """One run's spend as a reply and its trace both show it: the call log's sums, the seconds from start to finish."""
    if spent is None or not spent.calls:
        return None
    started, finished = run.created_at, run.finished_at
    seconds = (
        round((datetime.fromisoformat(finished) - datetime.fromisoformat(started)).total_seconds(), 1)
        if started and finished
        else None
    )
    return StepUsage(
        calls=spent.calls,
        input_tokens=spent.input_tokens,
        output_tokens=spent.output_tokens,
        cached_input_tokens=spent.cached_input_tokens,
        cost=f"{spent.cost:.2f}",
        seconds=seconds,
    )


def thread_base(rt: Runtime, row: StoredThread, messages: Sequence[ChatMessage]) -> Json:
    meta = json_object(row.meta)
    kb_ids = [str(k) for k in cast(list[Any], meta.get("kbIds") or [])]
    return {
        "id": row.id,
        "title": meta.get("title") or NEW_TITLE,
        "agent_id": meta.get("agentId"),
        "agent_name": meta.get("agentName"),
        "agent_version": meta.get("agentVersion") or 1,
        "kb_ids": [*kb_ids],
        # As kb-service named them when the thread opened; an older thread shows ids, never the seed's names.
        "kb_names": [str(n) for n in cast(list[Any], meta.get("kbNames") or [])] or [*kb_ids],
        "pinned": bool(meta.get("pinned")),
        "archived": bool(meta.get("archived")),
        "owner": meta.get("owner") or "",
        "created_at": row.created_at,
        "last_message_at": meta.get("lastMessageAt") or row.created_at,
        "message_count": len(messages),
        "start_agent_id": meta.get("startAgentId"),
        "start_agent_name": meta.get("startAgentName"),
        "test": bool(meta.get("test")),
    }


def thread_view(rt: Runtime, row: StoredThread, messages: Sequence[ChatMessage], me: Principal) -> ChatThread:
    about = documents_of(json_object(row.meta), messages) or None
    base = thread_base(rt, seen_by(me, row), messages)
    return ChatThread.model_validate({**base, "messages": messages, "document_ids": about})


def thread_row_view(rt: Runtime, row: StoredThread, messages: Sequence[ChatMessage], me: Principal) -> ChatThreadRow:
    last = next((m for m in reversed(messages) if m.content), None)
    return ChatThreadRow.model_validate(
        {
            **thread_base(rt, seen_by(me, row), messages),
            "preview": (last.content if last else "").replace("**", "")[:140],
            "widgets": sum(len(m.widgets or []) for m in messages),
            "citations": sum(len(m.citations or []) for m in messages),
        }
    )


def owned_by(meta: Json, me: Principal) -> bool:
    """Whose chat this is: by the owner's email, recorded since chat reads became owner only; older threads by name."""
    email = meta.get("ownerEmail")
    return email == me.email if email else meta.get("owner") == me.name


def may_read(meta: Json, me: Principal) -> bool:
    """chat.view, which every built-in role holds for its own threads only (ops_access): the person who started the
    thread reads it, admins included; an API key reads none."""
    owner = str(meta.get("ownerEmail") or (me.email if meta.get("owner") == me.name else ""))
    try:
        can(caller_of(me), "chat", "view", owner=owner or "-", what="this conversation", from_any_team=True)
    except Forbidden:
        return False
    return True


def may_read_thread(row: Json, me: Principal) -> bool:
    """Any graph thread, for the thread and event routes: a scoped API key reaches its own target only; an agent's chat
    or a call it made for a person (the chat graph) is read under `may_read`, with the person it ran for as owner; any
    other thread by the team rule the store already applies."""
    scope = key_scope(me)
    if scope is not None and graph_target(str(row["graph"])) != scope:
        return False
    person = person_of_thread(row)
    meta = json_object(row["meta"])
    # A run-API thread of the chat graph that names no person (no chat, no owner, started for nobody) is the team's.
    if person is None or not (person.email or meta.get("chat") or meta.get("owner")):
        return True
    return may_read({**meta, "ownerEmail": person.email} if person.email else meta, me)


# The event a question card's answer is logged as (routers/chat.py widget_action).
ANSWERED = "question_answered"


def answered_line(fields: list[FormWidgetField], answer: Json) -> str:
    """The answered card's line, and the answer the person's next message sends. It names nobody: only the chat's own
    person can have answered, and the logged event keeps who."""
    values = cast(dict[str, str], answer.get("values") or {})
    said = [
        (f.label, ", ".join(values[f.key].split("\n")) if f.type == "multi" else values[f.key])
        for f in fields
        if values.get(f.key)
    ]
    if not said:
        return "I don't know yet"
    return said[0][1] if len(fields) == 1 else ", ".join(f"{label}: {value}" for label, value in said)


def may_open_document(me: Principal) -> bool:
    """knowledge.view in the reader's team, what kb-service's search and item routes ask: a citation offers Open
    document, and a chat reply names the bases a conversation searches, only when this answers yes. A chat user chats
    on the agent's own bases without being told which they are."""
    try:
        can(caller_of(me), "knowledge", "view", team=me.team_id, what="this document")
    except Forbidden:
        return False
    return True


def require_choosing_kbs(me: Principal, *chosen: Sequence[str] | None) -> None:
    """Every way of choosing a chat's bases (a thread's `kbIds`, its settings' or one turn's `knowledgeBaseIds`) asks
    knowledge.view, before any base is looked up, so a refusal names none and an unknown base is refused like a known
    one. Choosing none names no base and is allowed."""
    if any(chosen):
        # Reads "Your role cannot view knowledge bases, so it cannot choose which ones this chat searches; ... can."
        what = "knowledge bases, so it cannot choose which ones this chat searches"
        can(caller_of(me), "knowledge", "view", team=me.team_id, what=what)


# The keys that name a chat's bases, in a thread's meta, its run values and the list's facets. What is stored keeps
# them, since the thread's turns search those bases; only what a person is shown has them emptied.
KB_KEYS = frozenset(
    {"kbIds", "kbNames", "startKbIds", "startKbNames", "kb_ids", "kb_names", "knowledgeBaseIds", "knowledge_base_ids"}
    | {"defaultKbIds", "kbs"}
)


def _emptied(value: JsonValue) -> JsonValue:
    return [] if isinstance(value, list) else {} if isinstance(value, dict) else None


def _search_without_bases(tool: object, given: JsonValue) -> JsonValue:
    """A knowledge search's input without the bases it ran on. Another tool's field of that name is its own."""
    if tool != SEARCH_KNOWLEDGE or not isinstance(given, dict):
        return given
    return {k: v for k, v in given.items() if k != "collections"}


def _no_bases(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        tool = value.get("tool") or value.get("name")
        return {
            k: _emptied(v) if k in KB_KEYS else _no_bases(_search_without_bases(tool, v) if k == "input" else v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_no_bases(v) for v in value]
    return value


def _settings_without_bases(s: EffectiveSettings) -> EffectiveSettings:
    sources = {k: v for k, v in s.sources.items() if k != "knowledgeBaseIds"}
    return s.model_copy(update={"knowledge_base_ids": [], "sources": sources})


def seen_by[T](me: Principal, value: T) -> T:
    """`value` as `me` is shown it: the bases a chat searches, by id or name, and those a knowledge search ran on, are
    named to a knowledge reader only (`may_open_document`). The one owner of that rule: each read of a thread for a
    person (a chat's view and row, its messages with their settings and calls, a call as it streams, the settings
    panel, the list's filter and facets, a graph thread's meta, its run state, its run events and a run's steps)
    passes what it answers through here, and nothing else hides the bases. The next turn reads the stored calls, not
    these: it is sent an earlier search only when the bases it ran on are known."""
    if may_open_document(me):
        return value
    shown: object
    match value:
        case StoredThread():
            shown = value.model_copy(update={"meta": _no_bases(json_object(value.meta))})
        case EffectiveSettings():
            shown = _settings_without_bases(value)
        case ToolCall():
            shown = value.model_copy(update={"input": _search_without_bases(value.name, value.input)})
        case ChatMessage():
            settings = value.settings and _settings_without_bases(value.settings)
            calls = value.tool_calls and [seen_by(me, c) for c in value.tool_calls]
            shown = value.model_copy(update={"settings": settings, "tool_calls": calls})
        case RunTrace():
            steps = [s.model_copy(update={"input": _search_without_bases(s.tool, s.input)}) for s in value.steps]
            shown = value.model_copy(update={"steps": steps})
        case ThreadSettings():
            overrides = value.overrides and value.overrides.model_copy(update={"knowledge_base_ids": None})
            limits = value.limits.model_copy(update={"knowledge_bases": []})
            effective = _settings_without_bases(value.effective)
            shown = value.model_copy(update={"limits": limits, "overrides": overrides, "effective": effective})
        case ChatListQuery():
            shown = replace(value, kbs=[])  # a filter on bases they are not shown is ignored
        case dict() | list():
            shown = _no_bases(cast(JsonValue, value))
        case _:
            shown = value
    return cast(T, shown)


def stamped_for(citations: list[Citation], opens: bool) -> list[Citation]:
    """`citations` with whether their knowledge document opens for one reader; a file's citation opens in Files."""
    return [c if c.file_id else c.model_copy(update={"may_open_document": opens}) for c in citations]


def may_read_run_steps(row: Json, me: Principal) -> bool:
    """A thread's run steps (the trace route): `may_read_thread`, and for a helper's thread `may_open_helper` too."""
    if not may_read_thread(row, me):
        return False
    meta = json_object(row["meta"])
    if not meta.get("calledBy"):
        return True
    return may_open_helper(me, cast(str | None, meta.get("agentTeamId") or row.get("team_id")))


def thread_reader(me: Principal) -> ThreadReader:
    """`may_read_thread`'s caller half, worked out once for a list (`store.thread_list.readable` is its row half): a
    scoped key's one graph, and chat.view for anyone's thread (`all`) or the caller's own (`own`), each probed through
    `can` as a row would ask it, so the dev caller, a key and a custom role answer as they do there."""
    scope = key_scope(me)
    graphs: tuple[str, ...] | None = None
    if scope is not None:
        kind, target = scope
        graph = f"agent:{target}" if kind == "agent" else target
        graphs = (graph,) if graph_target(graph) == scope else ()
    chat: Literal["none", "own", "all"] = "none"
    if may_read({"ownerEmail": "-"}, me):
        chat = "all"
    elif may_read({"ownerEmail": me.email}, me):
        chat = "own"
    return ThreadReader(graphs=graphs, chat=chat, email=me.email.strip().lower(), name=me.name)


async def chat_rows(rt: Runtime, me: Principal) -> list[StoredThread]:
    """The caller's own visible chat threads (`may_read`)."""
    rows = await graph_store(rt).thread_rows(CHAT_GRAPH)
    return [
        r
        for r in rows
        if json_object(r.meta).get("chat")
        and not json_object(r.meta).get("hidden")
        and may_read(json_object(r.meta), me)
    ]


async def chat_row(rt: Runtime, thread_id: str, me: Principal | None) -> StoredThread | None:
    """One visible chat thread by id: the caller's own, so anyone else, a teammate included, reads it as not found.
    `me=None` skips the owner rule for a review decision made from the thread, which the review policy authorises; the
    team rule still applies."""
    row = await graph_store(rt).thread_row(thread_id)
    if (
        row is None
        or row.graph != CHAT_GRAPH
        or not json_object(row.meta).get("chat")
        or json_object(row.meta).get("hidden")
    ):
        return None
    if (team := current_team()) is not None and row.team_id != team:
        return None
    if me is not None and not may_read(json_object(row.meta), me):
        return None
    return row


async def update_meta(rt: Runtime, thread_id: str, **patch: Any) -> None:
    # Locked: the whole meta is written back, so a key another request saves meanwhile would be lost.
    await graph_store(rt).merge_meta(thread_id, patch, updated_at=now_iso(), lock=True)


def summary(messages: Sequence[ChatMessage]) -> Json:
    """What a thread list reads from meta instead of rebuilding the messages; kept current after every turn."""
    last = next((m for m in reversed(messages) if m.content), None)
    return {
        "preview": (last.content if last else "").replace("**", "")[:140],
        "messageCount": len(messages),
    }


# A chat's list of the documents it is about keeps this many, the latest ones.
MAX_DOCUMENTS = 50


def about_documents(meta: Json, *found: str) -> Json:
    """The patch that adds `found` to the documents a chat is about: the ones opened beside it, made in it or changed
    in it. The Library finds a document's chat by them. Empty when the chat has them all."""
    held = [str(d) for d in cast(list[Any], meta.get("documentIds") or [])]
    new = [d for d in dict.fromkeys(found) if d not in held]
    return {"documentIds": list[JsonValue]([*held, *new][-MAX_DOCUMENTS:])} if new else {}


def written_in(messages: Sequence[ChatMessage]) -> list[str]:
    """The ids of the documents the chat's replies made or changed. Another app may have a tool of the same name: only
    ours answers an id with a revision."""
    calls = (c for m in messages for c in m.tool_calls or [] if c.name in WRITES_DOCUMENT and c.status == "success")
    ids = (item_id(c.output.get("id")) for c in calls if isinstance(c.output, dict) and "revision" in c.output)
    return [i for i in ids if i is not None]


def documents_of(meta: Json, messages: Sequence[ChatMessage]) -> list[str]:
    """The ids of the documents a chat is about, the first it met first. The replies are read beside the kept list,
    which is written only once a reply has ended."""
    kept = (item_id(d) for d in cast(list[Any], meta.get("documentIds") or []))
    return list(dict.fromkeys([*(d for d in kept if d is not None), *written_in(messages)]))


async def index_chat(rt: Runtime, row: StoredThread, messages: Sequence[ChatMessage]) -> None:
    """The thread's search row: title, agent, last reply and every question, as plain columns (store/chat_search)."""
    meta = json_object(row.meta)
    await index_thread(
        graph_store(rt).engine,
        {
            "thread_id": row.id,
            "team_id": row.team_id,
            "title": str(meta.get("title") or NEW_TITLE),
            "agent_name": str(meta.get("agentName") or ""),
            "preview": summary(messages)["preview"],
            "questions": "\n".join(m.content for m in messages if m.role == "user"),
            "updated_at": now_iso(),
        },
    )


async def store_summary(rt: Runtime, thread_id: str) -> None:
    """After a turn or a rename: the list's summary in meta and the thread's search row."""
    messages = (await messages_of(rt, [thread_id]))[thread_id]
    row = await graph_store(rt).thread_row(thread_id)
    about = about_documents(json_object(row.meta), *written_in(messages)) if row is not None else {}
    await update_meta(rt, thread_id, **summary(messages), **about)
    if row is not None:
        await index_chat(rt, row, messages)


BACKFILL_BATCH = 100


async def with_stored_summaries(rt: Runtime, owner_email: str, owner_name: str) -> None:
    """`with_summaries` for the caller's own threads that need it, found in SQL a batch at a time, so a list reads no
    other person's thread and a long history fills in over a few lists."""
    q = ChatListQuery(graph=CHAT_GRAPH, owner_email=owner_email, owner_name=owner_name)
    rows = await unsummarised_rows(graph_store(rt).engine, q, limit=BACKFILL_BATCH)
    await with_summaries(rt, rows)


async def with_summaries(rt: Runtime, rows: list[StoredThread]) -> None:
    """Threads written before summaries or search rows were kept get them once, here, so later lists read meta only
    and search reads its own columns."""
    indexed = await indexed_ids(graph_store(rt).engine, [r.id for r in rows])
    missing = [r for r in rows if "messageCount" not in json_object(r.meta) or r.id not in indexed]
    if not missing:
        return
    msgs = await messages_of(rt, [r.id for r in missing])
    # One order for every list: two lists of one person write the same rows, each in one transaction, and would
    # otherwise each wait for a row the other holds.
    for r in sorted(missing, key=lambda r: r.id):
        rid = r.id
        s = summary(msgs[rid])
        r.meta = {**json_object(r.meta), **s}
        await update_meta(rt, rid, **s)
        await index_chat(rt, r, msgs[rid])


async def matching_ids(rt: Runtime, search: str) -> set[str]:
    """Chat threads whose title, agent, last reply or any question the person asked contains `search`."""
    return await matching_threads(graph_store(rt).engine, search)
