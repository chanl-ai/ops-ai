"""What one turn knows while it runs (`TurnState`), shared by the kernel, which ends the turn on it, and the path of a
tool call: the calls on record, the plan, the skills and their steps, the passages, and the turn's limits."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ops_contracts.knowledge_answer import only_asks
from ops_contracts.skill_run import WORKFLOW_TOOL_PREFIX, SkillRunState
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.ids import input_hash

from . import contract, joining, judge, modes, step_tools, steps, tool_cache
from . import plan as planner
from . import skills as skillset
from .events import KernelEvent, ModeChanged, SkillRunChanged
from .ports import Calling, ToolOutcome
from .types import (
    BaseAnswer,
    EarlierRun,
    Guardrail,
    LoadedSkill,
    ModeName,
    Passage,
    Plan,
    Skill,
    TokenUsage,
    ToolCallRecord,
    ToolGrant,
    TurnRequest,
)

# The built-in tool that searches knowledge bases; the kernel narrows it to the turn's own bases (_own_knowledge).
SEARCH_KNOWLEDGE = "search_knowledge"
# What a search that names no base is noted under (TurnState.searched).
EVERY_BASE = "*"
# The server a call to a name outside the agent's grants is recorded under: it reached none.
UNGRANTED = "none"
# What a call that finished this reply ended as; a repeat of one is answered from it.
DONE = ("ok", "error")
# How the answer of a call that was never tried begins, among others those of `NOT_RUN`.
NOT_TRIED = "Not run:"
# Each tool call still open when a limit or the deadline ends the turn is closed as not run, with why.
NOT_RUN = {
    "max_tool_calls": "Not run: the reply reached the most tool calls this agent may make.",
    "max_steps": "Not run: the reply reached its step limit.",
    "budget_reached": "Not run: the conversation reached its budget.",
    "deadline": "Not run: the reply took too long and was stopped.",
    "cancelled": "Not run: the person stopped the reply.",
}
# What a kernel tool answers past the agent's max_builtin_calls; said as an instruction, as present's widget cap is.
BUILTIN_LIMIT = (
    "This turn has used its {cap} calls to present, search_tools and load_skill. Do not call them again; answer in "
    "text now from what you have."
)
# What the model is told when it calls a skill step's workflow again while the run it started goes on.
ALREADY_RUNNING = (
    "Not run: this workflow was already started in this reply and had not ended when its call returned. Do not start "
    "it again in this reply; tell the person what that call said."
)
# What the model is told with a tool result the person already sees drawn, so it does not present it again.
SHOWN = (
    "The person sees this result as a table or card drawn with this step. Do not call present for it, and do not say "
    "where it is (above or below); answer in text."
)


class TurnLimitReached(Exception):
    """A limit ended the turn: the step limit (the loop's request limit), unless a subclass names another."""


class BuiltinLimitReached(TurnLimitReached):
    """A kernel tool called again after max_builtin_calls refused it: the turn ends as at the step limit, its partial
    reply marked cut short."""


class ToolLimitExceeded(TurnLimitReached):
    """The agent's tool-call budget. It ends a turn for a different reason from the step limit and says so
    differently."""


def told_before(refused_on: int | None, run_step: int) -> bool:
    """Whether the model had read a refusal made on step `refused_on` before it made a call on `run_step`: only then
    is the call a repeat that ends the turn."""
    return refused_on is not None and run_step > refused_on


def added(a: TokenUsage, b: TokenUsage) -> TokenUsage:
    # A cached count neither side knows stays unknown; one side's count stands for the sum's.
    known = [n for n in (a.cached_input_tokens, b.cached_input_tokens) if n is not None]
    return TokenUsage(
        a.input_tokens + b.input_tokens,
        a.output_tokens + b.output_tokens,
        a.requests + b.requests,
        sum(known) if known else None,
    )


def _at(run: SkillRunState) -> tuple[str, int] | None:
    """The skill and step a running-skill record is on (the sub-skill's while one runs)."""
    r = run.running
    if r is None:
        return None
    return (r.sub.skill_id, r.sub.step) if r.sub is not None else (r.skill_id, r.step)


@dataclass
class TurnedBack:
    """The calls of one tool refused for want of a plan in the last model step that made any: a step after it is the
    model trying the same change again, so an earlier one's inputs do not count."""

    step: int
    # How many calls were on record at the last of them.
    at: int
    inputs: set[str] = field(default_factory=set[str])
    # The inputs sent since, before the pause this turn goes on from.
    sent: set[str] = field(default_factory=set[str])


@dataclass(frozen=True)
class FirstAnswer:
    """A whole answer the model was asked once more about (TurnRequest.check_reply): its text, where its words begin
    (`TurnState.words_from`), and whether the person saw it stream."""

    text: str
    words_from: int
    seen: bool


@dataclass
class TurnState:
    req: TurnRequest
    grants: dict[str, ToolGrant]
    records: dict[str, ToolCallRecord] = field(default_factory=dict[str, ToolCallRecord])
    order: list[str] = field(default_factory=list[str])
    step: int = 0
    text: str = ""
    # Where in `text` the answer so far begins: after the last tool call, one that only closes or decorates the reply
    # aside (`kernel._closes`), since the words beside it are the answer.
    words_from: int = 0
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
    # The answer before the model was asked once more for the change to the part the person chose; None once a change
    # succeeded, which makes it out of date.
    first: FirstAnswer | None = None
    # `text` is still that first answer: the second try has written nothing yet.
    first_shown: bool = False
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
    # Set when a call repeated in this reply closes the tools (tool_runner.repeat), and when a reply that may have made
    # a change is asked for the answer it left out: no system tool is offered after it.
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
    # The calls that asked for an account in this reply.
    asking: set[str] = field(default_factory=set[str])
    # Set by a call that passed the conversation to another agent (ToolOutcome.passes_on).
    passed_on: bool = False
    # Set by a call whose own work had a change declined (ToolOutcome.declined).
    change_declined: bool = False
    # The tools a reply that goes on after a pause had called before it, whose results stand in what it kept.
    called_before: set[str] = field(default_factory=set[str])
    # Whether a change it sent before the pause failed.
    lost_before: bool = False
    # The model step each call was made in (0 before the first), and the one whose reads last ticked the plan: a call
    # that failed in it or before belongs to a step that is done.
    made_at: dict[str, int] = field(default_factory=dict[str, int])
    ticked_at: int = -1
    # Cleared when the plan changed outside a model step's start (a call named its run): drawn again at the next one.
    plan_drawn: bool = True
    # Set in a reply that goes on from its second decision or a later one (planner.AGAIN): which step a change was for
    # is not known, so its plan is not drawn.
    plan_held_back: bool = False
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
    # Those of them the knowledge service would not run as asked, which is no outage.
    refused_searches: set[str] = field(default_factory=set[str])
    # Set when comparing the answer with the earlier calls failed (_from_earlier_call): not tried or logged again.
    earlier_call_unread: bool = False
    # Each searched base's answer settings by id, in search order, from the knowledge block and search_knowledge.
    kb_answers: dict[str, BaseAnswer] = field(default_factory=dict[str, BaseAnswer])
    # By base, the model step whose knowledge search of it last failed or ran in part, 0 for the search before the
    # first step; without those a later step's search read whole (TurnResult.search_unfinished).
    unfinished: dict[str, int] = field(default_factory=dict[str, int])
    # Calls being made now, by (tool, input hash): the same call made twice in one step waits for the first.
    inflight: dict[tuple[str, str], asyncio.Event] = field(default_factory=dict[tuple[str, str], asyncio.Event])
    # The reads made or begun before a change to the same app: the same read again is sent, not answered from them, and
    # they are not counted as made (tool_runner.repeat).
    stale: set[str] = field(default_factory=set[str])
    # The lookups that failed in a way that may pass (ToolOutcome.may_pass), each repeat with the call it was answered
    # from, and what the model read of each call: raw on the record, in words here. This reply's alone, never stored.
    may_pass: set[str] = field(default_factory=set[str])
    repeat_of: dict[str, str] = field(default_factory=dict[str, str])
    model_read: dict[str, JsonValue] = field(default_factory=dict[str, JsonValue])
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
    # Those calls by tool, and the calls refused in code for any other reason: neither was sent.
    turned_back: dict[str, TurnedBack] = field(default_factory=dict[str, TurnedBack])
    not_run: set[str] = field(default_factory=set[str])
    # The changes of the plans the person declined in this reply, by tool and input hash: they were asked about them.
    declined: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    # Whether the finished answer leaves such a change unsent.
    left_unsent: bool = False
    # The words the person adds while the reply runs (joining.py); None when the turn has no port for them.
    words: joining.Words | None = None
    # What the reply says after the answer, once every check of the answer has run.
    last_line: str = ""

    def searched(self, bases: Sequence[str], *, whole: bool) -> None:
        """Notes how a knowledge search of `bases` ended; one that names none is of every base of the team. One that
        ran whole makes up for those of earlier steps on the same bases, never for one asked beside it in the same
        step, which was for something else."""
        if not whole:
            self.unfinished.update(dict.fromkeys(bases or [EVERY_BASE], self.step))
            return
        for base in bases or list(self.unfinished):
            if self.unfinished.get(base, self.step) < self.step:
                del self.unfinished[base]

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

    def unsent(self) -> list[str]:
        """The tools of changes refused for want of a plan and not sent since. Later calls of the tool count, with any
        input and however they ended: a call with its input corrected is the same change, and what came of it is on
        its card. One that code refused before anyone was asked (`not_run`) was not sent."""
        waiting: list[str] = []
        for tool, refused in self.turned_back.items():
            later = [self.records[i] for i in self.order[refused.at :] if i not in self.not_run]
            if len(refused.sent | {r.input_hash for r in later if r.tool == tool}) < len(refused.inputs):
                waiting.append(tool)
        return waiting

    def turn_back(self, tool: str, asked: str, step: int) -> None:
        """Keeps a call of `tool` with the input hash `asked`, refused in model step `step` for want of a plan;
        not one of a plan the person declined."""
        if (tool, asked) in self.declined:
            return
        refused = self.turned_back.get(tool)
        if refused is None or refused.step != step:
            refused = self.turned_back[tool] = TurnedBack(step, len(self.order))
        refused.at = len(self.order)
        refused.inputs.add(asked)

    def still_to_send(self) -> list[str]:
        """Those a reply that ends here leaves unsent. None while the plan waits: its last words, those since its last
        tool call, ask the person something, a call asked for an account, or a run goes on. None for an answer that
        must match a schema."""
        asks = self.asks_app is not None or only_asks(self.text[self.words_from :])
        if asks or self.waits() or self.req.output_schema is not None:
            return []
        return self.unsent()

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

    def changed(self, app: str, cache: tool_cache.ToolCache | None) -> None:
        """A write or a workflow of `app` was sent, however it ended: nothing read from the app before it answers a
        later read, in this reply (`stale`) or in the conversation (`cache`)."""
        self.stale.update(i for i, r in self.records.items() if r.server == app and r.access == "read")
        if cache is not None:
            cache.wrote(app)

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
                self.plan_drawn = self.plan_held_back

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
        self.judge_spent = added(self.judge_spent, verdict.usage)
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
        added = "".join(f"\nThen, during the reply: {said}" for said in (self.words.read if self.words else []))
        return f"The person wrote: {self.req.user_turn or ''}{added}{tools}{inputs}"

    def last_step(self, step: int) -> bool:
        """The last step of a turn offers no tool, so the turn always keeps a step to answer in. A turn of one step
        is all last step: no later step could read a tool's result, so it answers from what it was given."""
        return step >= self.limit()

    def limit(self) -> int:
        return self.step_limit or self.req.settings.max_steps

    def closed(self, step: int) -> bool:
        """Whether the model can no longer act on model step `step`: the last one offers no tool, past the call limit
        none is run, and a repeated read closed the system tools."""
        return self.last_step(step) or self.cap_told_step is not None or self.tools_closed

    def always_on(self) -> int:
        """How many of `loaded` are the always-on skills, which come first."""
        return sum(1 for s in self.req.settings.skills if s.loading == "always" and s.program is None)

    def rules_loaded(self) -> list[Guardrail]:
        """The guardrails of the skills loaded or started beside the always-on ones."""
        return [g for s in [*self.loaded[self.always_on() :], *self.started] for g in skillset.guardrails_of(s)]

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
            writes_beside=grant is not None and grant.writes_beside,
        )
        self.records[tool_call_id] = rec
        self.made_at[tool_call_id] = self.step
        self.order.append(tool_call_id)
        return rec


def numbered(state: TurnState, output: JsonValue) -> Any:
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
    return with_numbers(state.passages, result)


def with_numbers(passages: list[Passage], result: Json, most: int | None = None) -> Json:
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
                verified=bool(p.get("verified")) and not p.get("reviewOverdue"),
                review_overdue=bool(p.get("reviewOverdue")),
            )
        )
        numbered.append({"n": len(passages), **p})
    return {**result, "passages": numbered}
