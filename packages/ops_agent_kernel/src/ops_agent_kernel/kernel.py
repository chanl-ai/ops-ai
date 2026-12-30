"""One agent turn on the Strands loop (spec 15 section 4, docs/design/agents-v2/runtime-contract-and-strands-loop.md).

The loop drives model steps; the kernel owns everything that crosses a boundary: context assembly, tool calls
through the executor port with idempotency keys, gated writes ending the turn as an `Interrupt`, and resuming from
one. The agent object is built per turn and holds no state between turns.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

from jsonschema import Draft202012Validator

from ops_contracts.knowledge_answer import (
    cited_numbers,
    numbered_block,
    only_asks,
    refusal_only,
    renumbered,
    states_no_answer,
)
from ops_contracts.skill_run import WORKFLOW_TOOL_PREFIX, SkillRunState, grant_token
from ops_pii import only_placeholder
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.ids import action_id, input_hash
from ops_service_kit.model_calls import CUT_OFF, EMPTY, FILTERED
from ops_service_kit.narrow import json_object

from . import (
    answer_check,
    contract,
    guard,
    judge,
    loop_kinds,
    modes,
    pii,
    present,
    prompt_writer,
    search,
    step_tools,
    steps,
    structured,
    tool_cache,
)
from . import ask as asking
from . import plan as planner
from . import skills as skillset
from .context import UnknownVariableError, assemble, instructions_for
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
    Calling,
    KernelPorts,
    KnowledgeUnavailableError,
    SearchGrant,
    ToolOutcome,
    searching,
    stepping,
)
from .structured import BUDGET_CODES, refusal_code
from .types import (
    CITED_CHARS,
    TOOL_SEARCH_ABOVE,
    ApprovedCall,
    BaseAnswer,
    CitationRef,
    EarlierRun,
    Guardrail,
    GuardrailFired,
    GuardrailRef,
    Interrupt,
    LoadedSkill,
    ModeName,
    Passage,
    PastSource,
    PendingCall,
    Plan,
    RanCall,
    Skill,
    TokenUsage,
    ToolCallRecord,
    ToolGrant,
    TranscriptMessage,
    TurnRequest,
    TurnResult,
)

# The built-in tool that searches knowledge bases; the kernel narrows it to the turn's own bases (_own_knowledge).
SEARCH_KNOWLEDGE = "search_knowledge"
# The search_knowledge argument that asks for every base of the team; set by the kernel only (_own_knowledge).
ALL_TEAM = "allTeamKnowledgeBases"
NO_OWN_KNOWLEDGE = "This agent has no knowledge bases to search; answer from the other tools, or say it is not known."
# Added to search_knowledge's description: the knowledge block was already searched with the person's message, which on
# a follow-up ("The second one.") names no topic, so the tool is only worth calling with the topic's own words.
OWN_WORDS = (
    "Passages found with the person's message, if any, are already given. Search with the words the topic is written "
    "in (a policy's name, the situation, the step), never the message as written."
)


# The server a call to a name outside the agent's grants is recorded under: it reached none.
UNGRANTED = "none"
# The kernel's own tools: they reach no system, so they say nothing about whether a read succeeded.
KERNEL_TOOLS = (present.NAME, search.NAME, skillset.NAME, planner.NAME, asking.NAME, *step_tools.NAMES)


__all__ = ["BUDGET_CODES", "refusal_code", "refusal_text", "run_turn"]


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


def _at(run: SkillRunState) -> tuple[str, int] | None:
    """The skill and step a running-skill record is on (the sub-skill's while one runs)."""
    r = run.running
    if r is None:
        return None
    return (r.sub.skill_id, r.sub.step) if r.sub is not None else (r.skill_id, r.step)


@dataclass
class _TurnState:
    req: TurnRequest
    grants: dict[str, ToolGrant]
    records: dict[str, ToolCallRecord] = field(default_factory=dict[str, ToolCallRecord])
    order: list[str] = field(default_factory=list[str])
    step: int = 0
    text: str = ""
    # Calls that reached a granted tool this turn, against the agent's max_tool_calls (present is not one).
    granted_calls: int = 0
    # The last way the answer failed its output schema, for the error when the retries run out.
    schema_problem: str = ""
    # The start of the reply the schema check failed, for the failure people read; never sent back to the model.
    schema_reply: str = ""
    # Skills in this turn, always-on first, and what each was loaded for (spec 11 5.3).
    loaded: list[Skill] = field(default_factory=list[Skill])
    # What a guardrail kept from the person, for the audit record (TurnResult.withheld).
    withheld: str = ""
    # What the person saw stream and a guardrail then replaced (TurnResult.retracted).
    retracted: str = ""
    # Text already sent as deltas this turn.
    shown_text: str = ""
    loads: list[LoadedSkill] = field(default_factory=list[LoadedSkill])
    # How each of `loads` entered the reply (picked, carried, loaded, always), in the same order: told in the journal
    # event, kept out of the result's entries.
    hows: list[str] = field(default_factory=list[str])
    # Skills an earlier turn of the conversation loaded, kept loaded here outside this turn's load caps.
    carried: list[Skill] = field(default_factory=list[Skill])
    # Widget parts present showed this turn, against the agent's widgets_per_turn.
    shown: int = 0
    # Set once present is refused for the cap: a further call ends the turn.
    # The model step on which present was refused at the widget cap; None until then.
    present_closed: int | None = None
    # Set when the model repeats a call it already made this reply: it is offered no system tool after that.
    tools_closed: bool = False
    # The step whose calls past max_tool_calls were told to stop and answer; a call in a later step ends the turn.
    cap_told_step: int | None = None
    # The turn's plan (plan.py) as the last accepted call left it, how many times it was replaced, and the call that
    # drew it, whose part each change redraws.
    plan: Plan | None = None
    replans: int = 0
    plan_call: str | None = None
    # The model steps (state.step) whose calls to a system succeeded: the plan ticks once each such step ends.
    read_steps: set[int] = field(default_factory=set[int])
    # The runs this conversation started that hold no step any more (from the request, and from this reply's calls), by
    # id: they ended, or wait for a person. And those known to go on. A run a plan step names that is in neither has
    # not been read: it holds its step as one that goes on.
    settled_runs: dict[str, EarlierRun] = field(default_factory=dict[str, EarlierRun])
    open_runs: set[str] = field(default_factory=set[str])
    # What the model is told of the conversation's runs, one line each, as they stood when the turn began.
    earlier_runs: list[str] = field(default_factory=list[str])
    # Set when the runs the carried plan's step waited on ended before this turn: the plan stands as they left it
    # until this turn reads something, so an answer that made no call closes nothing.
    plan_settled: bool = False
    # The app whose account the plan's step waits for, on a card (ToolOutcome.asks_person), and the model step whose
    # call asked: None when an earlier reply did. Cleared once that app answers a call any other way, or the step is
    # done.
    asks_app: str | None = None
    asked_at: int | None = None
    # The model step each call was made in (0 before the first), and the one whose reads last ticked the plan: a call
    # that failed in it or before belongs to a step that is done.
    made_at: dict[str, int] = field(default_factory=dict[str, int])
    ticked_at: int = -1
    # Cleared when the plan changed outside a model step's start (a call named its run): drawn again at the next one.
    plan_drawn: bool = True
    # Each call still out, as its tool's owner sees it (`ports.Calling`): what it started is known before it answers.
    calling: dict[str, Calling] = field(default_factory=dict[str, Calling])
    # The loop's request limit, raised by max_steps each time a plan step is done; 0 until the first raise.
    step_limit: int = 0
    # Calls to the kernel's own tools this turn, against the agent's max_builtin_calls; set once one is refused.
    builtin_calls: int = 0
    builtins_refused: int | None = None
    # Deferred tools a search found, offered from the next step on.
    revealed: set[str] = field(default_factory=set[str])
    # Passages: the knowledge block's, then each a tool returned (search_knowledge), numbered on from the block's, so
    # the reply cites either with [n] and the chat draws each as a citation.
    passages: list[Passage] = field(default_factory=list[Passage])
    # The calls whose result brought passages: a turn that read only these answers from knowledge and cites it.
    passage_calls: set[str] = field(default_factory=set[str])
    # The search_knowledge calls sent to the gateway: only one of these failing says the knowledge service is down; a
    # search refused before it (a base the agent does not hold, a barred tool) is the agent's own doing.
    sent_searches: set[str] = field(default_factory=set[str])
    # Each searched base's answer settings by id, in search order, from the knowledge block and search_knowledge.
    kb_answers: dict[str, BaseAnswer] = field(default_factory=dict[str, BaseAnswer])
    # Calls being made now, by (tool, input hash): the same call made twice in one step waits for the first.
    inflight: dict[tuple[str, str], asyncio.Event] = field(default_factory=dict[tuple[str, str], asyncio.Event])
    # How many of `loads` were journalled before this turn's own loads (kept at a pause, or carried from a reply).
    restored: int = 0
    # The running-skill record (steps.py) as it stands, the agent's skills that run step by step, and whether the turn
    # returns a record at all: an agent with no such skill and no record carried returns none.
    run: SkillRunState = field(default_factory=SkillRunState)
    # How many attempts at a workflow's step this turn named (name_attempt).
    attempts_named: int = 0
    stepped: list[Skill] = field(default_factory=list[Skill])
    tracks: bool = False
    # Skills with steps this turn started, whose guardrails join the check of the answer.
    started: list[Skill] = field(default_factory=list[Skill])
    # Calls to the step tools this turn, against step_tools.limit.
    step_calls: int = 0
    # The model steps in which the current skill step's tool result was checked: two calls of that tool in one model
    # step move the record once and count as one attempt.
    judged: set[int] = field(default_factory=set[int])
    # Events a tool call raised, sent once the stream reaches its result.
    events: list[KernelEvent] = field(default_factory=list[KernelEvent])
    # By skill id, the step tools of a skill this reply stopped any way but done or switched (steps.held): not offered
    # for the rest of the reply, even as the current step's tool of another skill, unless that skill starts again
    # (which only a skill the model itself exited can: steps.final).
    held: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    # The tools reachable only as a step of a skill, with the slugs of the skills that own each (steps.owned).
    owned: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    # What the model is told when a skill picked from the menu did not start for want of an input it requires.
    unstarted: str = ""
    # The model that decides a step's sentence check (judge.model_for), and the tokens its calls spent this turn,
    # added to the turn's usage where it finishes.
    judge_model: contract.ModelEndpoint | None = None
    judge_spent: TokenUsage = field(default_factory=TokenUsage)
    # The modes the turn named (modes.py), and whether a change was refused for want of a plan.
    modes: modes.Modes = field(default_factory=lambda: modes.Modes(fixed=False))
    plan_required: bool = False
    # Calls refused for want of a plan: kept off the record and the stream; only the model is told.
    unplanned: set[str] = field(default_factory=set[str])

    def mode(self, name: ModeName, reason: str) -> None:
        """Names `name` at its first use this turn; its event goes out with the call's result."""
        if (named := self.modes.first(name, reason, max(self.step, 1))) is not None:
            self.events.append(ModeChanged(named.mode, named.reason, named.fixed, named.at_step))

    def plan_first(self, grant: ToolGrant) -> str | None:
        """Why a change may not run yet: the kind plans and the turn has shown no plan."""
        # Only while the plan tool is on offer: a skill's step names its own tool and offers nothing to plan with.
        if self.plan is not None or planner.NAME not in self.grants or not self.free():
            return None
        return modes.PLAN_FIRST if modes.needs_plan(self.req.loop, grant) else None

    def drop_carried(self) -> None:
        """A skill loaded or started in this reply takes the place of the ones carried from earlier replies: one
        on-match skill is carried at a time, and none beside a skill with steps."""
        for skill in self.carried:
            i = self.loaded.index(skill)
            del self.loaded[i], self.loads[i], self.hows[i]
            self.restored -= 1
        self.carried.clear()

    def moved(self, run: SkillRunState) -> str | None:
        """The running-skill record after a step tool or a step's tool result changed it. When the step it lands on
        calls a tool a skill stopped in this reply holds, the skill ends there, and what the model is told instead
        is returned."""
        if (stopped := steps.held(self.run, run)) is not None:
            self.held[stopped[0]] = stopped[1]
        if run.running is not None:
            self.held.pop(run.running.skill_id, None)
        if (halted := steps.halted(run, self.stepped, self.held)) is not None:
            run = halted.run
        was, self.run, now = self.run.running, run, run.running
        self.name_attempt()
        self.events.append(SkillRunChanged(run.model_copy(deep=True)))
        if now is None or (was is not None and (was.skill_id, was.version) == (now.skill_id, now.version)):
            return halted.said if halted is not None else None
        self.drop_carried()
        skill = next((s for s in self.stepped if (s.skill_id, s.version) == (now.skill_id, now.version)), None)
        if skill is not None:
            self.started.append(skill)
            entry = skillset.loaded_entry(skill, skill.use_when, now.inputs)
            self.events.append(skillset.event(entry, "started"))
        return None

    def barred(self, tool: str, asked: str | None = None) -> str | None:
        """Why a granted tool may not be offered, found by search or called now (steps.barred); None when it may.
        Knowledge search stays open beside a step's own tool when the turn has knowledge to search. A step held by a
        run that goes on may not start another; `asked`, a call's input hash, lets the same call of this reply through
        to be answered from its record. A run an earlier reply left going is the tool owner's to meet or refuse."""
        knowledge = bool(self.req.kb_ids or self.req.all_team_knowledge)
        why = steps.barred(
            self.run,
            self.stepped,
            tool,
            owned=self.owned,
            stopped=self.held,
            always=(SEARCH_KNOWLEDGE,) if knowledge else (),
        )
        if why is None and steps.target(self.run) == tool:
            going = [
                r.input_hash
                for r in self.records.values()
                if r.tool == tool and r.not_ended and self.of_this_attempt(r)
            ]
            why = ALREADY_RUNNING if going and asked not in going else None
        return why

    def waits(self) -> bool:
        """Whether a run of the plan's step being worked still holds it, or was not read."""
        return self.plan is not None and any(r not in self.settled_runs for r in planner.step_runs(self.plan))

    def asks_account(self) -> bool:
        """Whether the plan's step still waits for an account: asked for in the model step that just ended, or by an
        earlier reply. Other reads of either do not finish the step; a later one of the same reply does."""
        return self.asks_app is not None and self.asked_at in (None, self.step)

    def attempt(self) -> str | None:
        """The id of the running skill's present attempt at its step, as a tool's owner is told it; None when the step
        starts no workflow."""
        return self.run.running.attempt_id if self.run.running is not None else None

    def name_attempt(self) -> None:
        """A new id for the attempt the running skill now makes, when its step starts a workflow: a run belongs to the
        attempt that made it, never to a later one. Made from the turn and a count, so a turn replayed after a crash
        gives the same ids. The id is on the record before the call, so a reply that fails keeps it."""
        r = self.run.running
        if r is None:
            return
        r.attempt_id = None
        if (steps.target(self.run) or "").startswith(WORKFLOW_TOOL_PREFIX):
            self.attempts_named += 1
            made = f"{self.req.run_id}:{self.req.turn_id}:{self.attempts_named}"
            if self.req.handed_to is not None:
                made += f":{self.req.handed_to}"
            r.attempt_id = f"att_{hashlib.sha256(made.encode()).hexdigest()[:24]}"

    def of_this_attempt(self, rec: ToolCallRecord) -> bool:
        """Whether the present attempt at the step made the call `rec`."""
        calling = self.calling.get(rec.tool_call_id)
        return calling is not None and calling.step == self.attempt()

    def holds_run(self) -> bool:
        """Whether the present attempt at the step has a run that goes on, started in this reply or an earlier one."""
        attempt = self.attempt()
        return attempt is not None and (
            any(e.not_ended and e.step == attempt for e in self.req.earlier_runs)
            or any(r.not_ended and self.of_this_attempt(r) for r in self.records.values())
        )

    def ran(self, outcome: ToolOutcome) -> None:
        """A call of this reply started or met a run: it is known as holding its step or not, and the plan's step
        being worked points to it."""
        if outcome.run_id is None:
            return
        if outcome.not_ended is None:
            self.open_runs.discard(outcome.run_id)
            self.settled_runs[outcome.run_id] = EarlierRun(
                outcome.run_id, "", outcome.ok, outcome.output, waits_for_person=outcome.waits_for_person
            )
        else:
            self.open_runs.add(outcome.run_id)
        if self.plan is not None and not planner.finished(self.plan) and self.plan_call in self.records:
            pointed = planner.pointing(self.plan, outcome.run_id)
            if pointed != self.plan:
                self.plan = pointed
                self.records[self.plan_call].view = {"part": planner.part(self.plan)}
                self.plan_drawn = False

    def free(self) -> bool:
        """No step names a tool to call now. While one does, the model is offered that tool and nothing to plan,
        search or load with."""
        return steps.target(self.run) is None

    def position(self) -> tuple[str, int] | None:
        """The skill and step the record is on (the sub-skill's while one runs)."""
        return _at(self.run)

    async def step_result(self, run_step: int, at: tuple[str, int] | None, output: JsonValue, ok: bool) -> str | None:
        """Checks a result of the current step's tool and moves the record; what the model is told, or None when
        the call was not that step's (`at` is where the record stood when the call started). A sentence check is
        decided by the judge on the result as the tool returned it."""
        if at is None or self.position() != at or run_step in self.judged:
            return None
        self.judged.add(run_step)
        moved = steps.on_result(self.run, self.stepped, output, ok)
        said = self.moved(moved.run) or moved.said
        return await self.judge(output) or said

    async def judge(self, raw: JsonValue | None = None) -> str | None:
        """Asks the judge when the current step's sentence waits for a verdict (steps.to_judge) and moves the record
        on it; what the model is told, or None when no step waits. The judge is given the sentence and the evidence
        only: the step's result (`raw`, as the tool returned it, when given) and the skill's inputs, or for a step
        with no tool what the person wrote and the tools returned in this reply. Never the agent's instructions."""
        waiting = steps.to_judge(self.run)
        if waiting is None:
            return None
        at = self.position()
        assert self.judge_model is not None
        verdict = await judge.verdict(self.judge_model, waiting.check, self._evidence(waiting, raw))
        u = self.judge_spent
        self.judge_spent = TokenUsage(
            u.input_tokens + verdict.usage.input_tokens,
            u.output_tokens + verdict.usage.output_tokens,
            u.requests + verdict.usage.requests,
        )
        if self.position() != at or steps.to_judge(self.run) != waiting:
            # Another call of the same model step moved the record while the judge answered.
            return None
        moved = steps.decided(self.run, self.stepped, verdict.passed, verdict.reason)
        return self.moved(moved.run) or moved.said

    def _evidence(self, waiting: steps.Judging, raw: JsonValue | None) -> str:
        inputs = f"\n\nThe skill's inputs: {json.dumps(waiting.inputs)}" if waiting.inputs else ""
        if not waiting.from_reply:
            value = raw if raw is not None else waiting.value
            return f"The step's result: {json.dumps(value, default=str)}{inputs}"
        returned = [
            f"- {r.tool}: {json.dumps(r.output, default=str)}"
            for r in (self.records[i] for i in self.order)
            if r.status == "ok" and r.tool not in step_tools.NAMES
        ]
        tools = "\n\nThe tools returned in this reply:\n" + "\n".join(returned) if returned else ""
        return f"The person wrote: {self.req.user_turn or ''}{tools}{inputs}"

    def last_step(self, step: int) -> bool:
        """The last step of a turn offers no tool, so the turn always keeps a step to answer in. A turn of one step
        is all last step: no later step could read a tool's result, so it answers from what it was given."""
        return step >= self.limit()

    def limit(self) -> int:
        return self.step_limit or self.req.settings.max_steps

    def offered(self, ctx: contract.CallContext, *, builtin: bool) -> bool:
        """Whether a tool is offered on the step about to run; `ctx.run_step` is that step's number."""
        return not self.last_step(ctx.run_step) and (builtin or not self.tools_closed)

    def charge_builtin(self, run_step: int) -> str | None:
        """Counts one call to a kernel tool made on model step `run_step`. Past the cap a call gets the instruction to
        answer in text; a call on a later step, after the model has read that, ends the turn, as present's widget cap
        does. Calls a model makes together in one response are all on one step, so each past the cap is told and none
        ends the turn. They stay offered: a withdrawn tool leaves the library answering "unknown tool" and the model
        retrying until the turn fails."""
        cap = self.req.settings.max_builtin_calls
        if cap is not None and self.builtin_calls >= cap:
            if told_before(self.builtins_refused, run_step):
                raise BuiltinLimitReached(f"A kernel tool was called again after the limit of {cap} a turn.")
            if self.builtins_refused is None:
                self.builtins_refused = run_step
            return BUILTIN_LIMIT.format(cap=cap)
        self.builtin_calls += 1
        return None

    def record(self, tool_call_id: str, tool: str, arguments: Json) -> ToolCallRecord:
        """The record for a call, created on first sight. The tool function can run before its call event is
        read off the stream, so both paths go through here."""
        if tool_call_id in self.records:
            return self.records[tool_call_id]
        resume = self.req.resume
        pending = resume.interrupt.pending_call if resume else None
        if pending and pending.tool_call_id == tool_call_id:
            key = pending.key
        else:
            key = f"{self.req.run_id}:{self.req.turn_id}:{self.step}:{len(self.order)}"
            if self.req.handed_to is not None:
                key += f":{self.req.handed_to}"
        # A name the agent is not granted (guessed, or a deferred tool not yet found) is recorded with no server; the
        # model is told the tools it may call and nothing is sent anywhere.
        grant = self.grants.get(tool)
        rec = ToolCallRecord(
            tool_call_id=tool_call_id,
            key=key,
            tool=tool,
            server=grant.server if grant else UNGRANTED,
            access=grant.access if grant else "read",
            input=arguments,
            input_hash=input_hash(arguments),
            status="running",
        )
        self.records[tool_call_id] = rec
        self.made_at[tool_call_id] = self.step
        self.order.append(tool_call_id)
        return rec


# What the model is told when it calls a skill step's workflow again while the run it started goes on.
ALREADY_RUNNING = (
    "Not run: this workflow was already started in this reply and had not ended when its call returned. Do not start "
    "it again in this reply; tell the person what that call said."
)
# The step number a result read before the turn's first model step is judged under: no model step has it.
BEFORE_THE_TURN = -1
# A run's result in the system prompt is cut here, as an earlier read's line is.
EARLIER_RUN_CHARS = 700
# What the model is told with a tool result the person already sees drawn, so it does not present it again.
SHOWN = (
    "The person sees this result as a table or card drawn with this step. Do not call present for it, and do not say "
    "where it is (above or below); answer in text."
)


def _present(state: _TurnState) -> contract.LoopTool:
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
        if replies is not None and not ({"shape", "kind", "widget", "layout", "data"} & set(rest)):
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


def _ask(state: _TurnState) -> contract.LoopTool:
    """The built-in question tool: the card is the call's view, and the call ends the turn."""
    g = state.grants[asking.NAME]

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

    return _builtin(state, g, call, lambda: True)


def _builtin(
    state: _TurnState,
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


def _schema_check(state: _TurnState, schema: Json | None) -> Callable[[str], str | None] | None:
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
    system_prompt: str,
    exchanged: list[Json],
    params: Json,
) -> str:
    """The reply's one request at its budget: an answer in text from what the turn has read, with no tool offered.
    Empty when the request fails, or when a guardrail stops the answer or cannot check it: an unchecked answer is
    never sent."""
    try:
        said = await structured.ask(
            endpoint,
            system=system_prompt,
            messages=_chat(exchanged),
            prompt=CLOSING_PROMPT,
            purpose="closing",
            params=params,
        )
        text = said.text
        if text and rules and await guard.check(guard_model, rules, text) is not None:
            return ""
    except Exception:  # the reply then ends with the budget notice alone
        return ""
    return text


def told_before(refused_on: int | None, run_step: int) -> bool:
    """Whether the model had read a refusal made on step `refused_on` before it made a call on `run_step`: only then
    is the call a repeat that ends the turn."""
    return refused_on is not None and run_step > refused_on


class TurnLimitReached(Exception):
    """A limit ended the turn: the step limit (the loop's request limit), unless a subclass names another."""


class WidgetLimitReached(TurnLimitReached):
    """present called after the per-answer widget limit refused it and was withdrawn. Ends the turn with the
    text and widgets it already has."""


class BuiltinLimitReached(TurnLimitReached):
    """A kernel tool called again after max_builtin_calls refused it: the turn ends as at the step limit, its partial
    reply marked cut short."""


class QuestionAsked(WidgetLimitReached):
    """The agent asked the person a question (ask.py): the turn ends with its card; the answer is the next message."""


class NobodyToAsk(Exception):
    """A turn with nobody in the conversation called the question tool it was not offered."""


class ToolLimitExceeded(TurnLimitReached):
    """The agent's tool-call budget. It ends a turn for a different reason from the step limit and says so
    differently."""


def _with_skills(system_prompt: str, pinned: list[Skill]) -> str:
    """Always-on skill bodies after the agent's instructions, then the index of on-match skills (spec 11 5.3)."""
    added = skillset.prompt(pinned)
    return f"{system_prompt}\n\n{added}" if added else system_prompt


# How a skill whose text stands in the instructions came into the turn (`_with_earlier`).
CARRIED_AS = ("carried", "picked")


def _with_earlier(
    system_prompt: str,
    carried: list[Skill],
    plan: Plan | None = None,
    picked: list[Skill] | None = None,
    *,
    runs: list[str] | None = None,
    waits: bool = False,
    withheld: list[str] | None = None,
) -> str:
    """The bodies of skills picked for this reply and of skills an earlier turn loaded, a plan an earlier turn left open
    and the runs earlier replies left going as they stand now, after the skill index."""
    parts = [f"## {s.name} (picked by the person for this reply)\n\n{s.instructions}" for s in picked or []]
    parts += [f"## {s.name} (loaded earlier in this conversation)\n\n{s.instructions}" for s in carried]
    if plan is not None:
        parts.append(planner.prompt(plan, waits))
    if runs:
        parts.append(f"## {EARLIER_RUNS}\n\n" + "\n".join(f"- {r}" for r in runs))
    if withheld:
        parts.append(f"## {WITHHELD}\n\n{WITHHELD_HOW}\n\n" + "\n".join(f"- {w}" for w in withheld))
    return "\n\n".join([system_prompt, *parts]) if parts else system_prompt


def _withhold(state: _TurnState, guarded: bool) -> TextReplaced | None:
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


def _replace(state: _TurnState, text: str, *, guardrail: bool = False) -> TextDelta | TextReplaced:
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


def _plan(state: _TurnState) -> contract.LoopTool:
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
        return said

    return _builtin(state, g, call, lambda: state.plan is None and state.free())


def _tick_plan(state: _TurnState) -> ToolOutput | None:
    """At the start of each model step: when the step that just ended read something, the plan's current step is done
    and the next one starts, with a fresh tool-call budget and max_steps more loop steps, as one ask has. A step
    that started runs is done only when all of them have ended, and one that waits for an account not by the reads
    made beside that ask, nor by a later reply's reads of other apps. A plan a call changed since it was drawn (it
    named its run) is drawn again."""
    if state.plan is None or state.plan_call not in state.records:
        return None
    rec = state.records[state.plan_call]
    # A step whose run did not finish before this turn, or whose call a person refused, stays failed in it: another
    # read does not make it done.
    stays = (
        state.waits()
        or state.asks_account()
        or planner.not_approved(state.plan)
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
    return ToolOutput(rec)


def _plan_left(
    state: _TurnState, waits: str | None, *, answered: bool = False, app: str | None = None
) -> ToolOutput | None:
    """A plan the turn stops before finishing, redrawn on its part. Stopped for a person (`waits`, one of
    planner.WAITS: an approval, a question, an account a call asked for): its current step waits. Answered with nothing
    waiting: the answer finishes the step being worked, and steps never started are skipped. A failed call of the step
    being worked leaves the plan open, its step not finished; one a person refused stays not approved. While a run of
    the step being worked is not known to have ended, the step stays being worked however the reply stops (with what it
    waits for), and so does a plan whose runs ended before a reply that read nothing. An account an earlier reply asked
    for stays what the step waits for, whatever else this reply stops for, unless that is a call to its app (`app`);
    a reply that answered without that app is the last to carry the plan."""
    if state.plan is None or planner.finished(state.plan) or state.plan_call not in state.records:
        return None
    calls = [r for r in state.records.values() if r.tool not in KERNEL_TOOLS]
    failed = any(r.status == "error" and state.made_at.get(r.tool_call_id, 0) > state.ticked_at for r in calls)
    unasked = state.asks_app is not None and state.asked_at is None
    if unasked and app != state.asks_app:
        waits = planner.ACCOUNT
    if state.waits():
        state.plan = planner.held(state.plan, waits, state.asks_app)
    elif (state.plan_settled and planner.run_did_not_finish(state.plan)) or (
        waits is None and (planner.not_approved(state.plan) or (state.plan_settled and not state.read_steps))
    ):
        pass
    elif answered and waits is None and not failed and not any(r.not_ended for r in calls):
        state.plan = planner.closed(state.plan)
    else:
        state.plan = planner.paused(state.plan, waits, None if answered and unasked else state.asks_app)
    rec = state.records[state.plan_call]
    rec.view = {"part": planner.part(state.plan)}
    state.plan_drawn = True
    return ToolOutput(rec)


def _cut_short(state: _TurnState, guarded: bool) -> list[KernelEvent]:
    """What a reply that ends before its answer (Stop, a limit, an error) sends first: its unchecked text cleared, and
    the plan's step drawn waiting again when it still waits for an account, so the next reply knows."""
    sent = [_withhold(state, guarded), _plan_left(state, planner.ACCOUNT) if state.asks_app else None]
    return [e for e in sent if e is not None]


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


async def _read_earlier(state: _TurnState) -> None:
    """Before the first model step: the conversation's runs as the request brings them, read again by their owner. A
    run of the running skill's present attempt at its step (`EarlierRun.step`) passes or fails that step as its call's
    result would have, when it has ended or waits for a person; the step's next attempt has another id, so a run
    counts once. One that goes on leaves the step where it is. The plan's step being worked follows the runs it names:
    any that goes on (or was not read) holds it, none left holding it ticks it, and one that did not finish blocks it
    with how the run ended."""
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
        if bad is None:
            state.plan = planner.ticked(state.plan)
        else:
            state.plan = planner.ended(state.plan, planner.RUN_CANCELLED if bad.cancelled else planner.RUN_FAILED)
        state.plan_settled = True
    state.earlier_runs = list(told.values())


def _load_skill(state: _TurnState, grant: ToolGrant) -> contract.LoopTool:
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


def _step_tool(state: _TurnState, grant: ToolGrant) -> contract.LoopTool:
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


def _noted(told: Json, note: str | None) -> Json:
    """What the kernel tells the model with a tool result (`note`, `result` or `error`), with what the running skill's
    step made of that result."""
    if note is None:
        return told
    return {**told, "note": f"{told['note']} {note}" if told.get("note") else note}


def _search(state: _TurnState) -> contract.LoopTool:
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


def _found(state: _TurnState, searching: bool) -> contract.LoopTool:
    """The kernel's `search_tools`: over the deferred tools while the agent searches for its tools, else over the
    tools this turn offers."""
    return _deferred_search(state) if searching else _search(state)


def _deferred_search(state: _TurnState) -> contract.LoopTool:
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


def _tool(state: _TurnState, ports: KernelPorts, grant: ToolGrant, *, deferred: bool = False) -> contract.LoopTool:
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
            rec = state.record(tool_call_id, grant.name, arguments)
            rec.status, rec.output = "error", {"error": why}
            return {"error": why}
        if (why := state.plan_first(grant)) is not None:
            # Refused in code, so the rule never depends on the model remembering it; nothing reaches the gateway.
            # Only the model reads the refusal: the person sees the plan, then the call it was made for.
            state.plan_required = True
            state.unplanned.add(tool_call_id)
            return {"error": why}
        if (why := _masked_value(arguments)) is not None:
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
        same = next(
            (r for r in state.records.values() if r.tool == grant.name and r.input_hash == asked and r.status in DONE),
            None,
        )
        if same is not None and same.not_ended and at is not None and not state.of_this_attempt(same):
            # Another attempt at a step asks for a run that goes on: its owner answers with that run, which then
            # belongs to this attempt.
            same = None
        if same is not None:
            # The same call again in one reply is not sent to the system twice, and from here the model is offered no
            # system tool, so it answers from what it has: a summary turn repeated one read until the tool cap ended
            # it with no answer.
            state.tools_closed = True
            rec = state.record(tool_call_id, grant.name, arguments)
            # Its card names the call it repeats, which already shows the result, so nothing is drawn twice.
            rec.status, rec.output, rec.not_ended = same.status, {"repeatOf": same.tool_call_id}, same.not_ended
            at = None if same.not_ended else at
            note = await state.step_result(ctx.run_step, at, same.output, same.status == "ok")
            return _noted({"note": REPEATED_CALL, "result": same.output}, note)
        # A read this conversation already made answers from what it kept (tool_cache.py): it reaches no system and
        # spends none of the tool budget.
        cache = await ports.tool_caches.current() if ports.tool_caches is not None else None
        if cache is not None and grant.access == "read" and (kept := cache.get(grant.server, grant.name, asked)):
            rec = state.record(tool_call_id, grant.name, arguments)
            rec.status, rec.output, rec.cached = "ok", kept.output, True
            state.read_steps.add(state.step)
            said = kept.for_model if kept.for_model is not None else _numbered(state, kept.output)
            note = await state.step_result(ctx.run_step, at, kept.output, True)
            return _noted({"note": tool_cache.EARLIER, "result": said}, note)
        rec = state.record(tool_call_id, grant.name, arguments)
        if grant.access != "read" and (sent := _already_sent(state.req.ran_calls, rec)) is not None:
            # Sent by an earlier pass of this turn before it paused: answered from that record, never sent twice. Like
            # a kept read it reaches no system and spends no budget, and a skill step it targets still moves on.
            rec.status, rec.output, rec.not_ended = "ok", sent.output, sent.not_ended
            note = await state.step_result(ctx.run_step, None if sent.not_ended else at, sent.output, True)
            said = _numbered(state, sent.output)
            return said if note is None else _noted({"result": said}, note)
        # The agent's tool-call budget counts the calls that reach a system; the built-in present tool reaches none
        # and is bounded by the step limit instead, so an agent with no tool calls can still answer with a widget.
        cap = state.req.settings.max_tool_calls
        if cap is not None and state.granted_calls >= cap:
            # Past the budget with reads already made, every call of that step is told to stop, so the reply answers
            # from what was read; a call after that step, or a budget hit before any read, ends the turn.
            told = state.cap_told_step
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
                outcome = await ports.tools.execute(
                    grant.name, arguments, key=rec.key, approval_token=given or (token if approved else None)
                )
            if outcome.needs_review is not None and not ctx.tool_call_approved and given is None:
                # The gateway would not send it without a person: the turn pauses for approval with the reason.
                rec.status = "gated"
                raise contract.LoopPause(outcome.needs_review, outcome.nested)
            rec.duration_ms = int((time.monotonic() - started) * 1000)
            rec.status, rec.not_ended = "ok" if outcome.ok else "error", outcome.not_ended
            if outcome.asks_person:
                state.asks_app, state.asked_at = grant.server, state.step
            elif grant.server == state.asks_app and state.asked_at != state.step:
                state.asks_app = None
            # A run that goes on has no result yet: the call neither ticks the plan nor passes the skill's step. The
            # run remembers its conversation and its step, so a later reply reads it again.
            state.ran(outcome)
            # A call refused while the step's own run goes on is no attempt: the step still waits for that run.
            refused = outcome.run_id is None and not outcome.ok and state.holds_run()
            at = None if outcome.not_ended or refused else at
            if outcome.ok:
                if outcome.not_ended is None:
                    state.read_steps.add(state.step)
                if cache is not None and grant.access == "read":
                    cache.put(grant.server, grant.name, asked, outcome.output, outcome.for_model)
                elif cache is not None:
                    # A write or a workflow may have changed what was read from this app.
                    cache.wrote(grant.server)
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
                said = _numbered(state, outcome.output)
                if len(state.passages) > before:
                    state.passage_calls.add(rec.tool_call_id)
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
        # A change refused for want of a plan is not asked about: its body says what to do first.
        barred=lambda arguments: state.barred(grant.name) or state.plan_first(grant) or _masked_value(arguments),
        approved=lambda arguments: any(a.input_hash == input_hash(arguments) for a in state.req.approved_calls),
    )


def _already_sent(ran: list[RanCall], rec: ToolCallRecord) -> RanCall | None:
    """The earlier pass's write this call repeats: the same key, or else the same tool with the same input."""
    same_key = next((r for r in ran if r.key == rec.key and r.tool == rec.tool), None)
    return same_key or next((r for r in ran if r.tool == rec.tool and r.input_hash == rec.input_hash), None)


def _given_token(approved: list[ApprovedCall], key: str, digest: str) -> str | None:
    """The token of the write approved before the turn under this key and input, if any."""
    return next((a.token for a in approved if a.key == key and a.input_hash == digest), None)


def _numbered(state: _TurnState, output: JsonValue) -> Any:
    """A result's passages (`{"passages": [{text, title, section?, page?, knowledgeBase?, itemId?}]}`) numbered on from
    the turn's, so the model cites them as it cites the knowledge block; any other result as it is."""
    if not isinstance(output, dict):
        return output
    result = output
    answers = result.get("answers")
    if isinstance(answers, dict):
        for kb, a in answers.items():
            if isinstance(a, dict) and kb not in state.kb_answers:
                state.kb_answers[str(kb)] = BaseAnswer.of(a)
    return _with_numbers(state.passages, result)


def _with_numbers(passages: list[Passage], result: Json, most: int | None = None) -> Json:
    """`result` with its passages added to `passages` and numbered by their place there, up to number `most`."""
    found = result.get("passages")
    if not isinstance(found, list) or not found:
        return result
    numbered: JsonList = []
    for raw in found:
        if not isinstance(raw, dict) or not raw.get("text") or (most is not None and len(passages) >= most):
            numbered.append(raw)
            continue
        p = raw
        passages.append(
            Passage(
                document_id=str(p.get("itemId") or p.get("documentId") or ""),
                title=str(p.get("title") or ""),
                section=str(p.get("section") or ""),
                version=str(p.get("version") or ""),
                text=str(p["text"]),
                kb_id=str(p.get("knowledgeBase") or ""),
                page=page if isinstance(page := p.get("page"), int) else None,
                piece_number=piece if isinstance(piece := p.get("pieceNumber"), int) else None,
            )
        )
        numbered.append({"n": len(passages), **p})
    return {**result, "passages": numbered}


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
            replace(c, output=_with_numbers(passages, cast(Json, c.output), EARLIER_NUMBERED))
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


def _masked_value(arguments: Json) -> str | None:
    """Why a call is not sent when a value in it is only the mark masking left: a stored conversation is masked, so a
    model that copies the value of an earlier call copies the mark, also once the agent no longer masks. None when it
    may be sent."""
    names = [k for k, v in arguments.items() if only_placeholder(v)]
    return MASKED_VALUE.format(names=", ".join(names)) if names else None


async def _retrieve(req: TurnRequest, ports: KernelPorts, state: _TurnState) -> list[Passage]:
    """The knowledge block: the bases' own retrieval settings decide how many passages return (kb-service), and
    their answer settings are kept for the end of the turn."""
    query = (req.search_text or _with_previous_ask(req)).strip()
    if not req.kb_ids or not query:
        return []
    found = await ports.knowledge.search(query, req.kb_ids)
    state.kb_answers.update(getattr(found, "answers", None) or {})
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


def _tell(state: _TurnState, ports: KernelPorts, rec: ToolCallRecord, so_far: ToolOutcome) -> None:
    """The call `rec` waits on what it has started: told again with that, still running, and the plan's step with the
    run it now points to. A call that answers at once is told by its end alone."""
    if ports.told is None or so_far.not_ended is None:
        return
    state.ran(so_far)
    ports.told(ToolInputAvailable(replace(rec, output=so_far.output)))
    if state.plan_call in state.records and not state.plan_drawn:
        ports.told(ToolOutput(state.records[state.plan_call]))
        state.plan_drawn = True


def _close_open(state: _TurnState, why: str) -> list[ToolOutput]:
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
    state: _TurnState,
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
# What a call that finished this reply ended as; a repeat of one is answered from it.
DONE = ("ok", "error")
REPEATED_CALL = (
    "You already made this call with these arguments in this reply, and this is its result. Answer from what you have."
)
# Each tool call still open when a limit or the deadline ends the turn is closed as not run, with why.
NOT_RUN = {
    "max_tool_calls": "Not run: the reply reached the most tool calls this agent may make.",
    "max_steps": "Not run: the reply reached its step limit.",
    "budget_reached": "Not run: the conversation reached its budget.",
    "deadline": "Not run: the reply took too long and was stopped.",
    "cancelled": "Not run: the person stopped the reply.",
}
TOOL_LIMIT_REACHED = (
    "I reached the most tool calls this agent may make in one reply before I could answer. Ask again, or narrow the "
    "question."
)
# What a kernel tool answers past the agent's max_builtin_calls; said as an instruction, as present's widget cap is.
BUILTIN_LIMIT = (
    "This turn has used its {cap} calls to present, search_tools and load_skill. Do not call them again; answer in "
    "text now from what you have."
)
# What a call past max_tool_calls answers when the reply already read something, so it answers from that.
TOOL_BUDGET_SPENT = (
    "Not run: this reply has used its {cap} tool calls. Do not call another tool; answer now from the results you "
    "already have, and say in one line what you could not read."
)
# What a skill carried from an earlier turn was loaded for.
EARLIER = "earlier in this conversation"
# What a call answers when one of its values is only the mark left where a stored conversation had personal data.
MASKED_VALUE = (
    "Not run: {names} holds a mark such as [email], which stands for personal data that was hidden when this "
    "conversation was stored. The mark is not the value. Read the record again to get it, or ask the person for it."
)
EARLIER_RUNS = "Runs this conversation started, read again now"
WITHHELD = "Not available to this person"
WITHHELD_HOW = (
    "You hold these, but the person you are talking to may not use them, so they are not among your tools in this "
    "reply. When the person asks for one, say so plainly and why; never say that it does not exist."
)
STEP_LIMIT_REACHED = "I reached the step limit for one reply before I could answer. Ask again, or narrow the question."
# Appended when a limit stops a turn that had already written part of its answer, so a partial reply never reads as
# a complete one.
CUT_SHORT_TOOLS = "\n\n(Reply cut short: the agent reached the most tool calls it may make in one reply.)"
CUT_SHORT_STEPS = "\n\n(Reply cut short: the agent reached its step limit for one reply.)"
# A reply the provider ended at its length limit or by its content filter fails with the kit's code and one of these,
# never as a complete answer and never with the model library's own wording.
REPLY_CUT_OFF = "The reply was cut off at the model's length limit. Ask again for a shorter answer."
REPLY_FILTERED = "The model provider's content filter stopped this reply. Rephrase the question and ask again."
REPLY_EMPTY = "The model sent no answer: it declined, or replied with nothing. Ask again or try another model."
ENDED = {
    "length": (CUT_OFF, REPLY_CUT_OFF),
    "content_filter": (FILTERED, REPLY_FILTERED),
    "empty": (EMPTY, REPLY_EMPTY),
}
BUDGET_REACHED = "This conversation reached its budget before I could answer."
BAR_RETRY = "Your answer does not meet the bar it is checked against: {reason} Answer again, using only what you found."


def _added(a: TokenUsage, b: TokenUsage) -> TokenUsage:
    return TokenUsage(a.input_tokens + b.input_tokens, a.output_tokens + b.output_tokens, a.requests + b.requests)


CUT_SHORT_BUDGET = "\n\n(Reply cut short: the conversation reached its budget.)"
# The one request a reply may still make at its budget, with no tool offered (ports.BudgetReachedError).
CLOSING_PROMPT = (
    "The budget for this conversation is spent, so you can make no more tool calls. Answer now, in text, from what "
    "you already have, and say plainly what you could not finish."
)
KNOWLEDGE_UNAVAILABLE = (
    "The knowledge service is not available right now, so I cannot answer from the knowledge bases. Try again shortly."
)
# The unavailable line said by a base's no-answer rule, so a question back to the person or a cited answer is kept.
_UNAVAILABLE = BaseAnswer(shape="answer_with_citations", withhold_uncited=True, no_answer_message=KNOWLEDGE_UNAVAILABLE)
KNOWLEDGE_WITHDRAWN = (
    "The knowledge this conversation searches is no longer available to this agent, so I cannot answer from it. "
    "Start a new conversation, or ask the agent's owner to grant the knowledge base again."
)


def _system_calls(state: _TurnState) -> list[ToolCallRecord]:
    """Calls that reached a system; the kernel's own tools say nothing about whether the person's ask was answerable."""
    return [r for i in state.order if (r := state.records[i]).server != UNGRANTED and r.tool not in KERNEL_TOOLS]


def _base_withholds(state: _TurnState, block: int, asked: bool) -> str | None:
    """The no-answer message that replaces the answer, or None. An answer has a source when it cites a passage, when
    a call to a system brought a result this turn, or when the person attached a file whose text the turn holds;
    only an answer with none of these is withheld. Then, when it comes from knowledge (the block, calls that each
    brought passages, or knowledge asked for and nothing found), the first searched base (kb_ids order) whose answer
    settings withhold an uncited answer has its message said instead. Runs after the end check, so a correction that
    adds citations keeps the answer, and whether or not the agent turns the end check on.
    Every knowledge search is knowledge asked for, whatever it returned. A turn whose only system calls were searches,
    none bringing a passage and one sent to the gateway failing, and whose knowledge block brought none either, says
    the unavailable line when no base withholds, by the same rule as a base's message, since an uncited answer there
    could pass as coming from the base. A block that brought passages grounds the turn, so a failed search after it
    leaves the answer to the bases' own rule."""
    if state.req.attached:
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
    failed = (
        bool(systems)
        and block == 0
        and not any(r.tool_call_id in state.passage_calls for r in systems)
        and any(r.tool_call_id in state.sent_searches and r.status == "error" for r in systems)
    )
    return _UNAVAILABLE.withheld(state.text) if failed else None


async def _end_check(
    state: _TurnState,
    model: contract.ModelEndpoint,
    system_prompt: str,
    history: list[Json],
    block: int,
    *,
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
    reads_ok = not interviewed and bool(systems) and all(r.status == "ok" and r.access == "read" for r in systems)
    offered = frozenset(state.grants)
    read_only = not interviewed and all(r.access == "read" for r in systems)
    # From knowledge only: the block with no call, or calls that each brought passages (search_knowledge).
    from_knowledge = (
        (block > 0 and not systems)
        or (bool(systems) and all(r.tool_call_id in state.passage_calls for r in systems))
        or (earlier and withheld)
    )
    found = answer_check.defects(
        state.text,
        needs_citation=from_knowledge,
        all_reads_succeeded=reads_ok,
        tools=offered,
        read_only=read_only,
        looked_before=earlier,
    )
    if not found:
        return None, TokenUsage()
    try:
        again = await structured.ask(
            model,
            system=system_prompt,
            messages=_chat(history),
            prompt=answer_check.correction_prompt(found),
            purpose="check",
        )
    except Exception:  # a correction that fails leaves the answer as written
        return None, TokenUsage()
    spent = again.usage
    corrected = again.text
    if not corrected:
        return None, spent
    still = answer_check.defects(
        corrected,
        needs_citation=from_knowledge,
        all_reads_succeeded=reads_ok,
        tools=offered,
        read_only=read_only,
        looked_before=earlier,
    )
    # Citing adds numbers to what was said; a citation fix that drops most of the answer (a full reply rewritten as
    # "I could not find it") is worse than the missing number, so the answer stays as written.
    kept = not from_knowledge or len(corrected) >= len(state.text.strip()) // 2
    return (corrected if kept and len(still) < len(found) else None), spent


def _masked_event(event: ToolInputAvailable | ToolOutput) -> ToolInputAvailable | ToolOutput:
    """A call's event as the person sees it with redactPii on, whether the turn yields it or tells it during a wait."""
    return replace(event, call=pii.masked_call(event.call))


async def run_turn(req: TurnRequest, ports: KernelPorts) -> AsyncIterator[KernelEvent]:
    """Streams one turn's events, ending with exactly one `TurnFinished`. With the agent's redactPii on, what
    the turn shows and returns has personal data masked (pii.py); what the model reads, and the history a pause keeps,
    are not."""
    # The loop kind decides which of the spec's tools the turn holds (loop_kinds.py), once, before anything reads them.
    req = replace(
        req, tools=loop_kinds.offered(req.loop, req.tools), settings=loop_kinds.limits(req.loop, req.settings)
    )
    if not req.settings.redact_pii:
        async for event in _turn(req, ports):
            yield event
        return
    if (told := ports.told) is not None:

        def tell_masked(event: ToolInputAvailable | ToolOutput) -> None:
            told(_masked_event(event))

        ports = replace(ports, told=tell_masked)
    stream = pii.StreamMasker()
    async for event in _turn(req, ports):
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


def _schema_tokens(grants: list[ToolGrant]) -> int:
    """The granted tools' schemas as the model would be sent them, estimated at 4 characters of JSON a token."""
    sent = [{"name": g.name, "description": g.description, "parameters": g.input_schema} for g in grants]
    return len(json.dumps(sent)) // 4


def _pins_offered(grants: list[ToolGrant], pinned: frozenset[str], budget: int | None, limit: int) -> set[str]:
    """The pinned tools sent on every step while tools are searched: in name order, each one that still fits the token
    budget and keeps the offered tools (search_knowledge included) at or under `limit`. A pin past either is found by
    search_tools like any other tool, so a long pin list cannot fill the prompt or pass the provider's cap on tools
    in one request. No budget leaves the tokens unbounded."""
    by_name = {g.name: g for g in grants}
    taken = [by_name[SEARCH_KNOWLEDGE]] if SEARCH_KNOWLEDGE in by_name else []
    for name in sorted(pinned & (by_name.keys() - {SEARCH_KNOWLEDGE})):
        if len(taken) < limit and (budget is None or _schema_tokens([*taken, by_name[name]]) <= budget):
            taken.append(by_name[name])
    return {g.name for g in taken}


async def _turn(req: TurnRequest, ports: KernelPorts) -> AsyncIterator[KernelEvent]:
    """One turn's events as the model's loop produces them."""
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
        and (len(req.tools) > above or (budget is not None and _schema_tokens(req.tools) > budget))
    )
    plans = builtins and loop_kinds.has_plan(req.loop)
    state = _TurnState(
        req=req,
        grants={
            **{t.name: t for t in req.tools},
            **({present.NAME: present.grant(req.settings), search.NAME: search.SEARCH} if builtins else {}),
            **({planner.NAME: planner.GRANT} if plans else {}),
            **({asking.NAME: asking.GRANT} if builtins and req.asker else {}),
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
        _tool(state, ports, g, deferred=searching and g.name not in kept)
        for g in sorted(req.tools, key=lambda t: t.name)
    ] + (
        [
            _present(state),
            *([_plan(state)] if plans else []),
            *([_ask(state)] if asking.NAME in state.grants else []),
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
    usage = TokenUsage()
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
        # A reply that says it cannot answer cites nothing, whatever markers it ends in, and says only what is missing.
        # A base's own no-answer message is said whole: its owner wrote the follow-up sentence on purpose.
        refused = states_no_answer(state.text)
        configured = state.text in {a.no_answer_message for a in state.kb_answers.values() if a.no_answer_message}
        cited = (
            [] if refused else [CitationRef(n, every[n - 1]) for n in cited_numbers(state.text) if 0 < n <= len(every)]
        )
        return TurnFinished(
            TurnResult(
                turn_id=req.turn_id,
                status=status,
                stop_reason=cast(Any, stop),
                text=refusal_only(state.text) if refused and not configured else state.text,
                tool_calls=records,
                citations=cited,
                context_digest=digest,
                model_name=answered,
                usage=TokenUsage(
                    usage.input_tokens + state.judge_spent.input_tokens,
                    usage.output_tokens + state.judge_spent.output_tokens,
                    usage.requests + state.judge_spent.requests,
                ),
                skills=list(state.loads),
                withheld=state.withheld or None,
                retracted=state.retracted or None,
                guardrails_checked=[ref(g) for g in dict.fromkeys(checked)],
                guardrails_off=[ref(g) for g in req.settings.guardrails_off],
                run=state.run.model_copy(deep=True) if state.tracks else None,
                modes=list(state.modes.steps),
                plan_required=state.plan_required,
                discovery_cap_reached=req.settings.max_builtin_calls if state.builtins_refused is not None else None,
                **extra,
            )
        )

    if req.knowledge_withdrawn and not req.resume:
        state.text = KNOWLEDGE_WITHDRAWN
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
    model = ports.models.model_for(req.settings.model_alias) if ports.models is not None else ports.model
    guard_model = guard.model_for(ports.models, model)
    state.judge_model = judge.model_for(ports.models, model)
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
    # How many passages the turn began with: its own and those of earlier searches.
    before = 0
    try:
        if req.resume:
            from .strands_loop.state import questions  # noqa: PLC0415 - the loop's package loads its large library

            system_prompt = instructions_for(req.settings, req.variables, req.today, decided=True)
            # The history the pause keeps still holds the earlier passages, so the reply that goes on reads them by
            # the same rules as the turn that paused.
            earlier = questions(req.resume.interrupt.history)[:-1]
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
            )
            digest = ctx.digest
            history, system_prompt, user_prompt = ctx.history, ctx.system_prompt, ctx.user_prompt
            again = [s for m in req.transcript for s in m.sources if s.found]
            if again:
                system_prompt = f"{system_prompt}\n\n{LOOKED_UP_HOW}"
            if any(len(s.snippet) >= CITED_CHARS for s in again):
                system_prompt = f"{system_prompt} {SHORTENED_HOW}"
    except UnknownVariableError as e:
        yield finish("failed", "error", error=str(e))
        return

    names = _names(req)

    def instructions() -> str:
        """The system prompt, written again before every model request: the skill lists and what earlier replies
        left, then what must come last and can change inside a turn: the running skill's current step, its rules,
        and the never rules."""
        written = _with_earlier(
            _with_skills(system_prompt, loadable),
            state.carried,
            open_plan,
            picked,
            runs=state.earlier_runs,
            waits=waited,
            withheld=req.withheld,
        )
        if state.unstarted and state.run.running is None:
            written = f"{written}\n\n# A skill the person picked did not start\n{state.unstarted}"
        last = prompt_writer.tail(steps.now(state.run, names), req.settings.never, req.settings.never_heading)
        return f"{written}\n\n{last}" if last else written

    await _read_earlier(state)
    # The plan as the turn takes it up, for the prompt: the carried one, after a run its step waited on was read.
    open_plan = state.plan if carried_plan is not None and req.resume is None else carried_plan
    # Whether that plan's step waited on a run when the turn began, as the prompt then says.
    waited = state.waits()
    if state.plan is not None and state.plan_call is None:
        # The person has acted, so the step that waited for them is worked again, or ends when they refused it. An
        # account it waited for is known to be given only once its app answers a call without asking for it.
        state.asks_app = planner.account_of(state.plan)
        refused = req.resume is not None and req.resume.decision == "rejected" and not state.waits()
        state.plan = planner.ended(state.plan, planner.NOT_APPROVED) if refused else planner.taken_up(state.plan)
        # A plan this turn goes on with: drawn at once, and ticked like one made here.
        rec = state.record(f"plan_{req.turn_id}", planner.NAME, {"title": state.plan["title"]})
        rec.status, rec.output, rec.view = "ok", planner.answer(state.plan), {"part": planner.part(state.plan)}
        state.plan_call = rec.tool_call_id
        yield ToolOutput(rec)
    writing = False
    output: Any = None
    try:
        async with asyncio.timeout(req.deadline_seconds):
            from . import strands_loop  # noqa: PLC0415 - the library is large; imported only when a turn runs on it

            endpoint = _endpoint(model)
            resumed = req.resume
            try:
                # With a schema the answer is the provider's native structured output (a json_schema response
                # format): the model may call tools, then its final message must match the schema. A mismatch goes
                # back to the model once, then ends the turn with schema_error. A gated write still stops for review.
                async for step in strands_loop.run(
                    endpoint=endpoint,
                    tools=tools,
                    instructions=instructions,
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
                    exchanged=loop_messages,
                    stopped=ports.stop,
                ):
                    if isinstance(step, contract.StepStarted):
                        if (ticked := _tick_plan(state)) is not None:
                            yield ticked
                        if state.step == 1 and not req.resume and (named := state.modes.direct(1)) is not None:
                            yield ModeChanged(named.mode, named.reason, named.fixed, named.at_step)
                        state.step += 1
                    elif isinstance(step, contract.TextChunk):
                        if not writing:
                            writing = True
                            yield StatusChanged("writing" if streaming else "checking")
                        state.text += step.text
                        if streaming:
                            state.shown_text += step.text
                            yield TextDelta(step.text)
                    elif isinstance(step, contract.ToolStarted):
                        writing = False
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
                        yield ToolOutput(rec)
                        for raised in state.events:
                            yield raised
                        state.events.clear()
                    elif isinstance(step, contract.LoopPaused):
                        output = step
                        all_messages = step.messages
                        if not req.resume and (named := state.modes.direct(1)) is not None:
                            yield ModeChanged(named.mode, named.reason, named.fixed, named.at_step)
                    else:
                        if not req.resume and (named := state.modes.direct(1)) is not None:
                            yield ModeChanged(named.mode, named.reason, named.fixed, named.at_step)
                        output = json.loads(step.text) if req.output_schema is not None else step.text
                        all_messages = step.messages
                        usage = TokenUsage(step.input_tokens, step.output_tokens, step.requests)
            except Exception as e:
                raised_as = _loop_raised(e)
                if raised_as is e:
                    raise
                raise raised_as from e
    except TimeoutError:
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
        if (cleared := _withhold(state, guarded)) is not None:
            yield cleared
        # The call ends the turn inside its body, so its card is sent here rather than with the loop's tool result.
        for rec in [r for r in state.records.values() if r.tool == asking.NAME and r.status == "ok"]:
            yield ToolOutput(rec)
        if (held := _plan_left(state, planner.ANSWER)) is not None:
            yield held
        yield finish("completed", "final", error=None)
        return
    except contract.TurnStopped:
        # Stopped by a person (KernelPorts.stop): what streamed stays, and a call that had not started never runs.
        for left in _cut_short(state, guarded):
            yield left
        for closed in _close_open(state, NOT_RUN["cancelled"]):
            yield closed
        yield finish("completed", "cancelled", error=None)
        return
    except WidgetLimitReached:
        for left in _cut_short(state, guarded):
            yield left
        if not state.text and not state.shown:
            state.text = STEP_LIMIT_REACHED
            yield TextDelta(STEP_LIMIT_REACHED)
        yield finish("completed", "final", error=None)
        return
    except BudgetReachedError:
        for left in _cut_short(state, guarded):
            yield left
        for closed in _close_open(state, NOT_RUN["budget_reached"]):
            yield closed
        closing = ""
        if req.output_schema is None and endpoint is not None:
            closing = await _closing_answer(
                endpoint=endpoint,
                guard_model=guard_model,
                rules=rules,
                system_prompt=instructions(),
                exchanged=loop_messages,
                params=_loop_params(req),
            )
        said = closing if closing else (CUT_SHORT_BUDGET if state.text else BUDGET_REACHED)
        if closing and state.text:
            said = f"\n\n{closing}"
        state.text += said
        yield TextDelta(said)
        yield finish("completed", "budget_reached", error=None)
        return
    except TurnLimitReached as e:
        tools = isinstance(e, ToolLimitExceeded)
        for left in _cut_short(state, guarded):
            yield left
        # Stopped before writing anything: say why, never an empty reply. Stopped mid-answer: say it was cut short,
        # never a partial reply that reads as a complete one.
        notice = (
            (TOOL_LIMIT_REACHED if tools else STEP_LIMIT_REACHED)
            if not state.text
            else (CUT_SHORT_TOOLS if tools else CUT_SHORT_STEPS)
        )
        state.text += notice
        yield TextDelta(notice)
        stop = "max_tool_calls" if tools else "max_steps"
        for closed in _close_open(state, NOT_RUN[stop]):
            yield closed
        yield finish("completed", stop, error=None)
        return
    except contract.ReplyEnded as e:
        # The provider cut the reply off at its length limit or filtered it: the turn fails with the kit's code and a
        # plain sentence, keeping what was written, never as a complete answer or in the loop library's wording.
        for left in _cut_short(state, guarded):
            yield left
        code, said = ENDED[e.reason]
        for closed in _close_open(state, said):
            yield closed
        yield finish("failed", "error", error=said, error_code=code)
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

    asks = planner.ACCOUNT if state.asks_app else None
    if (held := _plan_left(state, asks, answered=bool(state.text.strip()))) is not None:
        # The turn ends with steps left (a Connect card, a failed call): the next turn goes on from this step.
        yield held
    bar_met: bool | None = None
    if req.loop.rubric and req.output_schema is None and state.text.strip():
        # The quality bar: the judge reads the answer against the rubric; a fail sends its reason back for another
        # answer, at most max_rounds times, then the last answer is returned marked as not meeting the bar.
        rounds, bar_met = 0, False
        judge_model = state.judge_model or model
        while True:
            verdict = await judge.verdict(judge_model, req.loop.rubric, state.text)
            state.judge_spent = _added(state.judge_spent, verdict.usage)
            if verdict.passed:
                bar_met = True
                break
            if rounds >= req.loop.max_rounds:
                break
            rounds += 1
            try:
                again = await structured.ask(
                    model,
                    system=instructions(),
                    messages=_chat(all_messages),
                    prompt=BAR_RETRY.format(reason=verdict.reason),
                    purpose="check",
                )
            except Exception:  # a retry that fails leaves the last answer, still marked as below the bar
                break
            usage = _added(usage, again.usage)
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
            instructions(),
            all_messages,
            len(passages),
            earlier=before > len(passages),
            withheld=base_message() is not None,
        )
        usage = TokenUsage(
            usage.input_tokens + spent.input_tokens,
            usage.output_tokens + spent.output_tokens,
            usage.requests + spent.requests,
        )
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
    always_count = sum(1 for s in req.settings.skills if s.loading == "always" and s.program is None)
    for s in [*state.loaded[always_count:], *state.started]:
        rules.extend(skillset.guardrails_of(s))
        # The answer is checked against them, so the turn records them as checked.
        checked.extend(skillset.guardrails_of(s))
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

    for entry, how in list(zip(state.loads, state.hows, strict=True))[always_count + state.restored :]:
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
                    again = await structured.ask(
                        model,
                        system=instructions(),
                        messages=_chat(all_messages),
                        prompt=f"Your answer touched a blocked topic ({hit.topic}). Answer the question again "
                        "without it, using only what you already found.",
                        purpose="check",
                    )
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

    shaped = {"output": output} if req.output_schema is not None else {}
    done = finish(
        "completed",
        "final",
        bar_met=bar_met,
        # A question back to the person found nothing to cite because it states nothing; it is not a missed answer.
        no_answer=withheld_by_base
        or bool(asked and req.user_turn and not passages and not state.order and not only_asks(state.text)),
        **shaped,
        **({"guardrail": noted} if noted is not None else {}),
    )
    if done.result.citations:
        yield CitationsReady(done.result.citations)
    yield done
