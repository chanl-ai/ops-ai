"""One agent turn on the Strands loop (spec 15 section 4, docs/design/agents-v2/runtime-contract-and-strands-loop.md).

The loop drives model steps; the kernel owns everything that crosses a boundary: context assembly, tool calls
through the executor port with idempotency keys, gated writes ending the turn as an `Interrupt`, and resuming from
one. The agent object is built per turn and holds no state between turns.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal, cast

from jsonschema import Draft202012Validator

from ops_contracts.knowledge_answer import (
    cited_numbers,
    numbered_block,
    only_asks,
    refusal_only,
    renumbered,
    states_no_answer,
)
from ops_contracts.skill_run import SkillRunState, grant_token
from ops_service_kit.http import Json
from ops_service_kit.ids import action_id, input_hash
from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import CUT_OFF, DECLINED, EMPTY, FILTERED
from ops_service_kit.narrow import json_object

from . import (
    answer_check,
    contract,
    guard,
    joining,
    judge,
    loop_kinds,
    modes,
    pii,
    present,
    prompt_writer,
    search,
    step_tools,
    steps,
    stopping,
    structured,
    tool_runner,
)
from . import ask as asking
from . import plan as planner
from . import skills as skillset
from .context import (
    Start,
    Tail,
    UnknownVariableError,
    assemble,
    build,
    instructions_for,
    start_of,
    tail_of,
    tokens_of,
)
from .events import (
    CitationsReady,
    Interrupted,
    KernelEvent,
    ModeChanged,
    PlanChanged,
    SkillRunChanged,
    StatusChanged,
    TextDelta,
    TextReplaced,
    ToolInputAvailable,
    ToolOutput,
    TurnFinished,
)
from .ports import (
    BudgetReachedError,
    KernelPorts,
    KnowledgeUnavailableError,
)
from .structured import BUDGET_CODES, refusal_code
from .turn_state import (
    BUILTIN_LIMIT,
    NOT_RUN,
    NOT_TRIED,
    SEARCH_KNOWLEDGE,
    SHOWN,
    UNGRANTED,
    BuiltinLimitReached,
    FirstAnswer,
    ToolLimitExceeded,
    TurnedBack,
    TurnLimitReached,
    TurnState,
    added,
    told_before,
    with_numbers,
)
from .types import (
    CITED_CHARS,
    TOOL_SEARCH_ABOVE,
    BaseAnswer,
    CitationRef,
    EarlierRun,
    Guardrail,
    GuardrailFired,
    GuardrailRef,
    Interrupt,
    KnowledgeFound,
    Passage,
    PastCall,
    PastSource,
    PendingCall,
    Plan,
    Question,
    Resume,
    Skill,
    TokenUsage,
    ToolCallRecord,
    ToolGrant,
    TranscriptMessage,
    TurnRequest,
    TurnResult,
)

if TYPE_CHECKING:
    from .pauses import KeptResult
    from .strands_loop.state import KeptCall

log = get_logger(__name__)


# A change the model sent before its plan and not again: what it is told of it with the plan's result, how it is
# asked when its answer leaves the change unsent, and what the person reads when the reply ends with it unsent.
NOT_SENT_YET = "{tools}: not sent yet, and nobody has been asked to approve it. Call it now{same_step}."
UNFINISHED = "Your reply is not finished. "
UNFINISHED_HOW = (
    " If it should not be made, answer again and say that it was not sent; never that it was, or that it waits for "
    "approval."
)
NOT_SENT = "A change in this reply was not sent, and nobody was asked to approve it."
# How the model is asked for the answer it left out, and what it is told when the reply may have made a change by then.
NO_ANSWER = "Your last message was empty, so the person has no answer. Answer them now."
NOTHING_MORE = " What you did stands: tell them what was done, and do not do it again."
# What the model is told of a change refused for want of a plan, and of one whose plan the person declined.
NOT_PLANNED, NOT_WANTED = (json.dumps({"error": why}) for why in (modes.PLAN_FIRST, modes.PLAN_DECLINED))
# The kernel's own tools: they reach no system, so they say nothing about whether a read succeeded.
KERNEL_TOOLS = (present.NAME, search.NAME, skillset.NAME, planner.NAME, asking.NAME, *step_tools.NAMES)


__all__ = ["BUDGET_CODES", "BUILTIN_LIMIT", "SEARCH_KNOWLEDGE", "refusal_code", "refusal_text", "run_turn"]


def refusal_text(status: int, body: object) -> str:
    """What a person reads for a refused model call: the message models-service wrote for its code, which says what
    happened and what to do. Its envelope always carries a code; a body without one (a proxy's page, or a gateway's
    JSON with only a message) is never shown, only the status."""
    code = refusal_code(body)
    said = _refusal_field(body, "message") if code else None
    return said or f"The model call was refused ({status} {code or 'error'})."


def _refusal_field(body: object, name: str) -> str | None:
    fields = json_object(body)
    inner = fields.get("error")
    value = inner.get(name) if isinstance(inner, dict) else fields.get(name)
    return str(value) if value else None


# The step number a result read before the turn's first model step is judged under: no model step has it.
BEFORE_THE_TURN = -1
# A run's result in the system prompt is cut here, as an earlier read's line is.
EARLIER_RUN_CHARS = 700


def _present(state: TurnState) -> contract.LoopTool:
    """The built-in present tool: a shaped part on the call record, no port behind it (present.py). An agent's widgets
    and composition widen it per turn; each shown part counts toward the agent's widgets per turn."""
    g = state.grants[present.NAME]
    cap = state.req.settings.widgets_per_turn

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", present.NAME, arguments)
        if (over := state.charge_builtin(ctx.run_step)) is not None:
            rec.status, rec.output = "error", {"error": over}
            return {"error": over}
        if told_before(state.present_closed, ctx.run_step):
            # The model was told to stop and called again: end the turn with what it has shown, so a model that
            # ignores the refusal cannot spend the rest of the step limit.
            rec.status, rec.output = "error", {"error": "Stopped: present was called again after the widget limit."}
            raise WidgetLimitReached("present was called again after the per-answer widget limit.")
        if cap is not None and state.shown >= cap:
            if state.present_closed is None:
                state.present_closed = ctx.run_step
            # Said as an instruction: a model told only the limit keeps retrying until the step limit ends the turn.
            why = f"This agent shows at most {cap} widgets in one answer. Do not call present again; answer in text."
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        replies, refused = present.follow_ups(arguments)
        if refused is not None:
            rec.status, rec.output = "error", {"error": refused}
            return {"error": refused}
        rest = {k: v for k, v in arguments.items() if k != "followUps"}
        if replies is not None and present.only_follow_ups(arguments):
            # Quick replies alone: nothing is drawn but the chips under the reply.
            rec.status, rec.output, rec.view = "ok", {"offered": replies}, {"followUps": [*replies]}
            return {"offered": replies}
        shown, said = present.run(rest, state.req.settings, {t.name for t in state.req.tools})
        if shown is None:
            rec.status, rec.output = "error", {"error": said}
            return {"error": said}
        drawn = [p for r in state.records.values() if isinstance(p := (r.view or {}).get("part"), dict)]
        if present.already_shown(shown, drawn):
            # The rows a tool's result already drew this turn: nothing is shown twice.
            rec.status, rec.output = "ok", {"presented": "already shown"}
            return {"presented": "already shown", "note": SHOWN}
        state.shown += 1
        rec.status, rec.output = "ok", {"presented": said}
        rec.view = {"part": shown, **({"followUps": [*replies]} if replies else {})}
        return {"presented": said}

    # Still offered after a refusal: a model that calls it again reaches `call`, which ends the turn. Withdrawing the
    # tool instead leaves the loop answering "unknown tool" and the model retrying until the step limit.
    return _builtin(state, g, call, lambda: True)


def _ask(state: TurnState) -> contract.LoopTool:
    """The built-in question tool: the card is the call's view, and the call ends the turn."""

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", asking.NAME, arguments)
        if (over := state.charge_builtin(ctx.run_step)) is not None:
            rec.status, rec.output = "error", {"error": over}
            return {"error": over}
        card, why = asking.given(arguments)
        if why is not None:
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        state.shown += 1
        rec.status, rec.output, rec.view = "ok", {"asked": True}, {"question": card}
        raise QuestionAsked("the agent asked the person a question")

    return _builtin(state, state.grants[asking.NAME], call, lambda: True)


def _question(state: TurnState, question: Question) -> contract.LoopTool:
    """The caller's question (types.Question): the card is the call's view, and the call ends the turn."""
    g = question.grant

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", g.name, arguments)
        if (over := state.charge_builtin(ctx.run_step)) is not None:
            rec.status, rec.output = "error", {"error": over}
            return {"error": over}
        card, why = await question.ask(arguments, f"{state.req.run_id}:{rec.tool_call_id}")
        if why is not None:
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        state.shown += 1
        rec.status, rec.output, rec.view = "ok", {"asked": True}, {question.view: card}
        raise QuestionAsked("the agent asked the person to choose")

    return replace(_builtin(state, g, call, lambda: True), holds=question.held)


def _own(req: TurnRequest) -> set[str]:
    """The built-in tools of this turn, the caller's question among them."""
    return {*KERNEL_TOOLS, *([req.question.grant.name] if req.question else [])}


def _builtin(
    state: TurnState,
    grant: ToolGrant,
    call: Callable[[contract.CallContext, Json], Awaitable[Any]],
    when: Callable[[], bool],
) -> contract.LoopTool:
    """A kernel tool, offered on a step that offers tools at all while `when` holds."""

    async def offered(ctx: contract.CallContext) -> bool:
        return when() and state.offered(ctx, builtin=True)

    return contract.LoopTool(grant.name, grant.description, grant.input_schema, call, offered)


def _endpoint(model: contract.ModelEndpoint) -> contract.ModelEndpoint:
    """The turn's endpoint, refused when it has no client: Strands would build its own from the environment's key,
    which would reach the provider past the gateway's budget and tenant."""
    if model.client is None:
        raise TypeError("The turn's model endpoint has no OpenAI-compatible client.")
    return model


def _counted(endpoint: contract.ModelEndpoint, count: Callable[[TokenUsage], None]) -> contract.ModelEndpoint:
    """`endpoint`, which gives `count` what each finished call spent as well, on its fallback too."""
    told = endpoint.answered

    def answered(spent: TokenUsage, took: float) -> None:
        count(spent)
        if told is not None:
            told(spent, took)

    spare = _counted(endpoint.fallback, count) if endpoint.fallback is not None else None
    return replace(endpoint, answered=answered, fallback=spare)


def _chat(messages: list[Json]) -> list[Json]:
    """The loop's messages as chat messages for a call made outside the loop (structured.py)."""
    from . import strands_loop  # noqa: PLC0415 - the library is large; imported only when a turn runs on it

    return strands_loop.chat_messages(messages)


# What a node of a strict schema may carry. A node must say what it holds through one of _SHAPE; any keyword outside
# _STRICT_KEYS (patternProperties, oneOf, allOf, default, unevaluatedProperties, ...) makes the schema loose.
_SHAPE = frozenset({"type", "$ref", "anyOf", "enum", "const"})
_STRICT_KEYS = _SHAPE | {
    "properties", "required", "additionalProperties", "items", "$defs", "definitions", "description", "title",
    "format", "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minItems",
    "maxItems",
}  # fmt: skip


def _closed(schema: object) -> bool:
    """The schema is an object and every node in it, at any depth, has the shape OpenAI's strict mode accepts: each
    object refuses extra keys and requires all its properties, each node says what it holds, and no node uses a keyword
    strict mode lacks. Walks only the subschema keywords, so a field's name is never read as a keyword."""
    if not isinstance(schema, dict):
        return False
    root = cast(Json, schema)
    return root.get("type") == "object" and _strict_node(root)


def _strict_node(schema: object) -> bool:
    if not isinstance(schema, dict):
        return False
    node = cast(Json, schema)
    if not set(node) <= _STRICT_KEYS or not set(node) & _SHAPE:
        return False
    kind = node.get("type")
    kinds = cast(list[object], kind) if isinstance(kind, list) else [kind]
    subs: list[object] = []
    if "object" in kinds or "properties" in node or "additionalProperties" in node:
        props = node.get("properties", {})
        required = node.get("required", [])
        if (
            node.get("additionalProperties") is not False
            or not isinstance(props, dict)
            or not isinstance(required, list)
        ):
            return False
        fields = cast(Json, props)
        if set(fields) != set(cast(list[object], required)):
            return False
        subs.extend(fields.values())
    if "items" in node:
        subs.append(node["items"])
    if "anyOf" in node:
        if not isinstance(listed := node["anyOf"], list):
            return False
        subs.extend(cast(list[object], listed))
    for k in ("$defs", "definitions"):
        if k in node:
            if not isinstance(named := node[k], dict):
                return False
            subs.extend(cast(Json, named).values())
    return all(_strict_node(s) for s in subs)


def _response_format(schema: Json | None) -> Json | None:
    if schema is None:
        return None
    spec: Json = {"name": "final_result", "description": "The step's answer, matching its schema", "schema": schema}
    # Anthropic's OpenAI-compatible endpoint refuses a json_schema format without `strict`; OpenAI refuses `strict`
    # on a schema with optional properties or open objects. A closed schema (every AI step's) is sent strict.
    if _closed(schema):
        spec["strict"] = True
    return {"type": "json_schema", "json_schema": spec}


