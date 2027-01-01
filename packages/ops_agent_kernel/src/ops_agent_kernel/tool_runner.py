"""The path of a tool call (`tool`): what may run now, a repeat or an earlier read answered from its record, the plan a
change needs first, the reply's limits, the call through the gateway with its key, and what the model reads of it."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Any, Literal, cast

from ops_contracts.knowledge_answer import cut_short
from ops_contracts.skill_run import AGENT_TOOL_PREFIX, WORKFLOW_TOOL_PREFIX
from ops_pii import only_placeholder
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.ids import input_hash

from . import contract, modes, present, steps, tool_cache
from .events import ToolInputAvailable, ToolOutput
from .ports import KernelPorts, SearchGrant, ToolOutcome, searching, stepping
from .turn_state import DONE, NOT_RUN, SEARCH_KNOWLEDGE, SHOWN, ToolLimitExceeded, TurnState, numbered
from .types import ApprovedCall, RanCall, ToolCallRecord, ToolGrant, TurnRequest

# Why a call is not asked about once the system tools are closed; the model reads that it has no such tool.
TOOLS_CLOSED = "No tool is offered any more in this reply."
# The search_knowledge argument that asks for every base of the team; set by the kernel only (_own_knowledge).
ALL_TEAM = "allTeamKnowledgeBases"
NO_OWN_KNOWLEDGE = "This agent has no knowledge bases to search; answer from the other tools, or say it is not known."
# Added to search_knowledge's description: the knowledge block was already searched with the person's message, which on
# a follow-up ("The second one.") names no topic, so the tool is only worth calling with the topic's own words.
OWN_WORDS = (
    "Passages found with the person's message, if any, are already given. Search with the words the topic is written "
    "in (a policy's name, the situation, the step), never the message as written."
)
REPEATED_CALL = (
    "You already made this call with these arguments in this reply, and this is its result. Answer from what you have."
)
# The same with the tools still open (tool_rules): of a lookup, and of a change.
REPEATED_LOOKUP = (
    "You already made this call with these arguments in this reply, and this is its result. Go on with the rest of the "
    "work, and do not ask for it again."
)
REPEATED_CHANGE = (
    "You already made this call with these arguments in this reply, so it was not sent again, and this is its result. "
    "Go on with the rest of the work, and do not ask for it again."
)
# With tool_rules, in how many model steps of one reply a lookup that keeps failing is sent.
MOST_TRIES = 3
# What a call past max_tool_calls answers when the reply already read something, so it answers from that.
TOOL_BUDGET_SPENT = (
    "Not run: this reply has used its {cap} tool calls. Do not call another tool; answer now from the results you "
    "already have, and say in one line what you could not read."
)
# What a call answers when one of its values is only the mark left where a stored conversation had personal data.
MASKED_VALUE = (
    "Not run: {names} holds a mark such as [email], which stands for personal data that was hidden when this "
    "conversation was stored. The mark is not the value. Read the record again to get it, or ask the person for it."
)


def tool(state: TurnState, ports: KernelPorts, grant: ToolGrant, *, deferred: bool = False) -> contract.LoopTool:
    resume = state.req.resume
    token = resume.approval_token if resume and resume.decision == "approved" else None

    async def call(ctx: contract.CallContext, arguments: Json) -> Any:
        tool_call_id = ctx.tool_call_id or f"call_{len(state.order)}"
        if grant.name == SEARCH_KNOWLEDGE:
            own = _own_knowledge(state.req, arguments)
            if own is None:
                rec = state.record(tool_call_id, grant.name, arguments)
                rec.status, rec.output = "error", {"error": NO_OWN_KNOWLEDGE}
                return {"error": NO_OWN_KNOWLEDGE}
            arguments = own
            # Which bases it searches stays on the record: a later turn that holds other bases leaves the result out.
            if (seen := state.records.get(tool_call_id)) is not None:
                seen.input = own
        # Asked again here, and before a person is asked to approve: the offer was made before this model step's
        # other calls ran, and one of them may have started or left a skill.
        if (why := state.barred(grant.name, input_hash(arguments))) is not None:
            state.not_run.add(tool_call_id)
            rec = state.record(tool_call_id, grant.name, arguments)
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        if (why := state.plan_first(grant)) is not None:
            # Refused in code, so the rule never depends on the model remembering it; nothing reaches the gateway.
            # Only the model reads the refusal: the person sees the plan, then the call it was made for.
            state.plan_required = True
            state.unplanned.add(tool_call_id)
            asked_as = (grant.name, input_hash(arguments))
            state.turn_back(*asked_as, ctx.run_step)
            return {"error": modes.PLAN_DECLINED if asked_as in state.declined else why}
        if (why := _masked_value(arguments)) is not None:
            state.not_run.add(tool_call_id)
            rec = state.record(tool_call_id, grant.name, arguments)
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        if modes.is_helper(grant) or modes.is_workspace(grant):
            state.mode("helpers" if modes.is_helper(grant) else "sandbox", modes.reason_of(arguments))
            arguments = {k: v for k, v in arguments.items() if k != "why"}
        # Where the running skill stood when this call started, when it is that step's tool: its result is checked
        # for that step only, so a result that arrives after the step moved changes nothing.
        at = state.position() if steps.target(state.run) == grant.name else None
        asked = input_hash(arguments)
        if (running := state.inflight.get((grant.name, asked))) is not None:
            # The same call twice in one step: the library runs a step's calls together, so the first is still out.
            await running.wait()
        same = _answers(state, grant.name, asked)
        if same is not None and same.not_ended and at is not None and not state.of_this_attempt(same):
            # Another attempt at a step asks for a run that goes on: its owner answers with that run, which then
            # belongs to this attempt.
            same = None
        does = repeat(state, grant.name, arguments)
        if does == "close" and grant.opens_beside:
            # A repeated edit leaves the tools open: other changes the person asked for may still be to make.
            does = "earlier"
        if same is not None and does != "run" and not grant.read_anew:
            # The same call again in one reply is not sent to the system twice. Once it closes the tools the model is
            # offered no system tool, so it answers from what it has: a summary turn repeated one read until the tool
            # cap ended it with no answer.
            if does == "close":
                state.tools_closed = True
            state.repeat_of[tool_call_id] = same.tool_call_id
            rec = state.record(tool_call_id, grant.name, arguments)
            # Its card names the call it repeats, which already shows the result, so nothing is drawn twice.
            rec.status, rec.output, rec.not_ended = same.status, {"repeatOf": same.tool_call_id}, same.not_ended
            at = None if same.not_ended else at
            note = await state.step_result(ctx.run_step, at, same.output, same.status == "ok")
            if not state.req.settings.tool_rules:
                return _noted({"note": REPEATED_CALL, "result": same.output}, note)
            go_on = REPEATED_LOOKUP if grant.access == "read" else REPEATED_CHANGE
            # The record holds the raw outcome, a failure's code among it. A call with nothing kept was refused before
            # it ran, and its record holds the words the model read.
            read = state.model_read.get(same.tool_call_id, same.output)
            return _noted({"note": REPEATED_CALL if does == "close" else go_on, "result": read}, note)
        # A read this conversation already made answers from what it kept (tool_cache.py): it reaches no system and
        # spends none of the tool budget.
        cache = await ports.tool_caches.current() if ports.tool_caches and not grant.read_anew else None
        if cache is not None and grant.access == "read" and (kept := cache.get(grant.server, grant.name, asked)):
            rec = state.record(tool_call_id, grant.name, arguments)
            rec.status, rec.output, rec.cached = "ok", kept.output, True
            state.read_steps.add(state.step)
            said = kept.for_model if kept.for_model is not None else numbered(state, kept.output)
            state.model_read[tool_call_id] = said
            note = await state.step_result(ctx.run_step, at, kept.output, True)
            return _noted({"note": tool_cache.EARLIER, "result": said}, note)
        rec = state.record(tool_call_id, grant.name, arguments)
        if grant.access != "read" and (sent := _already_sent(state.req.ran_calls, rec)) is not None:
            # Sent by an earlier pass of this turn before it paused: answered from that record, never sent twice. Like
            # a kept read it reaches no system and spends no budget, and a skill step it targets still moves on.
            rec.status, rec.output, rec.not_ended = "ok", sent.output, sent.not_ended
            state.changed(grant.server, cache)
            note = await state.step_result(ctx.run_step, None if sent.not_ended else at, sent.output, True)
            said = state.model_read[tool_call_id] = numbered(state, sent.output)
            return said if note is None else _noted({"result": said}, note)
        # The agent's tool-call budget counts the calls that reach a system; the built-in present tool reaches none
        # and is bounded by the step limit instead, so an agent with no tool calls can still answer with a widget.
        cap = state.req.settings.max_tool_calls
        if cap is not None and state.granted_calls >= cap:
            # Past the budget with reads already made, every call of that step is told to stop, so the reply answers
            # from what was read; a call after that step, or a budget hit before any read, ends the turn.
            told = state.cap_told_step
            state.not_run.add(tool_call_id)
            if state.granted_calls > 0 and (told is None or told == ctx.run_step):
                state.cap_told_step = ctx.run_step
                rec = state.record(tool_call_id, grant.name, arguments)
                rec.status, rec.output = "error", {"error": NOT_RUN["max_tool_calls"]}
                return {"error": TOOL_BUDGET_SPENT.format(cap=cap)}
            raise ToolLimitExceeded(f"The agent may make {cap} tool calls a reply.")
        rec = state.record(tool_call_id, grant.name, arguments)
        state.granted_calls += 1
        done = state.inflight[(grant.name, asked)] = asyncio.Event()
        try:
            started = time.monotonic()
            # A call a person approved carries the token: a gated write's, or one the gateway sent for review.
            approved = grant.gated or ctx.tool_call_approved
            given = _given_token(state.req.approved_calls, rec.key, rec.input_hash)
            if given is None and grant.gated and ctx.tool_call_approved and state.req.resume is None:
                # Approved before the turn by its input only: a call under another key is not the one approved.
                rec.status = "gated"
                raise contract.LoopPause(None)
            if grant.name == SEARCH_KNOWLEDGE:
                state.sent_searches.add(rec.tool_call_id)
            # The turn's own bases, whatever the arguments say; a code tool's nested search is held to them too.
            grant_of = SearchGrant(tuple(state.req.kb_ids), state.req.all_team_knowledge)
            step = state.attempt() if at is not None else None
            with searching(grant_of), stepping(step, lambda so_far: _tell(state, ports, rec, so_far)) as calling:
                state.calling[tool_call_id] = calling
                rec.unanswered = True
                try:
                    outcome = await ports.tools.execute(
                        grant.name, arguments, key=rec.key, approval_token=given or (token if approved else None)
                    )
                except BaseException:
                    # Broken off or stopped while the call was out: a change may have been made.
                    if grant.access != "read":
                        state.changed(grant.server, cache)
                    raise
                rec.unanswered = False
            if grant.opens_beside:
                outcome = replace(outcome, view=None)
            if outcome.needs_review is not None and not ctx.tool_call_approved and given is None:
                # The gateway would not send it without a person: the turn pauses for approval with the reason.
                rec.status = "gated"
                raise contract.LoopPause(outcome.needs_review, outcome.nested)
            rec.duration_ms = int((time.monotonic() - started) * 1000)
            rec.status, rec.not_ended = "ok" if outcome.ok else "error", outcome.not_ended
            if outcome.refused_as_asked and rec.tool_call_id in state.sent_searches:
                state.refused_searches.add(rec.tool_call_id)
            elif rec.tool_call_id in state.sent_searches:
                named = [str(c) for c in cast(list[Any], arguments.get("collections") or [])]
                state.searched(named, whole=outcome.ok and not _ran_in_part(outcome.output))
            if outcome.asks_person:
                state.asks_app, state.asked_at = grant.server, state.step
                state.asking.add(tool_call_id)
            elif grant.server == state.asks_app and state.asked_at != state.step:
                state.asks_app = None
                state.asking.clear()
            # A run that goes on has no result yet: the call neither ticks the plan nor passes the skill's step. The
            # run remembers its conversation and its step, so a later reply reads it again.
            state.ran(outcome)
            # A call refused while the step's own run goes on is no attempt: the step still waits for that run.
            refused = outcome.run_id is None and not outcome.ok and state.holds_run()
            at = None if outcome.not_ended or refused else at
            if outcome.ok and outcome.not_ended is None:
                state.read_steps.add(state.step)
            if grant.access == "read" and not outcome.ok and outcome.may_pass:
                state.may_pass.add(tool_call_id)
            if grant.access != "read":
                # A failed one too: no failure is trusted to say that nothing changed, and reading again is cheap.
                state.changed(grant.server, cache)
            elif (
                cache is not None
                and outcome.ok
                and outcome.keep
                and tool_call_id not in state.stale
                # A search is made again: what it finds goes by the bases as they are when it is asked.
                and grant.name != SEARCH_KNOWLEDGE
            ):
                cache.put(grant.server, grant.name, asked, outcome.output, outcome.for_model)
            state.passed_on = state.passed_on or outcome.passes_on
            state.change_declined = state.change_declined or outcome.declined
            rec.output = outcome.output
            rec.view = outcome.view
            rec.signed_in = outcome.signed_in.wire() if outcome.signed_in else None
            part = (outcome.view or {}).get("part")
            drawn = [
                p for r in state.records.values() if r is not rec and isinstance(p := (r.view or {}).get("part"), dict)
            ]
            if isinstance(part, dict) and part and present.already_shown(part, drawn):
                # A record or rows an earlier call this turn already drew (a query's row, then the same record read by
                # id): drawn once.
                rec.view = None
            said = outcome.for_model if outcome.for_model is not None else outcome.output
            if outcome.ok and outcome.for_model is None:
                before = len(state.passages)
                said = numbered(state, outcome.output)
                if len(state.passages) > before:
                    state.passage_calls.add(rec.tool_call_id)
            state.model_read[tool_call_id] = said if outcome.ok else {"error": said}
            # A rule check reads the result as the system returned it, before anything is masked.
            note = await state.step_result(ctx.run_step, at, outcome.output, outcome.ok)
            if outcome.ok and (outcome.view or {}).get("part"):
                # Drawn for the person already (a table or a record): told so, the model answers in text instead of
                # presenting the same rows a second time.
                return _noted({"note": SHOWN, "result": said}, note)
            # Errors go back to the model as information so it can explain or try other arguments (spec 15 4.2).
            if note is not None:
                return _noted({"result": said} if outcome.ok else {"error": said}, note)
            return said if outcome.ok else {"error": said}
        finally:
            done.set()
            state.inflight.pop((grant.name, asked), None)

    async def offered(ctx: contract.CallContext) -> bool:
        if not state.offered(ctx, builtin=False):
            return False
        # The loop asks again as each call starts, with no input to tell a repeat by: the step's own tool goes on to
        # `call`, which refuses it with the reason or answers a repeat from its record.
        calling = bool(ctx.tool_call_id) and grant.name == steps.target(state.run)
        if not calling and state.barred(grant.name) is not None:
            return False
        # Above the agent's tool-search threshold its schema is sent only once a search finds it, except the running
        # step's own tool: the step cannot pass without it.
        return not deferred or grant.name in state.revealed or grant.name == steps.target(state.run)

    return contract.LoopTool(
        grant.name,
        f"{grant.description} {OWN_WORDS}" if grant.name == SEARCH_KNOWLEDGE else grant.description,
        grant.input_schema,
        call,
        offered,
        gated=grant.gated,
        waits_for_question=grant.writes_beside or grant.name.startswith((AGENT_TOOL_PREFIX, WORKFLOW_TOOL_PREFIX)),
        # A change refused for want of a plan is not asked about: its body says what to do first. Nor is one called once
        # the tools are closed, which the model is told it has no such tool for.
        barred=lambda arguments: (
            (TOOLS_CLOSED if state.tools_closed else state.barred(grant.name) or state.plan_first(grant))
            or _masked_value(arguments)
        ),
        approved=lambda arguments: any(a.input_hash == input_hash(arguments) for a in state.req.approved_calls),
    )


def repeat(state: TurnState, tool: str, arguments: Json) -> Literal["run", "earlier", "close"]:
    """What a call of `tool` with these arguments does in this reply: runs, is answered from the earlier one, or is
    answered from it and closes the system tools.

    With tool_rules the count is of the earlier model steps that made the call, so equal calls of one step count once
    and are all answered from its first. The second step leaves the tools open and the third closes them. A lookup
    whose every step so far failed in a way that may pass is sent again instead, in MOST_TRIES steps at most. The count
    is this pass's own: it starts again after a pause."""
    made = _made(state, tool, input_hash(arguments))
    if not made:
        return "run"
    if not state.req.settings.tool_rules:
        return "close"
    before = [r for r in made if state.made_at[r.tool_call_id] != state.step]
    times = len({state.made_at[r.tool_call_id] for r in before})
    if times < MOST_TRIES and all(_sent(state, r).tool_call_id in state.may_pass for r in before):
        return "run" if len(before) == len(made) else "earlier"
    return "earlier" if times < 2 else "close"