# How much of a reply that is not the asked-for JSON a schema failure keeps.
REPLY_SHOWN = 200


def _schema_check(state: TurnState, schema: Json | None) -> Callable[[str], str | None] | None:
    """What is wrong with a final answer against the turn's schema, or None when it matches."""
    if schema is None:
        return None
    validator = Draft202012Validator(schema)

    def check(text: str) -> str | None:
        state.schema_reply = text[:REPLY_SHOWN]
        try:
            value = json.loads(text)
        except ValueError:
            state.schema_problem = "the answer: it is not JSON"
            return state.schema_problem
        found: list[Any] = list(validator.iter_errors(value))  # pyright: ignore[reportUnknownMemberType]
        problems = sorted(found, key=lambda e: [str(p) for p in e.absolute_path])
        if not problems:
            return None
        where = "/".join(str(p) for p in problems[0].absolute_path) or "the answer"
        state.schema_problem = f"{where}: {problems[0].message}"
        return state.schema_problem

    return check


def _unfinished(state: TurnState) -> Callable[[], str | None]:
    """What to ask the model when its answer leaves a change unsent (`TurnState.still_to_send`), is no answer
    (`_without_answer`) or fails the caller's check (`_checked_reply`), or None. A question it wrote as data is first
    put in words (`ask.in_words`)."""
    unsent, without_answer, checked_reply = _unsent(state), _without_answer(state), _checked_reply(state)

    def ask() -> str | None:
        if (asked := asking.in_words(state.text[state.words_from :])) is not None:
            state.text = "\n\n".join(t for t in (state.text[: state.words_from].rstrip(), asked) if t)
        return unsent() or without_answer() or checked_reply()

    return ask


def _checked_reply(state: TurnState) -> Callable[[], str | None]:
    """What the caller's check of the reply (TurnRequest.check_reply) sends the model back with, once and only while a
    step is left that offers its tools. The answer stands until the second try has something of its own to show."""
    asked = False

    def ask() -> str | None:
        nonlocal asked
        check = state.req.check_reply
        if check is None or asked or state.req.resume is not None or state.closed(state.step + 1):
            return None
        if (words := check(state.grants, state.records.values(), state.text)) is None:
            return None
        asked = True
        if state.text.strip():
            state.first, state.first_shown = FirstAnswer(state.text, state.words_from, bool(state.shown_text)), True
        return UNFINISHED + words

    return ask


def _drop_first(state: TurnState) -> TextReplaced | None:
    """Takes the first answer down, now that the second try has something of its own to show."""
    if not state.first_shown:
        return None
    state.first_shown, state.text, state.words_from = False, "", 0
    if not state.shown_text:
        return None
    state.shown_text = ""
    return TextReplaced("")


def _first_back(state: TurnState) -> TextReplaced | None:
    """A second try that ends badly leaves the first answer, not an empty reply or half of another one."""
    if state.first is None or state.first_shown:
        return None
    state.first_shown, state.text, state.words_from = True, state.first.text, state.first.words_from
    if not state.first.seen:
        return None
    state.shown_text = state.first.text
    return TextReplaced(state.first.text)


def _without_answer(state: TurnState) -> Callable[[], str | None]:
    """What to ask the model when its last step wrote nothing and showed nothing, once a reply. A second time, or with
    no step left to answer in, the reply ends as one with no answer. The words of its earlier steps are none: they say
    what it was about to do. A reply that may have made a change is asked with no tool to make it again."""
    asked = False

    def ask() -> str | None:
        nonlocal asked
        if state.text[state.words_from :].strip() or _ended_by_showing(state):
            return None
        if asked or state.last_step(state.step):
            raise contract.ReplyEnded("empty")
        asked = True
        if not _may_have_changed(state):
            return UNFINISHED + NO_ANSWER
        state.tools_closed = True
        return UNFINISHED + NO_ANSWER + NOTHING_MORE

    return ask


def _closes(tool: str, arguments: Json) -> bool:
    """Whether a call only closes or decorates the reply, so the words written beside it are the answer: quick replies
    alone, and the end of a skill or of its step. A step that leaves another to do does not close it (`run_turn`)."""
    return tool in (step_tools.STEP_DONE, step_tools.EXIT) or (
        tool == present.NAME and present.only_follow_ups(arguments)
    )


def _ended_by_showing(state: TurnState) -> bool:
    """Whether the reply's last calls are its ending without a word: they drew something for the person, asked for an
    account or passed the conversation on. A plan is what is still to be done; quick replies and the kernel's other
    tools that draw nothing are looked past."""
    if state.passed_on or (state.asks_app is not None and state.asked_at is not None):
        return True
    calls = [(state.made_at[i], _drew(r), r.tool) for i in state.order for r in [state.records[i]]]
    counted = [(step, drew) for step, drew, tool in calls if drew or tool not in _own(state.req)]
    return any(drew for step, drew in counted if step == counted[-1][0])


def _drew(rec: ToolCallRecord) -> bool:
    return rec.status == "ok" and rec.tool != planner.NAME and not {"part", "fields"}.isdisjoint(rec.view or {})


def _may_have_changed(state: TurnState) -> bool:
    """Whether a call of this reply may have made a change, before a pause it goes on from too: a change or a workflow
    that was sent, however it ended, and a helper agent, whose own calls are not known here."""
    resume = state.req.resume
    declined = resume is not None and resume.decision == "rejected" and resume.interrupt.nested is None
    kept_back = {*state.not_run, *([resume.interrupt.pending_call.tool_call_id] if resume and declined else [])}
    called = {r.tool for i, r in state.records.items() if i not in kept_back} | state.called_before
    grants = [state.grants.get(tool) for tool in called.difference(_own(state.req))]
    return bool(state.req.ran_calls) or any(g is None or g.access != "read" or modes.is_helper(g) for g in grants)


def _unsent(state: TurnState) -> Callable[[], str | None]:
    """What to ask the model when its answer leaves a change unsent, or None. Not when the next step could not make the
    call: the last one offers no tool, past the call limit none is run, and a skill's step keeps others from being
    called. Never in a reply that goes on from a decline: the person would be asked again. Asked at most once while the
    reply has no plan and once after it wrote one: an ask answered with the plan alone has not yet asked for the
    change."""
    declined = state.req.resume is not None and state.req.resume.decision == "rejected"
    asked: set[bool] = set()

    def ask() -> str | None:
        if declined or (planned := state.plan is not None) in asked:
            return None
        left = [] if state.closed(state.step + 1) else state.still_to_send()
        if not (tools := [t for t in left if t in state.grants and state.barred(t) is None]):
            return None
        asked.add(planned)
        same_step = "" if planned else ", in the same step as the plan"
        return UNFINISHED + NOT_SENT_YET.format(tools=", ".join(tools), same_step=same_step) + UNFINISHED_HOW

    return ask


def _loop_raised(e: Exception) -> Exception:
    """A loop's stop as the exception the turn's endings handle."""
    if isinstance(e, contract.StepLimitReached):
        return TurnLimitReached(str(e))
    if isinstance(e, contract.LoopRefused) and e.status == 429 and refusal_code(e.body) in BUDGET_CODES:
        return BudgetReachedError()
    return e


async def _closing_answer(
    *,
    endpoint: contract.ModelEndpoint,
    guard_model: contract.ModelEndpoint,
    rules: list[Guardrail],
    start: Start,
    tail: Tail,
    exchanged: list[Json],
    params: Json,
) -> str:
    """The reply's one request at its budget: an answer in text from what the turn has read, with no tool offered.
    Empty when the request fails, or when a guardrail stops the answer or cannot check it: an unchecked answer is
    never sent."""
    try:
        built = build("closing", start, [*_chat(exchanged), {"role": "user", "content": CLOSING_PROMPT}], tail)
        said = await structured.ask(
            endpoint, system=built.system, messages=built.messages, purpose="closing", params=params
        )
        text = said.text
        if text and rules and await guard.check(guard_model, rules, text) is not None:
            return ""
    except Exception:  # the reply then ends with the budget notice alone
        return ""
    return text


class WidgetLimitReached(TurnLimitReached):
    """present called after the per-answer widget limit refused it and was withdrawn. Ends the turn with the
    text and widgets it already has."""


class QuestionAsked(WidgetLimitReached):
    """The agent asked the person a question (ask.py): the turn ends with its card; the answer is the next message."""


class NobodyToAsk(Exception):
    """A turn with nobody in the conversation called the question tool it was not offered."""


# How a skill whose text stands in the instructions came into the turn (context.tail_of).
CARRIED_AS = ("carried", "picked")


def _withhold(state: TurnState, guarded: bool) -> TextReplaced | None:
    """A guarded turn that ends any way but a passed check keeps none of its unchecked text in the stored message or
    the result. Text it streamed is cleared from the screen too (the TextReplaced to send); text it held was never
    shown."""
    if not guarded:
        return None
    if state.shown_text:
        state.retracted, state.shown_text, state.text = state.shown_text, "", ""
        return TextReplaced("")
    state.withheld, state.text = state.text, ""
    return None


def _replace(state: TurnState, text: str, *, guardrail: bool = False) -> TextDelta | TextReplaced:
    """Sends `text` as the answer: a delta when nothing is on screen yet, else a replacement of what streamed. Only a
    guardrail's replacement records what streamed for the audit (TurnResult.retracted): the end check rewording an
    answer takes nothing back from the person."""
    shown = state.shown_text
    state.text = text
    if not shown:
        return TextDelta(text)
    if guardrail and text != shown:
        state.retracted = shown
    state.shown_text = text
    return TextReplaced(text)


def _fired(hit: guard.Hit, when: str) -> GuardrailFired:
    r = hit.rule
    return {"guardrailId": r.guardrail_id, "version": r.version, "name": r.name, "topic": hit.topic, "when": when}


def _plan(state: TurnState) -> contract.LoopTool:
    """The built-in plan tool (plan.py), charged to neither the tool cap nor the built-in cap. The model sends the plan
    once; it then ticks itself as each step's reads come back (_tick_plan), so the tool is offered only while the turn
    has no plan, and no model step is ever spent on ticking it."""
    g = state.grants[planner.NAME]

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", planner.NAME, arguments)
        if state.plan is not None:
            rec.status, rec.output = "error", {"error": planner.KEPT}
            return {"error": planner.KEPT}
        new, why = planner.given(arguments)
        if why is None:
            assert new is not None
            why = planner.check(None, new, replan=False, replans=0)
        if why is not None:
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        assert new is not None
        if state.req.loop.review_plan and not ctx.tool_call_approved:
            # Paused before the plan is kept: the approved call runs this again and keeps it; a rejected one is told.
            rec.status = "gated"
            raise contract.LoopPause(PLAN_REVIEW, None)
        state.plan, state.plan_call = new, rec.tool_call_id
        state.mode("plan", modes.reason_of(arguments))
        state.events.append(PlanChanged(new, 1))
        said = planner.answer(new)
        rec.status, rec.output, rec.view = "ok", said, {"part": planner.part(new)}
        if tools := [t for t in state.unsent() if t in state.grants]:
            # Read by the model only: one that takes the plan for the change says that it waits for approval.
            told = NOT_SENT_YET.format(tools=", ".join(tools), same_step=", unless you did in this same step")
            return {**said, "notSent": told}
        return said

    return _builtin(state, g, call, lambda: state.plan is None and state.free())


def _tick_plan(state: TurnState) -> ToolOutput | None:
    """At the start of each model step: when the step that just ended read something, the plan's current step is done
    and the next one starts, with a fresh tool-call budget and max_steps more loop steps, as one ask has. A step
    that started runs is done only when all of them have ended, and one that waits for an account not by the reads
    made beside that ask, nor by a later reply's reads of other apps. A plan a call changed since it was drawn (it
    named its run) is drawn again."""
    if state.plan is None or state.plan_call not in state.records:
        return None
    rec = state.records[state.plan_call]
    # A step whose run did not finish before this turn stays failed in it: another read does not make it done.
    stays = (
        state.waits()
        or state.asks_account()
        or _change_lost(state) is not None
        or (state.plan_settled and planner.run_did_not_finish(state.plan))
    )
    if planner.finished(state.plan) or state.step not in state.read_steps or stays:
        if state.plan_drawn:
            return None
        state.plan_drawn = True
        return ToolOutput(rec)
    state.plan = planner.ticked(state.plan)
    state.granted_calls, state.cap_told_step = 0, None
    state.asks_app, state.ticked_at = None, state.step
    more = state.req.settings.max_steps
    state.step_limit = state.limit() + more
    rec.view = {"part": planner.part(state.plan)}
    state.plan_drawn = True
    return None if state.plan_held_back else ToolOutput(rec)


def _change_lost(state: TurnState, waits: str | None = None) -> str | None:
    """How a change that was not made ends the plan's step: declined, when the step waited for that decision or a
    helper's change was, or sent and answered with an error or not at all, now, before the pause the reply goes on
    from, or in the reply that left the plan open. The plan then stands still: nothing else the reply does finishes a
    step. While the step `waits` for an account, the call that asked for it is not lost: it is what the step waits to
    make."""
    resume = state.req.resume
    before = resume.interrupt.plan if resume is not None and resume.decision == "rejected" else None
    if state.change_declined or (before is not None and planner.waits_for_approval(before)):
        return planner.NOT_APPROVED
    asking = state.asking if waits == planner.ACCOUNT else set[str]()
    left_out = state.not_run | {i for i in asking if state.records[i].server == state.asks_app}
    failed = (r for i, r in state.records.items() if i not in left_out)
    if state.lost_before or any(r.status == "error" and r.access != "read" for r in failed):
        return planner.NOT_FINISHED
    return planner.over(state.plan) if state.plan is not None else None


def _approved_ran(state: TurnState) -> ToolCallRecord | None:
    """The call approved before this reply, once it ran and ended."""
    if state.req.resume is None or state.req.resume.decision != "approved":
        return None
    rec = state.records.get(state.req.resume.interrupt.pending_call.tool_call_id)
    return rec if rec is not None and rec.status == "ok" and not rec.not_ended else None


def _failed_before(state: TurnState, results: list[KeptResult]) -> bool:
    """Whether a change the paused reply sent failed, read from what the pause keeps: an error, with a note or alone,
    is how a failed call is told to the model. A tool the agent holds no more counts as a change, and a call that was
    never tried does not count."""
    reads = {name for name, grant in state.grants.items() if grant.access == "read"}
    said = [json_object(r.output) for r in results if r.tool not in reads]
    failed = [answer["error"] for answer in said if "error" in answer and answer.keys() <= {"error", "note"}]
    return any(not str(error).startswith(NOT_TRIED) for error in failed)


def _waits_again(state: TurnState) -> Plan | None:
    """The plan of a reply that goes on after one decision and pauses for the next: as it stood at the first, when its
    step waited for that. None when this is the reply's first change to be decided."""
    resume = state.req.resume
    before = resume.interrupt.plan if resume is not None else None
    if resume is None or before is None or resume.interrupt.pending_call.tool == planner.NAME:
        return None
    if not planner.waits_for_approval(before):
        return None
    now = planner.step_runs(state.plan) if state.plan is not None else []
    return planner.again(before, [r for r in now if r in state.open_runs])


def _plan_left(
    state: TurnState, waits: str | None, *, answered: bool = False, app: str | None = None, cut: bool = False
) -> ToolOutput | None:
    """A plan the turn stops before finishing, redrawn on its part. Stopped for a person (`waits`, one of
    planner.WAITS: an approval, a question, an account a call asked for): its current step waits. Answered with nothing
    waiting: the answer finishes the step being worked, and steps never started are skipped. A change that was not made
    ends the step so (`_change_lost`), whatever the reply then asks for; but while it asks for an approval, only one
    an earlier reply told does. Another failed call of the step, or a change left unsent, leaves it not finished.
    While a run of the step being worked is not known to have ended, the step stays being worked however the
    reply stops (with what it waits for), and so does a plan whose runs ended before a reply that read nothing. An
    account an earlier reply asked for stays what the step waits for, whatever else this reply stops for, unless that
    is a call to its app (`app`); a reply that answered without that app is the last to carry the plan. Cut short
    (`cut`) once its approved change ran, the reply leaves that step done.

    With more than one change to decide, the step that waited waits until the last decision. No plan is drawn after
    it: each change has a card of its own, and nothing says which step it was for."""
    if state.plan is None or state.plan_call not in state.records:
        return None
    rec = state.records[state.plan_call]
    if waits == planner.APPROVAL and (again := _waits_again(state)) is not None:
        state.plan, rec.view, state.plan_drawn = again, {"part": planner.part(again)}, True
        return ToolOutput(rec)
    if state.plan_held_back:
        rec.view = None
        return None
    if planner.finished(state.plan):
        return None
    calls = [r for r in state.records.values() if r.tool not in _own(state.req)]
    going, ran = any(r.not_ended for r in calls), _approved_ran(state)
    failed = state.left_unsent or any(
        r.status == "error" and state.made_at.get(r.tool_call_id, 0) > state.ticked_at for r in calls
    )
    unasked = state.asks_app is not None and state.asked_at is None
    if unasked and app != state.asks_app:
        waits = planner.ACCOUNT
    lost = planner.over(state.plan) if waits == planner.APPROVAL else _change_lost(state, waits)
    if state.waits():
        state.plan = planner.held(state.plan, None if lost else waits, state.asks_app, lost)
    elif lost is not None:
        state.plan = planner.ended(state.plan, lost)
    elif state.plan_settled and (planner.run_did_not_finish(state.plan) or (waits is None and not state.read_steps)):
        pass
    elif cut and waits is None and ran is not None and state.made_at[ran.tool_call_id] > state.ticked_at:
        state.plan = planner.settled(state.plan)
    elif answered and waits is None and not failed and not going:
        state.plan = planner.closed(state.plan)
    else:
        state.plan = planner.paused(state.plan, waits, None if answered and unasked else state.asks_app)
    rec.view = {"part": planner.part(state.plan)}
    state.plan_drawn = True
    return ToolOutput(rec)


def _cut_short(state: TurnState, guarded: bool, *, notice: bool = False) -> list[KernelEvent]:
    """What a reply that ends before its answer (Stop, a limit, an error) sends first: the first answer back when a
    second try ends so, before the ending adds anything to the text; its unchecked text cleared, the
    plan's step being worked drawn done when its approved change ran, else not finished, or waiting again for an
    account, so none looks as if it were still being worked, and the line for a change it leaves unsent
    (`_unsent_named`). With a `notice` to come, the caller sends that line after it."""
    back = _first_back(state)
    held = _plan_left(state, planner.ACCOUNT if state.asks_app else None, cut=True)
    sent: list[KernelEvent | None] = [back, _withhold(state, guarded), held]
    return [*(e for e in sent if e is not None), *([] if notice else _unsent_named(state))]


def _unsent_named(state: TurnState) -> list[KernelEvent]:
    """The line for a change a reply that ends before its answer leaves unsent, which its text may say is waiting: the
    last thing the reply says."""
    if not state.still_to_send():
        return []
    said = _not_sent_line(state)
    state.text += said
    return [TextDelta(said)]


def _not_sent_line(state: TurnState) -> str:
    return f"\n\n{NOT_SENT}" if state.text.strip() else NOT_SENT


def _kept_unsent(
    steps_made: list[list[KeptCall]], resume: Resume
) -> tuple[dict[str, TurnedBack], set[tuple[str, str]]]:
    """The changes a paused turn had refused for want of a plan (`TurnState.turned_back`), read from the calls its
    pause keeps, each with what was sent of it since, and those of a plan the person declined
    (`TurnState.declined`): what was refused up to that plan or sent in its step. The call `resume` decides on counts
    as sent, as the person was asked about it: an agent that lost its tool since never has it on record again."""
    decided = resume.interrupt.pending_call
    declining = resume.decision == "rejected" and decided.tool == planner.NAME
    kept: dict[str, TurnedBack] = {}
    refused: set[tuple[str, str]] = set()
    declined: set[tuple[str, str]] = set()
    for step, calls in enumerate(steps_made, -len(steps_made)):
        refused |= {(c.tool, input_hash(c.arguments)) for c in calls if c.told in (None, NOT_PLANNED)}
        plans = [c.told for c in calls if c.tool == planner.NAME]
        if any(declining if told is None else told.startswith(contract.DECLINED) for told in plans):
            declined |= refused
            kept.clear()
            continue
        for call in calls:
            asked = input_hash(call.arguments)
            if call.told == NOT_WANTED:
                continue
            if call.told == NOT_PLANNED:
                if call.tool not in kept or kept[call.tool].step != step:
                    kept[call.tool] = TurnedBack(step, 0)
                kept[call.tool].inputs.add(asked)
                kept[call.tool].sent.clear()
            elif call.tool in kept and (
                call.told is not None or (call.tool, asked) == (decided.tool, decided.input_hash)
            ):
                kept[call.tool].sent.add(asked)
    return kept, declined


def _run_line(run: EarlierRun, said: str | None = None) -> str:
    """One of the conversation's runs as the model is told of it: still going, waiting for a person, finished with its
    result, or how it ended otherwise."""
    if (going := run.not_ended or run.waits_for_person) is not None:
        waits = " It waits for a person, who answers it in Human Tasks." if run.waits_for_person else ""
        return (
            f"{run.tool}: its run has not ended ({going}).{waits} Calling {run.tool} with the same input answers "
            "with this run; call it only if the person asks."
        ) + (f" {said}" if said else "")
    result = json.dumps(run.output, ensure_ascii=False)
    if len(result) > EARLIER_RUN_CHARS:
        result = result[: EARLIER_RUN_CHARS - 1] + "…"
    how = f"its run finished and answered {result}" if run.ok else f"its run did not finish: {result}"
    return f"{run.tool}: {how}. Call it again only if the person asks." + (f" {said}" if said else "")


async def _read_earlier(state: TurnState) -> None:
    """Before the first model step: the conversation's runs as the request brings them, read again by their owner. A
    run of the running skill's present attempt at its step (`EarlierRun.step`) passes or fails that step as its call's
    result would have, when it has ended or waits for a person; the step's next attempt has another id, so a run
    counts once. One that goes on leaves the step where it is. The plan's step being worked follows the runs it names:
    any that goes on (or was not read) holds it, none left holding it ticks it, and one that did not finish blocks it
    with how the run ended. A change of the step that was not made ends it before its runs do (`_change_lost`)."""
    told: dict[str, str] = {}
    for run in state.req.earlier_runs:
        if run.not_ended is None:
            state.settled_runs[run.run_id] = run
        else:
            state.open_runs.add(run.run_id)
        told[run.run_id] = _run_line(run)
    at, attempt = state.position(), state.attempt()
    mine = [e for e in state.req.earlier_runs if attempt is not None and e.step == attempt]
    if mine and not any(e.not_ended for e in mine):
        last = mine[-1]
        said = await state.step_result(BEFORE_THE_TURN, at, last.output, last.ok)
        told[last.run_id] = _run_line(last, said)
    named = planner.step_runs(state.plan) if state.plan is not None else []
    if state.plan is not None and named and not state.waits():
        ended = [state.settled_runs[i] for i in named]
        bad = next((e for e in ended if not e.ok), None)
        why = _change_lost(state)
        if why is None and bad is not None:
            why = planner.RUN_CANCELLED if bad.cancelled else planner.RUN_FAILED
        state.plan = planner.ticked(state.plan) if why is None else planner.ended(state.plan, why)
        state.plan_settled = True
    state.earlier_runs = list(told.values())


def _load_skill(state: TurnState, grant: ToolGrant) -> contract.LoopTool:
    """The built-in load_skill tool: returns a pinned on-match skill's body, within the per-turn caps. No port behind
    it and, like present, not charged to the tool-call budget."""

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", skillset.NAME, arguments)
        if (over := state.charge_builtin(ctx.run_step)) is not None:
            rec.status, rec.output = "error", {"error": over}
            return {"error": over}
        slug = str(arguments.get("slug") or "")
        if part := str(arguments.get("part") or ""):
            slug = f"{slug.split('/', maxsplit=1)[0]}/{part}"
        if any(s.slug == slug for s in state.stepped):
            # A skill with steps is never read as text: loading it starts it at step 1, by switch_skill's rules
            # (the one running ends as switched, one already running is refused, a required input is asked for).
            asked: Json = {"slug": slug, "inputs": arguments.get("inputs")}
            moved = step_tools.handle(step_tools.SWITCH, state.run, state.stepped, asked)
            if not moved.ok:
                rec.status, rec.output = "error", {"error": moved.said}
                return {"error": moved.said}
            said = state.moved(moved.run) or moved.said
            rec.status, rec.output = "ok", {"now": said}
            return {"now": said}
        skill, why = skillset.load(state.req.settings.skills, state.loaded, slug, state.carried)
        if skill is None:
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        if skill not in state.loaded:
            state.drop_carried()
            state.loaded.append(skill)
            state.loads.append(skillset.loaded_entry(skill, str(arguments.get("matched") or skill.use_when)))
            state.hows.append("loaded")
        rec.status, rec.output = "ok", {"loaded": skill.slug, "version": skill.version}
        return {"skill": skill.name, "version": skill.version, "instructions": skill.instructions}

    return _builtin(state, grant, call, state.free)


def _step_tool(state: TurnState, grant: ToolGrant) -> contract.LoopTool:
    """One of the step tools (step_tools.py): it moves the running-skill record and tells the model where it now is.
    switch_skill is offered whenever the agent holds a skill with steps; step_done and exit while one runs."""
    cap = step_tools.limit(state.stepped)

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", grant.name, arguments)
        state.step_calls += 1
        if state.step_calls > cap:
            rec.status, rec.output = "error", {"error": f"Stopped: the skill tools were called more than {cap} times."}
            raise BuiltinLimitReached(f"The skill tools were called more than {cap} times in one reply.")
        moved = step_tools.handle(grant.name, state.run, state.stepped, arguments)
        if not moved.ok:
            rec.status, rec.output = "error", {"error": moved.said}
            return {"error": moved.said}
        said = state.moved(moved.run) or moved.said
        # A claim on a step with no tool, or a sub-skill's ending on a step with a sentence check: the judge decides.
        said = await state.judge() or said
        rec.status, rec.output = "ok", {"now": said}
        return {"now": said}

    return _builtin(state, grant, call, lambda: grant.name == step_tools.SWITCH or state.run.running is not None)