def _made(state: TurnState, tool: str, asked: str) -> list[ToolCallRecord]:
    """The finished calls of `tool` with the input hash `asked` that a later one is counted with, first made first."""
    return [
        r
        for r in state.records.values()
        if r.tool == tool and r.input_hash == asked and r.status in DONE and r.tool_call_id not in state.stale
    ]


def _sent(state: TurnState, rec: ToolCallRecord) -> ToolCallRecord:
    """The call that `rec` was answered from, or `rec` when it is no repeat."""
    return state.records[state.repeat_of.get(rec.tool_call_id, rec.tool_call_id)]


def _answers(state: TurnState, tool: str, asked: str) -> ToolCallRecord | None:
    """The earlier call a repeat is answered from: with tool_rules the last one sent, as a lookup may be sent again
    after it failed; otherwise the first made."""
    made = _made(state, tool, asked)
    if not made:
        return None
    return _sent(state, made[-1]) if state.req.settings.tool_rules else made[0]


def _already_sent(ran: list[RanCall], rec: ToolCallRecord) -> RanCall | None:
    """The earlier pass's write this call repeats: the same key, or else the same tool with the same input."""
    same_key = next((r for r in ran if r.key == rec.key and r.tool == rec.tool), None)
    return same_key or next((r for r in ran if r.tool == rec.tool and r.input_hash == rec.input_hash), None)