def _search(state: TurnState) -> contract.LoopTool:
    """The built-in search_tools tool over this turn's own offered tools (search.py); no port behind it, and like
    present it is not charged to the tool-call budget."""

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", search.NAME, arguments)
        if (over := state.charge_builtin(ctx.run_step)) is not None:
            rec.status, rec.output = "error", {"error": over}
            return {"error": over}
        # A tool that may not be called now is not named either: its schema would be all the model needs to ask
        # for it.
        offered = [t for t in state.req.tools if state.barred(t.name) is None]
        found = search.search(offered, str(arguments.get("query") or ""))
        rec.status, rec.output = "ok", {"tools": found}
        return {"tools": found}

    return _builtin(state, search.SEARCH, call, state.free)


def _found(state: TurnState, searching: bool) -> contract.LoopTool:
    """The kernel's `search_tools`: over the deferred tools while the agent searches for its tools, else over the
    tools this turn offers."""
    return _deferred_search(state) if searching else _search(state)


def _deferred_search(state: TurnState) -> contract.LoopTool:
    """`search_tools` while the agent's tools are deferred. The matches among the tools that may be called now are
    offered from the next step on."""

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        rec = state.record(ctx.tool_call_id or f"call_{len(state.order)}", search.NAME, arguments)
        if (over := state.charge_builtin(ctx.run_step)) is not None:
            rec.status, rec.output = "error", {"error": over}
            return {"error": over}
        queries = [str(q) for q in cast(list[Any], arguments.get("queries") or [])]
        callable_now = [(t.name, t.description) for t in state.req.tools if state.barred(t.name) is None]
        names = search.ranked(callable_now, " ".join(queries))
        state.revealed.update(names)
        told: Json = {"discovered_tools": [{"name": n} for n in names]}
        if not names:
            told["message"] = search.NO_MATCHES
        rec.status, rec.output = "ok", told
        return told

    deferred = ToolGrant(search.NAME, search.SERVER, search.DEFERRED, "read", search.QUERIES_SCHEMA)
    return _builtin(state, deferred, call, state.free)


def _revealed(history: bytes) -> set[str]:
    """The tools the searches of a paused Strands run found: every `discovered_tools` its messages carry."""
    names: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in cast(Json, node).values():
                walk(value)
        elif isinstance(node, list):
            for value in cast(list[Any], node):
                walk(value)
        elif isinstance(node, str) and "discovered_tools" in node:
            try:
                told: Any = json.loads(node)
            except ValueError:
                return
            if isinstance(told, dict):
                found = cast(list[Any], cast(Json, told).get("discovered_tools") or [])
                names.update(str(cast(Json, m).get("name")) for m in found if isinstance(m, dict))

    walk(json.loads(history))
    return names


# Passages of earlier searches are numbered up to here: a marker has two digits, and this turn's searches need theirs.
EARLIER_NUMBERED = 60
# What the instructions say of passages sent again beside an earlier question: without it a model tells the person that
# it looked nothing up, or that they sent the passage.
LOOKED_UP_HOW = (
    "A <knowledge> block beside an earlier question holds what was looked up for you in the knowledge bases to answer "
    "it; the person did not send it. Asked what you looked up, name the document and what you found there, and cite "
    "it by its number."
)
# How an earlier passage ends when only its start is kept, and what the instructions then say of it: without them a
# model takes the start for all it had, and takes back what it read in the rest.
SHORTENED = "… (shortened here; the earlier answer was written from the whole passage)"
SHORTENED_HOW = (
    'A passage of an earlier question that ends with "(shortened here" shows only its start. You had the whole passage '
    "when you wrote the answer that follows it, so what that answer says beyond the start was read there. Do not "
    "correct, doubt or take back an earlier answer because the rest is not shown. When a new question needs the "
    "rest, search again if you can, or say that you now have only the start."
)


def _said_before(transcript: list[TranscriptMessage], passages: list[Passage]) -> list[TranscriptMessage]:
    """The earlier messages as this turn may cite them. The passages their calls found are numbered on from the turn's
    own, and each [n] of an earlier reply gets the number its source has now, or is taken out when the source is not
    in this request: the same number names another passage here. A cited passage that was found beside the question
    stands beside it again, where that reply's model read it, also when this turn found it too: without it there the
    model reads its earlier answer as one with no source."""
    said: list[TranscriptMessage] = []
    asked: int | None = None
    for m in transcript:
        calls = tuple(
            replace(c, output=with_numbers(passages, cast(Json, c.output), EARLIER_NUMBERED))
            if isinstance(cast(object, c.output), dict)
            else c
            for c in m.calls
        )
        now: dict[int, int | None] = {}
        found: list[tuple[int, Passage]] = []
        for s in m.sources:
            n = _number_of(passages, s)
            if s.found is not None:
                if n is None and len(passages) < EARLIER_NUMBERED:
                    passages.append(s.found)
                    n = len(passages)
                if n is not None:
                    cut = SHORTENED if len(s.snippet) >= CITED_CHARS else ""
                    found.append((n, replace(s.found, text=s.found.text + cut)))
            now[s.n] = n
        if found and asked is not None:
            question = said[asked]
            said[asked] = replace(question, content=f"{numbered_block(found)}\n\n{question.content}")
        if m.role == "user":
            asked = len(said)
        said.append(replace(m, calls=calls, content=renumbered(m.content, now)))
    return said


def _number_of(passages: list[Passage], s: PastSource) -> int | None:
    return next(
        (
            n
            for n, p in enumerate(passages, 1)
            if s.snippet and p.document_id == s.document_id and p.text.startswith(s.snippet)
        ),
        None,
    )


async def _retrieve(req: TurnRequest, ports: KernelPorts, state: TurnState) -> list[Passage]:
    """The knowledge block: the bases' own retrieval settings decide how many passages return (kb-service), and
    their answer settings are kept for the end of the turn."""
    query = (_with_previous_ask(req) if req.search_text is None else req.search_text).strip()
    if not req.kb_ids or not query:
        return []
    found = await ports.knowledge.search(query, req.kb_ids)
    if isinstance(found, KnowledgeFound):
        state.kb_answers.update(found.answers)
        state.searched(req.kb_ids, whole=not found.cut_short)
    return list(found)


# The kb search takes a question of at most 500 characters; a long paste earlier keeps only its end, nearest the ask.
_EARLIER_ASK_MAX = 500


def _with_previous_ask(req: TurnRequest) -> str:
    """The person's message, and their previous one when the agent's last reply only asked them a question: the
    answer to it ("Okafor, their annual review") rarely names what the bases cover. Any other turn searches alone, so
    a new topic does not bring back passages of the old one."""
    now = req.user_turn or ""
    last = req.transcript[-1] if req.transcript else None
    if not now or last is None or last.role != "assistant" or not only_asks(last.content):
        return now
    before = next((m.content for m in reversed(req.transcript) if m.role == "user"), "")[-_EARLIER_ASK_MAX:]
    return f"{before}\n{now}" if before else now


def _kept_run(kept: SkillRunState, stepped: list[Skill], has: list[Skill], *, new_reply: bool) -> SkillRunState:
    """The record a turn goes on with. A running skill finishes on the steps of the version it started, which the
    record holds; while the agent still pins that version, its own steps and notes are used, because the record a
    reply returned may hold them masked. A new reply (not one going on after a pause) starts with no ending marked
    as its own."""
    run = kept.model_copy(deep=True)
    if new_reply:
        for ended in run.history:
            ended.in_reply = False
        steps.trim(run)
    running = run.running
    for frame in (running, running.sub if running is not None else None):
        if frame is None:
            continue
        at = (frame.skill_id, frame.version)
        pinned = next((s for s in stepped if (s.skill_id, s.version) == at and s.program is not None), None)
        if pinned is not None and pinned.program is not None:
            frame.program, frame.rules = pinned.program, pinned.instructions
    # Only the holder ends a hold, by passing the step it was taken on. A skill the agent no longer has, or has in
    # another version, cannot do that, so what it held is free: the model is never pointed at a skill it cannot
    # start, or at a step that may no longer exist.
    # `has` is every skill with steps the agent has, whether or not this turn can run them.
    pins = {(s.skill_id, s.version) for s in has}
    run.holds = [h for h in run.holds if (h.skill_id, h.version) in pins]
    return run


def _names(req: TurnRequest) -> dict[str, str]:
    """What the model knows each reference in a step's text as: a skill by its slug, an agent or a workflow by the
    name of the tool that calls it. A tool is known by its id, as written."""
    names = {f"@skill:{s.skill_id}": s.slug for s in req.settings.skills}
    names.update({token: t.name for t in req.tools if (token := grant_token(t.name)) is not None})
    return names


def _loop_params(req: TurnRequest) -> Json:
    """The request body fields sent with each model request; empty when the agent sets none, so the model's defaults
    hold.

    The agent version's saved knobs go in the request body under their knob names; models-service turns each into
    the field its provider reads and fits it to the alias's model (`ops_models.catalog`), so no knob is named here.
    A caller's temperature within the agent's limits wins over the saved one. The older `thinking` pattern applies
    only when the version saved neither a thinking budget nor an effort; it is sent as the gateway's
    `reasoning_effort`."""
    sent: Json = {}
    knobs: dict[str, float | int | str] = dict(req.settings.model_settings)
    if req.settings.temperature is not None:
        sent["temperature"] = req.settings.temperature
        if knobs:
            knobs["temperature"] = req.settings.temperature
    if req.settings.thinking in ("low", "medium", "high") and not {"thinking_budget", "reasoning_effort"} & set(knobs):
        knobs["reasoning_effort"] = req.settings.thinking
    if not req.settings.parallel_reads:
        sent["parallel_tool_calls"] = False
    if knobs:
        sent["extra_body"] = cast(Json, knobs)
    return sent


def _close_open(state: TurnState, why: str) -> list[ToolOutput]:
    """Every call the turn left running, closed as not run: a card shows each call's end, never "Running" after the
    reply is over."""
    closed: list[ToolOutput] = []
    for rec in state.records.values():
        if rec.status == "running":
            so_far = state.calling[rec.tool_call_id].so_far if rec.tool_call_id in state.calling else None
            if so_far is not None and so_far.ok:
                # The reply stopped while the call waited on what it had started: that exists, so the call is
                # stored as it stood, never as not run.
                rec.status, rec.output, rec.not_ended = "ok", so_far.output, so_far.not_ended
                state.ran(so_far)
            else:
                rec.status, rec.output = "error", {"error": why}
            closed.append(ToolOutput(rec))
    return closed


def _paused(
    state: TurnState,
    *,
    tool_call_id: str,
    tool: str,
    arguments: Json,
    why: str | None,
    history: bytes,
    nested: Json | None = None,
) -> Interrupt:
    """The turn's pause at one call, with the loop's own record of the run (`history`) to resume it from."""
    rec = state.record(tool_call_id, tool, arguments)
    rec.status = "gated"
    pending = PendingCall(
        tool_call_id=tool_call_id,
        key=rec.key,
        action_id=action_id(rec.key),
        tool=rec.tool,
        server=rec.server,
        access=rec.access,
        input=arguments,
        input_hash=rec.input_hash,
    )
    return Interrupt(
        interrupt_id=rec.key,
        kind="approval",
        needed="Approval of this plan before any step runs"
        if rec.tool == planner.NAME
        else f"Approval to run {rec.tool}" + (f": {why}" if why else ""),
        pending_call=pending,
        history=history,
        loaded_skills=[
            {**e, "how": how}
            for s, e, how in zip(state.loaded, state.loads, state.hows, strict=True)
            if s.loading == "on_match"
        ],
        plan=state.plan,
        run=state.run.model_copy(deep=True) if state.tracks else None,
        held={k: list(v) for k, v in state.held.items()},
        nested=nested,
        withheld=[*state.req.withheld],
    )


# A turn with nobody in the conversation (a schedule, a workflow step, a helper asked by another agent) is offered no
# question tool; one that asks anyway ends with this.
ASK_NO_PERSON = "This agent asked a question, but nobody is in this conversation to answer it."

# Why a plan waits, as its approval card says it.
PLAN_REVIEW = "this agent's plans are reviewed before it carries them out"


GUARDRAIL_UNAVAILABLE = (
    "I could not check this question against this agent's guardrails just now, so I have not answered it. Try again "
    "shortly."
)
TOOL_LIMIT_REACHED = (
    "I reached the most tool calls this agent may make in one reply before I could answer. Ask again, or narrow the "
    "question."
)
# What a skill carried from an earlier turn was loaded for.
EARLIER = "earlier in this conversation"
STEP_LIMIT_REACHED = "I reached the step limit for one reply before I could answer. Ask again, or narrow the question."
# Appended when a limit stops a turn that had already written part of its answer, so a partial reply never reads as
# a complete one.
CUT_SHORT_TOOLS = "\n\n(Reply cut short: the agent reached the most tool calls it may make in one reply.)"
CUT_SHORT_STEPS = "\n\n(Reply cut short: the agent reached its step limit for one reply.)"
# A reply that ends without a whole answer (contract.ReplyEnded) fails with the kit's code, what happened and what to
# do next, never as a complete answer and never with the model library's own wording.
ENDED = {
    "length": (CUT_OFF, "The reply was cut off at the model's length limit.", "Ask again for a shorter answer."),
    "content_filter": (
        FILTERED,
        "The model provider's content filter stopped this reply.",
        "Rephrase the question and ask again.",
    ),
    "declined": (DECLINED, "The assistant declined to answer.", "Please rephrase the question."),
    "empty": (EMPTY, "The assistant sent no answer.", "Please ask again."),
}
# What to do next instead when the reply may have made a change: asking again could make it twice.
CHECK_FIRST = "A change may have been made. Please check before trying again."
BUDGET_REACHED = "This conversation reached its budget before I could answer."
BAR_RETRY = "Your answer does not meet the bar it is checked against: {reason} Answer again, using only what you found."


def _with_cut_call(spent: TokenUsage, started: int) -> TokenUsage:
    """`spent` with the call that was cut off while it was answered counted as a call: `started` calls were begun. What
    it cost is unknown here, as the provider reports that at a call's end."""
    return replace(spent, requests=max(spent.requests, started))


CUT_SHORT_BUDGET = "\n\n(Reply cut short: the conversation reached its budget.)"
# The one request a reply may still make at its budget, with no tool offered (ports.BudgetReachedError).
CLOSING_PROMPT = (
    "The budget for this conversation is spent, so you can make no more tool calls. Answer now, in text, from what "
    "you already have, and say plainly what you could not finish."
)
KNOWLEDGE_UNAVAILABLE = (
    "The knowledge service is not available right now, so I cannot answer from the knowledge bases. Try again shortly."
)
KNOWLEDGE_REFUSED = (
    "I could not search the knowledge bases for this the way it was asked, so I cannot answer from them. Try asking it "
    "another way."
)
# Both lines are said by a base's no-answer rule, so a question back to the person or a cited answer is kept.
_UNAVAILABLE = BaseAnswer(shape="answer_with_citations", withhold_uncited=True, no_answer_message=KNOWLEDGE_UNAVAILABLE)
_REFUSED = BaseAnswer(shape="answer_with_citations", withhold_uncited=True, no_answer_message=KNOWLEDGE_REFUSED)
KNOWLEDGE_WITHDRAWN = (
    "The knowledge this conversation searches is no longer available to this agent, so I cannot answer from it. "
    "Start a new conversation, or ask the agent's owner to grant the knowledge base again."
)


def _system_calls(state: TurnState) -> list[ToolCallRecord]:
    """Calls that reached a system; the kernel's own tools say nothing about whether the person's ask was answerable."""
    return [r for i in state.order if (r := state.records[i]).server != UNGRANTED and r.tool not in _own(state.req)]


def _has_passages(c: PastCall) -> bool:
    return isinstance(out := cast(object, c.output), dict) and bool(cast(Json, out).get("passages"))


def _cited(state: TurnState) -> list[CitationRef]:
    """The passages the reply names as its sources. One that says it cannot answer cites nothing, whatever markers it
    ends in."""
    if states_no_answer(state.text):
        return []
    every = state.passages
    return [CitationRef(n, every[n - 1]) for n in cited_numbers(state.text) if 0 < n <= len(every)]


def _sent_with_result(m: TranscriptMessage) -> list[PastCall]:
    """The calls to a system that `m` made and this request sends again with their results. A call that returned
    passages is cited by their numbers, so it is not among them, nor is one that brought no result."""
    return [
        c
        for c in m.calls
        if c.name != SEARCH_KNOWLEDGE
        and c.output != contract.RESULT_LEFT_OUT
        and not _has_passages(c)
        and not str(c.output).startswith((contract.NOT_MADE, contract.NOT_SENT, contract.MAY_BE_MADE))
    ]


def _last_read_a_system(said: list[TranscriptMessage]) -> bool:
    """Whether what the earlier replies read last is a call to a system that this request sends again with its result:
    no reply since used a passage of a knowledge base, or made a call whose result is not sent. A search that found
    nothing gave them nothing to use; one whose result is left out for its size counts as knowledge its reply used,
    as it does when its passages are sent."""
    held = False
    for m in said:
        sent = _sent_with_result(m)
        for c in m.calls:
            if c in sent:
                held = True
            elif _has_passages(c) or c.output == contract.RESULT_LEFT_OUT:
                held = False
        searched = any(c.name == SEARCH_KNOWLEDGE and c.output == contract.RESULT_LEFT_OUT for c in m.calls)
        if m.sources or m.calls_withheld or searched:
            held = False
    return held


def _from_earlier_call(state: TurnState) -> bool:
    """Whether the answer is told from an earlier call to a system that this request sends again with its result
    (answer_check.from_records). Such an answer has its source in the conversation: no base withholds it, it is not
    asked to cite a passage, and it is not a missed answer. It may do without a value from the call only when nothing
    else can be its source: no knowledge was used since the call (`_last_read_a_system`), this turn made no call and
    the request holds no passage.
    An error here counts as no earlier source, so the base decides as it does with none."""
    if state.earlier_call_unread:
        return False
    try:
        said = state.req.transcript

        def text(value: object) -> str:
            return json.dumps(value, ensure_ascii=False, default=str)

        return answer_check.from_records(
            state.text,
            calls=[(text(c.input), text(c.output)) for m in said for c in _sent_with_result(m)],
            given=[text(c.input) for m in said for c in m.calls],
            passages=[f"{p.title} {p.section} {p.text}" for p in state.passages],
            no_other_source=_last_read_a_system(said) and not _system_calls(state) and not state.passages,
        )
    except Exception as e:
        # The error's own words may hold text from the chat, so only its kind is logged.
        state.earlier_call_unread = True
        log.warning("earlier_call_unread", error=type(e).__name__)
        return False


def _tells_from_passage(state: TurnState) -> bool:
    """Whether the reply says something of a passage that nothing else in this request holds: not the person's messages,
    a result an earlier reply read, or a document that is open. An error here counts as no, so the reply stays as
    written."""
    try:
        said = state.req.transcript
        data = state.req.data
        return answer_check.tells_from(
            state.text,
            passages=[p.text for p in state.passages],
            elsewhere=[
                state.req.user_turn or "",
                *(m.content for m in said if m.role == "user"),
                *(json.dumps(c.output, ensure_ascii=False, default=str) for m in said for c in _sent_with_result(m)),
                *(data.lines if data is not None else ()),
            ],
        )
    except Exception as e:
        # The error's own words may hold text from the chat, so only its kind is logged.
        log.warning("passage_match_failed", error=type(e).__name__)
        return False


def _base_withholds(state: TurnState, block: int, asked: bool) -> str | None:
    """The no-answer message that replaces the answer, or None. An answer has a source when it cites a passage, when
    a call to a system brought a result this turn, when it is told from an earlier call sent again
    (`_from_earlier_call`), or when the person attached a file whose text the turn holds; only an answer with none
    of these is withheld. Then, when it comes from knowledge (the block, calls that each
    brought passages, or knowledge asked for and nothing found), the first searched base (kb_ids order) whose answer
    settings withhold an uncited answer has its message said instead. Runs after the end check, so a correction that
    adds citations keeps the answer, and whether or not the agent turns the end check on.
    Every knowledge search is knowledge asked for, whatever it returned. A turn whose only system calls were searches,
    none bringing a passage and one sent to the gateway failing, and whose knowledge block brought none either, says
    the unavailable line when no base withholds, by the same rule as a base's message, since an uncited answer there
    could pass as coming from the base; when every search that failed was refused as asked, it says that line.
    A block that brought passages grounds the turn, so a failed search after it leaves the answer to the bases' own
    rule."""
    if state.req.attached or _from_earlier_call(state):
        return None
    systems = _system_calls(state)
    if systems:
        from_knowledge = all(r.tool == SEARCH_KNOWLEDGE or r.tool_call_id in state.passage_calls for r in systems)
    else:
        from_knowledge = block > 0 or asked
    if not from_knowledge:
        return None
    rule = next((a for a in state.kb_answers.values() if a.withholds and a.no_answer_message), None)
    if rule is not None:
        return rule.withheld(state.text)
    failed = {r.tool_call_id for r in systems if r.tool_call_id in state.sent_searches and r.status == "error"}
    if not failed or block > 0 or any(r.tool_call_id in state.passage_calls for r in systems):
        return None
    return (_REFUSED if failed <= state.refused_searches else _UNAVAILABLE).withheld(state.text)


async def _end_check(
    state: TurnState,
    model: contract.ModelEndpoint,
    start: Start,
    tail: Tail,
    history: list[Json],
    *,
    block: int,
    earlier: bool,
    withheld: bool,
) -> tuple[str | None, TokenUsage]:
    """The end-clean check (answer_check.py) on the finished answer: None when it is clean, else the one correction,
    made by a tool-less agent told each defect. A correction that fails, comes back empty or has more defects than the
    answer leaves the answer as it was; there is never a second one. `earlier`: the turn holds passages of earlier
    searches. When a base would withhold the answer (`withheld`), the correction may cite one of those, so "I searched
    for ..." is said with its source instead of being replaced by "I could not find that"."""
    systems = _system_calls(state)
    # A question the model gave its likely answers for (present followUps) is the interview's own, not an offer.
    interviewed = any(
        r.tool == present.NAME and r.status == "ok" and (r.view or {}).get("followUps") for r in state.records.values()
    )
    offered = frozenset(state.grants)
    lookups_failed = (
        not interviewed and bool(systems) and all(r.access == "read" and r.status == "error" for r in systems)
    )
    # A call of any access but `write` may have read what the reply says.
    others = [r for r in systems if r.access != "write"]
    only_wrote = len(others) < len(systems) and all(r.tool_call_id in state.passage_calls for r in others)
    # From knowledge only: the block with no call, calls that each brought passages (search_knowledge), or either of
    # them beside writes, when the reply tells something from a passage: a bare confirmation has no source to name.
    from_knowledge = not _from_earlier_call(state) and (
        (block > 0 and not systems)
        or (bool(systems) and all(r.tool_call_id in state.passage_calls for r in systems))
        or (earlier and withheld)
        or (only_wrote and (block > 0 or bool(others)) and _tells_from_passage(state))
    )
    found = answer_check.defects(
        state.text,
        needs_citation=from_knowledge,
        tools=offered,
        lookups_failed=lookups_failed,
        looked_before=earlier,
    )
    if not found:
        return None, TokenUsage()
    try:
        ask = answer_check.correction_prompt(found)
        built = build("correction", start, [*_chat(history), {"role": "user", "content": ask}], tail)
        again = await structured.ask(model, system=built.system, messages=built.messages, purpose="check")
    except Exception:  # a correction that fails leaves the answer as written
        return None, TokenUsage()
    spent = again.usage
    corrected = again.text
    if not corrected:
        return None, spent
    still = answer_check.defects(
        corrected,
        needs_citation=from_knowledge,
        tools=offered,
        lookups_failed=lookups_failed,
        looked_before=earlier,
    )
    # Citing adds numbers to what was said; a citation fix that drops most of the answer (a full reply rewritten as
    # "I could not find it") is worse than the missing number, so the answer stays as written.
    kept = not from_knowledge or len(corrected) >= len(state.text.strip()) // 2
    return (corrected if kept and len(still) < len(found) else None), spent


def _masked_event(event: ToolInputAvailable | ToolOutput) -> ToolInputAvailable | ToolOutput:
    """A call's event as the person sees it with redactPii on, whether the turn yields it or tells it during a wait."""
    return replace(event, call=pii.masked_call(event.call))


def run_turn(req: TurnRequest, ports: KernelPorts) -> AsyncGenerator[KernelEvent]:
    """Streams one turn's events, ending with exactly one `TurnFinished`. With the agent's redactPii on, what
    the turn shows and returns has personal data masked (pii.py); what the model reads, and the history a pause keeps,
    are not."""
    # The loop kind decides which of the spec's tools the turn holds (loop_kinds.py), once, before anything reads them.
    req = replace(
        req, tools=loop_kinds.offered(req.loop, req.tools), settings=loop_kinds.limits(req.loop, req.settings)
    )
    if not req.settings.redact_pii:
        return _turn(req, ports)
    if (told := ports.told) is not None:

        def tell_masked(event: ToolInputAvailable | ToolOutput) -> None:
            told(_masked_event(event))

        ports = replace(ports, told=tell_masked)
    return _masked(_turn(req, ports))


async def _masked(turn: AsyncGenerator[KernelEvent]) -> AsyncGenerator[KernelEvent]:
    """`turn`'s events with personal data masked. A reader that leaves early ends the turn with it."""
    stream = pii.StreamMasker()
    async with aclosing(turn):
        async for event in turn:
            if isinstance(event, TextDelta):
                if shown := stream.push(event.delta):
                    yield TextDelta(shown)
                continue
            if isinstance(event, TextReplaced):
                stream.reset()
                yield TextReplaced(pii.mask(event.text))
                continue
            # Text held back is released before anything that follows it in the stream.
            if rest := stream.flush():
                yield TextDelta(rest)
            if isinstance(event, ToolInputAvailable | ToolOutput):
                yield _masked_event(event)
            elif isinstance(event, CitationsReady):
                yield CitationsReady(pii.masked_citations(event.citations))
            elif isinstance(event, SkillRunChanged):
                yield SkillRunChanged(pii.masked_run(event.run))
            elif isinstance(event, TurnFinished):
                yield TurnFinished(pii.masked_result(event.result))
            else:
                yield event