def _given_token(approved: list[ApprovedCall], key: str, digest: str) -> str | None:
    """The token of the write approved before the turn under this key and input, if any."""
    return next((a.token for a in approved if a.key == key and a.input_hash == digest), None)


def _masked_value(arguments: Json) -> str | None:
    """Why a call is not sent when a value in it is only the mark masking left: a stored conversation is masked, so a
    model that copies the value of an earlier call copies the mark, also once the agent no longer masks. None when it
    may be sent."""
    names = [k for k, v in arguments.items() if only_placeholder(v)]
    return MASKED_VALUE.format(names=", ".join(names)) if names else None


def _own_knowledge(req: TurnRequest, arguments: Json) -> Json | None:
    """A search_knowledge call as the turn may make it. The tool searches only the bases named, or every base of the
    team when the call says `allTeamKnowledgeBases`, which the kernel alone sets, for an agent given that option; a
    model's own flag is dropped. Otherwise the call is narrowed to the turn's own bases, as grounding is: those the
    model named among them, else all of them. None when the turn has none."""
    asked = {k: v for k, v in arguments.items() if k != ALL_TEAM}
    if req.all_team_knowledge:
        return {**asked, ALL_TEAM: True} if not asked.get("collections") else asked
    if not req.kb_ids:
        return None
    named = [str(c) for c in cast(list[Any], asked.get("collections") or [])]
    kept = [c for c in named if c in req.kb_ids]
    collections: JsonList = [*(kept or req.kb_ids)]
    return {**asked, "collections": collections}


def _noted(told: Json, note: str | None) -> Json:
    """What the kernel tells the model with a tool result (`note`, `result` or `error`), with what the running skill's
    step made of that result."""
    if note is None:
        return told
    return {**told, "note": f"{told['note']} {note}" if told.get("note") else note}


def _tell(state: TurnState, ports: KernelPorts, rec: ToolCallRecord, so_far: ToolOutcome) -> None:
    """The call `rec` waits on what it has started: told again with that, still running, and the plan's step with the
    run it now points to. A call that answers at once is told by its end alone."""
    if ports.told is None or so_far.not_ended is None:
        return
    state.ran(so_far)
    ports.told(ToolInputAvailable(replace(rec, output=so_far.output)))
    if state.plan_call in state.records and not state.plan_drawn:
        ports.told(ToolOutput(state.records[state.plan_call]))
        state.plan_drawn = True


def _ran_in_part(output: JsonValue) -> bool:
    """Whether a knowledge search's result says a part of the search did not run for now."""
    skipped = output.get("skippedLanes") if isinstance(output, dict) else None
    return isinstance(skipped, list) and cut_short(str(r.get("reason")) for r in skipped if isinstance(r, dict))