def _schemas(grants: list[ToolGrant]) -> str:
    """The granted tools' schemas as the model would be sent them, in JSON."""
    return json.dumps([{"name": g.name, "description": g.description, "parameters": g.input_schema} for g in grants])


def _pins_offered(grants: list[ToolGrant], pinned: frozenset[str], budget: int | None, limit: int) -> set[str]:
    """The pinned tools sent on every step while tools are searched: in name order, each one that still fits the token
    budget and keeps the offered tools (search_knowledge included) at or under `limit`. A pin past either is found by
    search_tools like any other tool, so a long pin list cannot fill the prompt or pass the provider's cap on tools
    in one request. No budget leaves the tokens unbounded."""
    by_name = {g.name: g for g in grants}
    taken = [by_name[SEARCH_KNOWLEDGE]] if SEARCH_KNOWLEDGE in by_name else []
    for name in sorted(pinned & (by_name.keys() - {SEARCH_KNOWLEDGE})):
        if len(taken) < limit and (budget is None or tokens_of(_schemas([*taken, by_name[name]])) <= budget):
            taken.append(by_name[name])
    return {g.name for g in taken}


async def _turn(req: TurnRequest, ports: KernelPorts) -> AsyncGenerator[KernelEvent]:
    """One turn's events. A person's stop ends the turn here, whichever of its calls it was seen in."""
    endings: list[Callable[[], list[KernelEvent]]] = []
    try:
        async with aclosing(_answered(req, ports, endings.append)) as events:
            async for event in events:
                yield event
    except contract.TurnStopped:
        for left in endings[0]():
            yield left


async def _answered(
    req: TurnRequest, ports: KernelPorts, when_stopped: Callable[[Callable[[], list[KernelEvent]]], None]
) -> AsyncGenerator[KernelEvent]:
    """One turn's events as the model's loop produces them. Raises TurnStopped when a person stopped the turn;
    `when_stopped` is given what then ends it."""
    # Every turn may present a shaped answer (a comparison table) without a tool behind it. A structured
    # call with no tools (memory extraction, a workflow's AI step) answers with its schema's JSON only, so it is offered
    # nothing to call.
    builtins = bool(req.tools) or req.output_schema is None
    # Many tools, or schemas long enough to fill the prompt: each is deferred and the kernel's deferred `search_tools`
    # reveals the ones the model finds.
    above, budget = req.settings.tool_search_above, req.settings.tool_search_tokens
    searching = (
        builtins
        and above is not None
        and (len(req.tools) > above or (budget is not None and tokens_of(_schemas(req.tools)) > budget))
    )
    plans = builtins and loop_kinds.has_plan(req.loop)
    state = TurnState(
        req=req,
        grants={
            **{t.name: t for t in req.tools},
            **({present.NAME: present.grant(req.settings), search.NAME: search.SEARCH} if builtins else {}),
            **({planner.NAME: planner.GRANT} if plans else {}),
            **({asking.NAME: asking.GRANT} if builtins and req.asker else {}),
            **({q.grant.name: q.grant} if builtins and req.asker and (q := req.question) else {}),
        },
        modes=modes.Modes(fixed=req.loop.kind != "auto"),
    )
    # search_knowledge is never deferred: search_tools does not return it, so a hidden one would leave the agent's
    # bases unreachable and its answer uncited once it has more tools than the threshold. A pinned tool is the
    # builder's choice to offer on every step, so it is not deferred either, while the pins fit the token budget and the
    # hide point's count. A hide point of 0 (always search) still lets the default count of pins through.
    kept = {
        SEARCH_KNOWLEDGE,
        *_pins_offered(req.tools, req.settings.pinned_tools, budget, above or TOOL_SEARCH_ABOVE),
    }
    tools = [
        tool_runner.tool(state, ports, g, deferred=searching and g.name not in kept)
        for g in sorted(req.tools, key=lambda t: t.name)
    ] + (
        [
            _present(state),
            *([_plan(state)] if plans else []),
            *([_ask(state)] if asking.NAME in state.grants else []),
            *([_question(state, q)] if (q := req.question) and req.asker else []),
            _found(state, searching),
        ]
        if builtins
        else []
    )
    if searching and req.resume:
        state.revealed = _revealed(req.resume.interrupt.history)
    # Skills that run step by step are driven by their own tools, and the record of the one running is read before
    # anything can end the turn, so every way out returns it.
    state.stepped = step_tools.stepped(req.settings.skills) if builtins else []
    state.owned = steps.owned(state.stepped, {t.name: t.access for t in req.tools})
    for step_grant in step_tools.grants(state.stepped):
        state.grants[step_grant.name] = step_grant
        tools.append(_step_tool(state, step_grant))
    kept_run = req.resume.interrupt.run if req.resume else req.carried_run
    state.tracks = bool(state.stepped) or kept_run is not None
    if kept_run is not None:
        state.run = _kept_run(
            kept_run, state.stepped, step_tools.stepped(req.settings.skills), new_reply=req.resume is None
        )
        if req.settings.redact_pii and not req.resume:
            state.run = pii.remarked(state.run)
        if state.attempt() is None:
            state.name_attempt()
    if req.resume:
        state.held = {k: list(v) for k, v in req.resume.interrupt.held.items()}
    # A plan the turn goes on with: kept at its pause (an approval), or left open by an earlier turn (a Connect card).
    carried_plan = req.carried_plan if planner.stored(req.carried_plan) else None
    state.plan = (req.resume.interrupt.plan if req.resume else None) or carried_plan
    # A skill an earlier turn loaded is carried in whole (below): it is neither listed to load nor loadable again, also
    # once a turn that had it goes on after a review.
    kept = [e for e in req.resume.interrupt.loaded_skills if e.get("how") in CARRIED_AS] if req.resume else []
    loadable = [s for s in req.settings.skills if not any(skillset.same(s, e) for e in [*req.carried_skills, *kept])]
    if (load_grant := skillset.grant(loadable, state.stepped)) is not None:
        state.grants[skillset.NAME] = load_grant
        tools.append(_load_skill(state, load_grant))
    for s in req.settings.skills:
        if s.loading == "always" and s.program is None:
            state.loaded.append(s)
            state.loads.append(skillset.loaded_entry(s, skillset.ALWAYS))
            state.hows.append("always")
    carried: list[Skill] = []
    picked: list[Skill] = []
    # A resumed turn keeps the on-match skills it loaded before the pause (already journalled, so not loaded again).
    for entry in req.resume.interrupt.loaded_skills if req.resume else []:
        skill = next(
            (s for s in req.settings.skills if skillset.same(s, entry) and s.version == entry["version"]), None
        )
        if skill is not None and skill.program is None and skill not in state.loaded:
            how = str(entry.get("how") or "loaded")
            restored = entry.copy()
            restored.pop("how", None)
            state.loaded.append(skill)
            state.loads.append(restored)
            state.hows.append(how)
            state.restored += 1
            # The text of one loaded in this turn is in the messages the pause kept; the text of these is not.
            if how in CARRIED_AS:
                (picked if how == "picked" else carried).append(skill)
    # Skills an earlier turn loaded stay loaded (pinned at their current version), outside this turn's load caps. A
    # part the person picked for this reply arrives the same way but counts against the caps (it is not carried).
    for entry in req.carried_skills:
        skill = next((s for s in req.settings.skills if skillset.same(s, entry)), None)
        if skill is not None and skill.program is not None:
            # A skill with steps is never carried as text. Picked from the menu for this reply, it starts (and the
            # one running ends as switched), unless it is the one already running.
            running = state.run.running
            menu = entry.get("how") == "picked" and skill in state.stepped and not req.resume
            if menu and (running is None or running.skill_id != skill.skill_id):
                inputs = {k: str(v) for k, v in json_object(entry.get("inputs")).items()}
                if missing := steps.missing_inputs(skill, inputs):
                    state.unstarted = step_tools.needs(skill, missing)
                else:
                    told: list[str] = []
                    halted = state.moved(
                        steps.start(state.run, skill, state.stepped, by="menu", inputs=inputs, told=told)
                    )
                    state.unstarted = halted or " ".join(told)
            continue
        if skill is not None and skill.loading == "on_match" and skill not in state.loaded:
            how = "picked" if entry.get("how") == "picked" else "carried"
            state.loaded.append(skill)
            inputs = {k: str(v) for k, v in json_object(entry.get("inputs")).items()}
            state.loads.append(skillset.loaded_entry(skill, str(entry.get("matched") or EARLIER), inputs))
            state.hows.append(how)
            (picked if how == "picked" else carried).append(skill)
            state.restored += 1
    state.carried = carried
    # A person rejected the call the turn paused on. The loop answers the model for it and the tool never runs,
    # so the skill whose step called it ends here, as failed.
    rejected = req.resume.interrupt.pending_call.tool if req.resume and req.resume.decision == "rejected" else None
    if rejected is not None and steps.target(state.run) == rejected:
        state.moved(steps.denied(state.run, state.stepped))
    passages: list[Passage] = []
    digest: dict[str, str] = {}
    # The run's messages once it ended (done or paused), for the end check and the guardrail's correction.
    all_messages: list[Json] = []
    # What the turn's finished calls spent, added up as each ends: a turn cut off before its answer reports it too.
    usage = TokenUsage()

    def count(spent: TokenUsage) -> None:
        nonlocal usage
        usage = added(usage, spent)

    # Where the loop's calls go, and the messages it exchanged so far, for the closing answer at the budget.
    endpoint: contract.ModelEndpoint | None = None
    loop_messages: list[Json] = []

    # Filled once the turn's rules are known; a turn that ends before then checked none.
    checked: list[Guardrail] = []

    def ref(g: Guardrail) -> GuardrailRef:
        return {"guardrailId": g.guardrail_id, "version": g.version, "name": g.name}

    def finish(status: Literal["completed", "interrupted", "failed"], stop: str, **extra: Any) -> TurnFinished:
        if status == "completed" and req.output_schema is not None and extra.get("output") is None:
            # A step asked for structured output and the turn ended without it: a refusal, knowledge withdrawn or out
            # of reach, a step limit. The caller needs a failure with the reason the turn gave, never a completed turn
            # whose output is nothing (a workflow step would take its ok port with null).
            reason = extra.get("error") or state.text or f"The turn ended ({stop}) without an answer."
            status, stop, extra = "failed", "no_output", {**extra, "error": reason, "error_code": "no_output"}
        records = [state.records[i] for i in state.order]
        answered = endpoint.model_id if endpoint is not None and all_messages else None
        every = state.passages
        # A reply that says it cannot answer says only what is missing when passages are all it was given; what a system
        # returned is told whole. So is a base's own no-answer message: its owner wrote the follow-up sentence on
        # purpose.
        refused = states_no_answer(state.text)
        configured = state.text in {a.no_answer_message for a in state.kb_answers.values() if a.no_answer_message}
        only_passages = bool(every) and all(
            r.tool == SEARCH_KNOWLEDGE or r.tool_call_id in state.passage_calls for r in _system_calls(state)
        )
        cut = refused and only_passages and not configured and NOT_SENT not in state.text
        return TurnFinished(
            TurnResult(
                turn_id=req.turn_id,
                status=status,
                stop_reason=cast(Any, stop),
                text=(refusal_only(state.text) if cut else state.text) + state.last_line,
                tool_calls=records,
                citations=_cited(state),
                context_digest=digest,
                model_name=answered,
                usage=added(usage, state.judge_spent),
                skills=list(state.loads),
                withheld=state.withheld or None,
                retracted=state.retracted or None,
                guardrails_checked=[ref(g) for g in dict.fromkeys(checked)],
                guardrails_off=[ref(g) for g in req.settings.guardrails_off],
                run=state.run.model_copy(deep=True) if state.tracks else None,
                modes=list(state.modes.steps),
                plan_required=state.plan_required,
                search_unfinished=bool(state.unfinished),
                discovery_cap_reached=req.settings.max_builtin_calls if state.builtins_refused is not None else None,
                **extra,
            )
        )

    def stopped() -> list[KernelEvent]:
        """What streamed stays, but for words no guardrail checked and an answer the model was already asked to give
        again; a call that had not started never runs."""
        nonlocal usage
        usage = _with_cut_call(usage, state.step)
        return [
            *_cut_short(state, guarded),
            *_close_open(state, NOT_RUN["cancelled"]),
            finish("completed", "cancelled", error=None),
        ]

    if req.knowledge_withdrawn and not req.resume:
        state.text = KNOWLEDGE_WITHDRAWN
        state.searched(req.kb_ids, whole=False)
        yield TextDelta(KNOWLEDGE_WITHDRAWN)
        yield finish("completed", "final", no_answer=True)
        return
    # Always-on skills are loaded from the start, so their guardrails are checked on the question too. An agent
    # whose skills carry guardrails is guarded even before one loads: its answer is never streamed.
    rules = [*req.settings.guardrails, *(g for s in state.loaded for g in skillset.guardrails_of(s))]
    # So are the guardrails of a skill with steps that is running as the turn starts.
    if (on := state.run.running) is not None:
        ids = {on.skill_id, on.sub.skill_id if on.sub is not None else on.skill_id}
        rules.extend(g for s in state.stepped if s.skill_id in ids for g in skillset.guardrails_of(s))
    guarded = bool(rules) or any(s.guardrails for s in req.settings.skills)
    # A guarded answer streams as it is written and is replaced if its after-answer check fails, unless a rule known at
    # the start holds it until checked. A skill loaded mid-turn cannot hold: its guardrails never do (skills.py).
    streaming = not guarded or not any(r.hold for r in rules)
    checked.extend(rules)
    # The loop asks for the stop itself, also before a tool, and a tool that runs ends as it would, with the judge it
    # asks. Every other call of the turn goes to one of these, so a stop ends it and none starts after it.
    loop_model = ports.models.model_for(req.settings.model_alias) if ports.models is not None else ports.model
    state.judge_model = judge.model_for(ports.models, loop_model)
    stop = stopping.StopReads(ports.stop, ports.stop_every_s)
    model = stopping.stoppable(loop_model, stop)
    guard_model = stopping.stoppable(guard.model_for(ports.models, loop_model), stop)
    judge_model = stopping.stoppable(state.judge_model, stop)
    when_stopped(stopped)

    async def blocked(said: str) -> str | None:
        """What the person is told when words added now touch a blocked topic of the rules in force."""
        now = [*rules, *state.rules_loaded()]
        hit = await guard.check(guard_model, now, said, purpose="turn") if now else None
        return hit.rule.message if hit is not None else None

    if ports.joins is not None:
        # A reply that goes on after a pause takes no new words: they wait until it ends.
        state.words = joining.Words(ports.joins, blocked, lambda step: req.resume is not None or state.closed(step))
    if rules and req.user_turn and not req.resume:
        # A question about a blocked topic gets the guardrail's message; the answering model is never called.
        try:
            hit = await guard.check(guard_model, rules, req.user_turn, purpose="turn")
        except BudgetReachedError:
            # Nothing is written yet, so there is nothing to close on.
            state.text = BUDGET_REACHED
            yield TextDelta(BUDGET_REACHED)
            yield finish("completed", "budget_reached")
            return
        except guard.GuardrailUnavailable as e:
            state.text = GUARDRAIL_UNAVAILABLE
            yield TextDelta(GUARDRAIL_UNAVAILABLE)
            yield finish("failed", "guardrail_unavailable", error=str(e), error_code="guardrail_unavailable")
            return
        if hit is not None:
            state.text = hit.rule.message
            yield TextDelta(hit.rule.message)
            yield finish("completed", "guardrail", guardrail=_fired(hit, "before"))
            return
    # A resumed turn journalled its loads before the pause.
    if not req.resume:
        for entry, how in zip(state.loads, state.hows, strict=True):
            yield skillset.event(entry, how)
    for raised in state.events:
        yield raised
    state.events.clear()
    yield StatusChanged("thinking")
    history: list[Json] = []
    user_prompt: str | None = None
    standing = f"\n\n{joining.STANDING}" if state.words is not None else ""
    # How many passages the turn began with: its own and those of earlier searches.
    before = 0
    try:
        if req.resume:
            from . import pauses  # noqa: PLC0415 - it reads this module's names
            from .strands_loop import state as kept_run_state  # noqa: PLC0415 - its package loads a large library

            system_prompt = instructions_for(req.settings, req.variables, req.today, req.now_line, decided=True)
            system_prompt += standing
            # The history the pause keeps still holds the earlier passages, so the reply that goes on reads them by
            # the same rules as the turn that paused.
            asked_before = kept_run_state.questions(req.resume.interrupt.history)
            earlier = [q for q in asked_before if not q.startswith(UNFINISHED)][:-1]
            kept_calls = kept_run_state.steps_of_calls(req.resume.interrupt.history)
            state.turned_back, state.declined = _kept_unsent(kept_calls, req.resume)
            own = [r for r in pauses.results(req.resume.interrupt.history) if not r.earlier]
            state.called_before, state.lost_before = {r.tool for r in own}, _failed_before(state, own)
            if any(q.startswith("<knowledge>\n[") for q in earlier):
                system_prompt = f"{system_prompt}\n\n{LOOKED_UP_HOW}"
            if any(SHORTENED in q for q in earlier):
                system_prompt = f"{system_prompt} {SHORTENED_HOW}"
        else:
            # Attached files' pages come first: they are what the person asked about, numbered before knowledge.
            passages = list(req.attached)
            state.passages = list(passages)
            if req.kb_ids and req.user_turn:
                yield StatusChanged("retrieving")
                try:
                    passages = [*req.attached, *await _retrieve(req, ports, state)]
                    state.passages = list(passages)
                except KnowledgeUnavailableError:
                    state.searched(req.kb_ids, whole=False)
                    # Asked for knowledge, the turn says it is unavailable; otherwise it goes on without passages
                    # (a tool call or a plain answer needs none).
                    if req.knowledge_asked is not False:
                        state.text = KNOWLEDGE_UNAVAILABLE
                        yield TextDelta(KNOWLEDGE_UNAVAILABLE)
                        yield finish("completed", "final", no_answer=True)
                        return
            said = _said_before(req.transcript, state.passages)
            before = len(state.passages)
            ctx = assemble(
                settings=req.settings,
                tools=req.tools,
                transcript=said,
                user_turn=req.user_turn or "",
                passages=passages,
                variables=req.variables,
                attachments=req.attachments,
                today=req.today,
                now_line=req.now_line,
                block=req.data,
            )
            digest = ctx.digest
            history, system_prompt, user_prompt = ctx.history, ctx.system_prompt + standing, ctx.user_prompt
            again = [s for m in req.transcript for s in m.sources if s.found]
            if again:
                system_prompt = f"{system_prompt}\n\n{LOOKED_UP_HOW}"
            if any(len(s.snippet) >= CITED_CHARS for s in again):
                system_prompt = f"{system_prompt} {SHORTENED_HOW}"
    except UnknownVariableError as e:
        yield finish("failed", "error", error=str(e))
        return

    names = _names(req)

    start = start_of(system_prompt, loadable)

    def tail() -> Tail:
        """Read again before every model request: what earlier replies left, then what must come last and can change
        inside a turn: the running skill's current step, its rules, and the never rules."""
        return tail_of(
            picked=picked,
            carried=state.carried,
            plan=open_plan,
            waits=waited,
            runs=state.earlier_runs,
            withheld=req.withheld,
            unstarted=state.unstarted if state.run.running is None else None,
            last=prompt_writer.tail(steps.now(state.run, names), req.settings.never, req.settings.never_heading),
        )

    await _read_earlier(state)
    # The plan as the turn takes it up, for the prompt: the carried one, after a run its step waited on was read.
    open_plan = state.plan if carried_plan is not None and req.resume is None else carried_plan
    # Whether that plan's step waited on a run when the turn began, as the prompt then says.
    waited = state.waits()
    if state.plan is not None and state.plan_call is None:
        # The person has acted, so the step that waited for them is worked again, or ends when they refused it. An
        # account it waited for is known to be given only once its app answers a call without asking for it.
        state.asks_app = planner.account_of(state.plan)
        refused = _change_lost(state) == planner.NOT_APPROVED
        # Read from the plan the pause kept: a run that ended since has already moved this one on.
        paused_on = req.resume.interrupt.plan if req.resume is not None else None
        state.plan_held_back = paused_on is not None and planner.waits_again(paused_on)
        state.plan = planner.ended(state.plan, planner.NOT_APPROVED) if refused else planner.taken_up(state.plan)
        # A plan this turn goes on with: ticked like one made here, and drawn at once unless it is held back.
        rec = state.record(f"plan_{req.turn_id}", planner.NAME, {"title": state.plan["title"]})
        rec.status, rec.output, rec.view = "ok", planner.answer(state.plan), {"part": planner.part(state.plan)}
        state.plan_call = rec.tool_call_id
        if not state.plan_held_back:
            yield ToolOutput(rec)
    writing = False
    output: Any = None
    try:
        async with asyncio.timeout(req.deadline_seconds) as limit:
            from . import strands_loop  # noqa: PLC0415 - the library is large; imported only when a turn runs on it

            endpoint = _counted(_endpoint(loop_model), count)
            resumed = req.resume
            # With a schema the answer is the provider's native structured output (a json_schema response
            # format): the model may call tools, then its final message must match the schema. A mismatch goes
            # back to the model once, then ends the turn with schema_error. A gated write still stops for review.
            loop = strands_loop.run(
                endpoint=endpoint,
                tools=tools,
                start=start,
                tail=tail,
                history=history,
                prompt=user_prompt,
                step_limit=state.limit,
                params=_loop_params(req),
                paused=resumed.interrupt.history if resumed else None,
                decision=(
                    resumed.decision == "approved",
                    # A helper's review was decided on the helper's own turn, which is told of it there.
                    ("" if resumed.interrupt.nested else contract.APPROVED)
                    if resumed.decision == "approved"
                    else contract.declined(resumed.reason),
                )
                if resumed
                else None,
                response_format=_response_format(req.output_schema),
                check=_schema_check(state, req.output_schema),
                unfinished=_unfinished(state) if req.output_schema is None else None,
                exchanged=loop_messages,
                stopped=ports.stop,
                stop_every=ports.stop_every_s,
                words=state.words,
            )
            try:
                async for step in loop:
                    if isinstance(step, contract.StepStarted):
                        if (ticked := _tick_plan(state)) is not None:
                            yield ticked
                        if state.step == 1 and not req.resume and (named := state.modes.direct(1)) is not None:
                            yield ModeChanged(named.mode, named.reason, named.fixed, named.at_step)
                        state.step += 1
                    elif isinstance(step, contract.TextChunk):
                        said = step.text
                        if state.first_shown:
                            # Blank text is nothing to show in place of the first answer.
                            if not said.strip():
                                continue
                            if (cleared := _drop_first(state)) is not None:
                                yield cleared
                        if not writing:
                            writing = True
                            yield StatusChanged("writing" if streaming else "checking")
                            if state.text and not state.text.endswith("\n"):
                                # What an earlier step wrote stays a paragraph of its own.
                                said = f"\n\n{said}"
                        state.text += said
                        if streaming:
                            state.shown_text += said
                            yield TextDelta(said)
                    elif isinstance(step, contract.ToolStarted):
                        writing = False
                        if not (state.first_shown or _closes(step.name, step.arguments)):
                            state.words_from = len(state.text)
                        if step.name == asking.NAME and asking.NAME not in state.grants:
                            # Never offered, so nobody would see the question: the turn fails rather than waits.
                            raise NobodyToAsk(ASK_NO_PERSON)
                        # Read as the call starts, after the step's earlier calls ran: the body refuses it the same way.
                        # Skipped too when the body already refused it, as a plan may have landed since.
                        if step.tool_call_id in state.unplanned or (
                            (g := state.grants.get(step.name)) is not None and state.plan_first(g) is not None
                        ):
                            state.unplanned.add(step.tool_call_id)
                            continue
                        rec = state.record(step.tool_call_id, step.name, step.arguments)
                        yield StatusChanged("calling_tool")
                        yield ToolInputAvailable(rec)
                    elif isinstance(step, contract.ToolEnded):
                        rec = state.records.get(step.tool_call_id)
                        if rec is None or step.tool_call_id in state.unplanned:
                            continue
                        if rec.status == "running":
                            rec.status, rec.output = ("ok" if step.ok else "error"), step.content
                            if not step.ok and step.tool_call_id not in state.calling:
                                # Ended before its tool was reached: the step did not offer it.
                                state.not_run.add(step.tool_call_id)
                        if rec.tool in step_tools.NAMES and steps.step_to_do(state.run) and not state.first_shown:
                            state.words_from = len(state.text)
                        yield ToolOutput(rec)
                        if rec.status == "ok" and rec.writes_beside:
                            if (cleared := _drop_first(state)) is not None:
                                yield cleared
                            state.first = None
                        for raised in state.events:
                            yield raised
                        state.events.clear()
                    elif isinstance(step, contract.AskedAgain):
                        writing = False
                        if state.first_shown:
                            kept = state.text
                        else:
                            # An answer with no words takes none back: what the earlier steps wrote stays.
                            words = state.text[state.words_from :].strip()
                            kept = "" if words else state.text[: state.words_from]
                            state.text, state.words_from = kept, len(kept)
                        if state.shown_text and state.shown_text != kept:
                            state.shown_text = kept
                            yield TextReplaced(kept)
                        yield StatusChanged("thinking")
                    elif isinstance(step, contract.LoopPaused):
                        # A change waiting for its review is what there is to show.
                        if (cleared := _drop_first(state)) is not None:
                            yield cleared
                        state.first = None
                        output = step
                        all_messages = step.messages
                        if not req.resume and (named := state.modes.direct(1)) is not None:
                            yield ModeChanged(named.mode, named.reason, named.fixed, named.at_step)
                    else:
                        if not req.resume and (named := state.modes.direct(1)) is not None:
                            yield ModeChanged(named.mode, named.reason, named.fixed, named.at_step)
                        if state.shown_text and state.text != state.shown_text:
                            yield _replace(state, state.text)
                        output = json.loads(step.text) if req.output_schema is not None else step.text
                        all_messages = step.messages
                        usage = TokenUsage(
                            step.input_tokens, step.output_tokens, step.requests, step.cached_input_tokens
                        )
            except Exception as e:
                if limit.expired():
                    raise TimeoutError from e  # the call the time limit cut failed as it was closed
                raised_as = _loop_raised(e)
                if raised_as is e:
                    raise
                raise raised_as from e
            finally:
                await loop.aclose()
    except TimeoutError:
        usage = _with_cut_call(usage, state.step)
        for left in _cut_short(state, guarded):
            yield left
        for closed in _close_open(state, NOT_RUN["deadline"]):
            yield closed
        yield finish(
            "failed",
            "deadline",
            error=f"The reply took longer than {int(req.deadline_seconds)} seconds and was stopped.",
        )
        return
    except NobodyToAsk:
        for left in _cut_short(state, guarded):
            yield left
        for closed in _close_open(state, ASK_NO_PERSON):
            yield closed
        yield finish("failed", "error", error=ASK_NO_PERSON)
        return
    except QuestionAsked:
        # The question card is the second try's answer.
        if (cleared := _drop_first(state)) is not None:
            yield cleared
        if (cleared := _withhold(state, guarded)) is not None:
            yield cleared
        # The call ends the turn inside its body, so its card is sent here rather than with the loop's tool result.
        asks_with = (asking.NAME, *([req.question.grant.name] if req.question else []))
        for rec in [r for r in state.records.values() if r.tool in asks_with and r.status == "ok"]:
            yield ToolOutput(rec)
        if (held := _plan_left(state, planner.ANSWER)) is not None:
            yield held
        yield finish("completed", "final", error=None)
        return
    except WidgetLimitReached:
        for left in _cut_short(state, guarded, notice=True):
            yield left
        if not state.text and not state.shown:
            state.text = STEP_LIMIT_REACHED
            yield TextDelta(STEP_LIMIT_REACHED)
        for named in _unsent_named(state):
            yield named
        yield finish("completed", "final", error=None)
        return
    except BudgetReachedError:
        for left in _cut_short(state, guarded, notice=True):
            yield left
        for closed in _close_open(state, NOT_RUN["budget_reached"]):
            yield closed
        # The first answer is whole, so nothing is added to it.
        if not (state.first_shown and state.text):
            closing = ""
            if req.output_schema is None and endpoint is not None:
                closing = await _closing_answer(
                    endpoint=_counted(model, count),
                    guard_model=guard_model,
                    rules=rules,
                    start=start,
                    tail=tail(),
                    exchanged=loop_messages,
                    params=_loop_params(req),
                )
            said = closing if closing else (CUT_SHORT_BUDGET if state.text else BUDGET_REACHED)
            if closing and state.text:
                said = f"\n\n{closing}"
            state.text += said
            yield TextDelta(said)
        for named in _unsent_named(state):
            yield named
        yield finish("completed", "budget_reached", error=None)
        return
    except TurnLimitReached as e:
        tools = isinstance(e, ToolLimitExceeded)
        for left in _cut_short(state, guarded, notice=True):
            yield left
        # Stopped before writing anything: say why, never an empty reply. Stopped mid-answer: say it was cut short,
        # never a partial reply that reads as a complete one. The first answer is whole, so it is not called cut short.
        if not (state.first_shown and state.text):
            notice = (
                (TOOL_LIMIT_REACHED if tools else STEP_LIMIT_REACHED)
                if not state.text
                else (CUT_SHORT_TOOLS if tools else CUT_SHORT_STEPS)
            )
            state.text += notice
            yield TextDelta(notice)
        for named in _unsent_named(state):
            yield named
        stop = "max_tool_calls" if tools else "max_steps"
        for closed in _close_open(state, NOT_RUN[stop]):
            yield closed
        yield finish("completed", stop, error=None)
        return
    except contract.ReplyEnded as e:
        # The turn fails with the kit's code and a plain sentence, keeping what was written (`ENDED`).
        for left in _cut_short(state, guarded):
            yield left
        code, what, then = ENDED[e.reason]
        said = f"{what} {CHECK_FIRST if _may_have_changed(state) else then}"
        for closed in _close_open(state, said):
            yield closed
        yield finish("failed", "error", error=said, error_code=code)
        return
    except contract.WordsNotKept as e:
        for left in _cut_short(state, guarded):
            yield left
        yield finish("failed", "error", error=str(e), error_code="unavailable")
        return
    except contract.SchemaMismatch as e:
        for left in _cut_short(state, guarded):
            yield left
        # The model did not return output matching the step's schema: a failure any caller sees (a workflow step's
        # error port, a chat turn), never a completed turn without its output.
        yield finish(
            "failed",
            "schema_error",
            error=f"The answer did not match the step's output schema: {state.schema_problem or e}. "
            f"The reply began: {state.schema_reply}",
            error_code="schema_error",
        )
        return
    except contract.LoopRefused as e:
        for left in _cut_short(state, guarded):
            yield left
        code = refusal_code(e.body)
        yield finish(
            "failed",
            "error",
            error=refusal_text(e.status, e.body),
            error_status=e.status,
            error_code=code,
        )
        return
    except Exception as e:  # The turn fails with its partial text kept; the caller reports it (spec 15 4.7).
        for left in _cut_short(state, guarded):
            yield left
        yield finish("failed", "error", error=f"The model call failed: {type(e).__name__}: {e}")
        return

    if isinstance(output, contract.LoopPaused):
        if (cleared := _withhold(state, guarded)) is not None:
            yield cleared
        if (held := _plan_left(state, planner.APPROVAL, app=state.grants[output.name].server)) is not None:
            yield held
        interrupt = _paused(
            state,
            tool_call_id=output.tool_call_id,
            tool=output.name,
            arguments=output.arguments,
            why=output.reason,
            history=output.state,
            nested=output.nested,
        )
        yield ToolOutput(state.records[interrupt.pending_call.tool_call_id])
        yield Interrupted(interrupt)
        yield finish("interrupted", "interrupt", interrupt=interrupt)
        return

    state.left_unsent = bool(state.still_to_send())
    asks = planner.ACCOUNT if state.asks_app else None
    if (held := _plan_left(state, asks, answered=bool(state.text.strip()))) is not None:
        # The turn ends with steps left (a Connect card, a failed call): the next turn goes on from this step.
        yield held
    bar_met: bool | None = None
    if req.loop.rubric and req.output_schema is None and state.text.strip():
        # The quality bar: the judge reads the answer against the rubric; a fail sends its reason back for another
        # answer, at most max_rounds times, then the last answer is returned marked as not meeting the bar.
        rounds, bar_met = 0, False
        while True:
            verdict = await judge.verdict(judge_model, req.loop.rubric, state.text)
            state.judge_spent = added(state.judge_spent, verdict.usage)
            if verdict.passed:
                bar_met = True
                break
            if rounds >= req.loop.max_rounds:
                break
            rounds += 1
            try:
                retry = BAR_RETRY.format(reason=verdict.reason)
                built = build("correction", start, [*_chat(all_messages), {"role": "user", "content": retry}], tail())
                again = await structured.ask(model, system=built.system, messages=built.messages, purpose="check")
            except Exception:  # a retry that fails leaves the last answer, still marked as below the bar
                break
            usage = added(usage, again.usage)
            if again.text and state.shown_text:
                yield _replace(state, again.text)
            elif again.text:
                state.text = again.text
    asked = req.knowledge_asked if req.knowledge_asked is not None else bool(req.kb_ids)

    def base_message() -> str | None:
        """The knowledge base's no-answer message when the answer has no source (see _base_withholds)."""
        if req.output_schema is not None or not state.text.strip():
            return None
        return _base_withholds(state, len(passages) - len(req.attached), bool(asked and req.user_turn))

    if req.settings.end_check and req.output_schema is None and state.text.strip():
        # Checked before any guardrail, so a corrected answer is the one the guardrail checks.
        corrected, spent = await _end_check(
            state,
            model,
            start,
            tail(),
            all_messages,
            block=len(passages),
            earlier=before > len(passages),
            withheld=base_message() is not None,
        )
        usage = added(usage, spent)
        if corrected is not None:
            if state.shown_text:
                yield _replace(state, corrected)
            else:
                state.text = corrected
    withheld_by_base = False
    fired: GuardrailFired | None = None
    noted: GuardrailFired | None = None
    corrected_from: guard.Hit | None = None
    # Skills loaded during the reply add their guardrails to the check of the answer.
    rules.extend(state.rules_loaded())
    # The answer is checked against them, so the turn records them as checked.
    checked.extend(state.rules_loaded())
    checks_answer = bool(guarded and state.text and rules)

    # A guardrail checks the answer the model wrote before the knowledge base withholds it, so a blocked topic gets the
    # guardrail's message and audit rather than a message that hides why; every other answer is withheld here.
    if not checks_answer:
        message = base_message()
        if message is not None:
            withheld_by_base = True
            if state.shown_text:
                yield _replace(state, message)
            else:
                state.text = message

    async def check_failed(e: Exception) -> AsyncIterator[KernelEvent]:
        """The check of a finished answer ended without a verdict. The answer is kept back, on screen and in the
        result, and the turn ends: a spent budget as the budget ends a turn, any other failure as a check that did not
        run, which never passes for a clean answer."""
        if (cleared := _withhold(state, guarded)) is not None:
            yield cleared
        budget = isinstance(e, BudgetReachedError)
        state.text = BUDGET_REACHED if budget else GUARDRAIL_UNAVAILABLE
        yield TextDelta(state.text)
        if budget:
            yield finish("completed", "budget_reached")
        else:
            yield finish("failed", "guardrail_unavailable", error=str(e), error_code="guardrail_unavailable")

    for entry, how in list(zip(state.loads, state.hows, strict=True))[state.always_on() + state.restored :]:
        yield skillset.event(entry, how)
    if guarded and state.text:
        # A guarded answer is checked once complete when any rule applies; an agent guarded only by a skill that never
        # loaded, or whose pins are all off, has none. A held answer is sent here whole after its check; a streamed one
        # is already on screen and is replaced only when the check changes it.
        if rules:
            # A hit gets one correction from a tool-less agent (a correction never runs a tool or opens an approval)
            # and, if that still hits or fails in any way, the guardrail's message.
            if streaming:
                yield StatusChanged("checking")
            try:
                hit = await guard.check(guard_model, rules, state.text)
            except Exception as e:  # any end of the check without a verdict, a spent budget included
                async for ended in check_failed(e):
                    yield ended
                return
            if hit is not None:
                if not state.shown_text:
                    state.withheld = state.text
                corrected = ""
                try:
                    without = (
                        f"Your answer touched a blocked topic ({hit.topic}). Answer the question again "
                        "without it, using only what you already found."
                    )
                    built = build(
                        "correction", start, [*_chat(all_messages), {"role": "user", "content": without}], tail()
                    )
                    again = await structured.ask(model, system=built.system, messages=built.messages, purpose="check")
                    corrected = again.text
                except Exception:  # a correction that fails leaves only the refusal as safe to send
                    corrected = ""
                still = hit
                if corrected:
                    # A re-check that cannot run fails the turn closed, as the first check does, rather than passing
                    # for a hit.
                    try:
                        still = await guard.check(guard_model, rules, corrected)
                    except Exception as e:
                        async for ended in check_failed(e):
                            yield ended
                        return
                if still is not None:
                    state.text, fired = still.rule.message, _fired(still, "after")
                else:
                    state.text, noted, corrected_from = corrected, _fired(hit, "corrected"), hit
        if checks_answer and fired is None:
            message = base_message()
            if message is not None and corrected_from is not None:
                # A correction is never asked to cite, so one with no source is not shown as written; the base's
                # message would hide the topic again, so the guardrail's own message says it.
                state.text, fired, noted = corrected_from.rule.message, _fired(corrected_from, "after"), None
            elif message is not None:
                withheld_by_base = True
                state.text = message
        if not state.shown_text:
            yield TextDelta(state.text)
        elif state.text != state.shown_text:
            # Only a guardrail's replacement is recorded as taking an answer back; a withheld one is the base's.
            yield _replace(state, state.text, guardrail=fired is not None or noted is not None)
        if fired is not None:
            yield finish("completed", "guardrail", guardrail=fired)
            return

    if state.left_unsent:
        # After every check of the answer: none of them may reword it or take it out.
        state.last_line = _not_sent_line(state)
        yield TextDelta(state.last_line)

    shaped = {"output": output} if req.output_schema is not None else {}
    done = finish(
        "completed",
        "final",
        bar_met=bar_met,
        # A question back to the person found nothing to cite because it states nothing; it is not a missed answer.
        no_answer=withheld_by_base
        or bool(
            asked
            and req.user_turn
            and not passages
            and not state.order
            and not only_asks(state.text)
            and not _cited(state)
            and not _from_earlier_call(state)
        ),
        **shaped,
        **({"guardrail": noted} if noted is not None else {}),
    )
    if done.result.citations:
        yield CitationsReady(done.result.citations)
    yield done
