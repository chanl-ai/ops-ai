"""What every graph node needs, and running a kernel turn inside a node with its events on the run stream."""

from __future__ import annotations

import base64
import re
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, NotRequired, Protocol, TypedDict, cast

from langgraph.config import get_config, get_stream_writer

from ops_agent_kernel.events import (
    CitationsReady,
    ModeChanged,
    PlanChanged,
    SkillLoaded,
    SkillRunChanged,
    StatusChanged,
    TextDelta,
    TextReplaced,
    ToolInputAvailable,
    ToolOutput,
    TurnFinished,
)
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolExecutor, ToolOutcome
from ops_agent_kernel.types import (
    CITED_CHARS,
    Access,
    AgentSettings,
    EarlierRun,
    Interrupt,
    LoadedSkill,
    PendingCall,
    Plan,
    PromptFragment,
    ToolCallRecord,
    ToolGrant,
    TurnRequest,
    TurnResult,
)
from ops_agents.activities.attachments import ATTACHMENT_KB
from ops_agents.activities.catalog import AgentDefinition, Catalog
from ops_agents.activities.tool_directory import CatalogTools, ToolDirectory, grants_for
from ops_agents.activities.tools import ReplySender
from ops_agents.domain.turn_person import TURN_PERSON
from ops_contracts.skill_run import AGENT_TOOL_PREFIX, WORKFLOW_TOOL_PREFIX, SkillRunState
from ops_metering import Usage
from ops_service_kit.http import Json, JsonValue
from ops_store.schedule import InvalidSchedule
from ops_store.schedule.wall_time import zone

from ..store.outbox import WITHHELD
from .metering import Meter, metered
from .models import GraphModels
from .usage import report_usage


def now_utc() -> datetime:
    return datetime.now(UTC)


def known_zone(name: object) -> str | None:
    """`name` when it is a time zone, else None: a client's text reaches the agent's instructions only as the name of
    a zone this install knows."""
    try:
        return zone(name).key if isinstance(name, str) and name else None
    except InvalidSchedule:
        return None


def today(time_zone: str | None = None, at: datetime | None = None) -> str:
    """The line that tells an agent the date: the day it is in `time_zone`, or in UTC when none is known, now or at
    `at`."""
    name = known_zone(time_zone) or "UTC"
    day = (at or now_utc()).astimezone(zone(name))
    return f"Today is {day:%A}, {day.day} {day:%B} {day.year} ({name})."


# files-service's code for an edit that reached outside the part a message chose.
OUTSIDE_CHOICE = "outside_choice"
CHOSEN_PART_GONE = "chosen_part_gone"


def item_id(value: object) -> str | None:
    """`value` when it is written as an id, else None: a client's text reaches the agent's instructions only so."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) else None


def chosen_part(pieces: Sequence[str], words: str | None, after: str | None) -> Json | None:
    """The part of a document a message is about, as a run keeps it: only ids are read as ids."""
    if ids := [p for p in dict.fromkeys(pieces) if item_id(p)]:
        return {"pieces": [*ids], **({"words": words} if words else {})}
    return {"after": at} if (at := item_id(after)) else None


def part_limit(document: object, chosen: Json | None, left: Sequence[str] | None = None) -> Json | None:
    """What a reply's edits are held to: the part of the open document the message chose, and `left`, the
    documents a question offered and the person did not take."""
    if (known := item_id(document)) is None or not (chosen or left):
        return None
    at = {} if not chosen else {"after": chosen["after"]} if "after" in chosen else {"pieces": chosen["pieces"]}
    return {"documentId": known, **at, **({"notDocuments": [*left]} if left else {})}


def open_beside(document: object, chosen: Json | None = None) -> str | None:
    """The line that tells an agent which document the person has open beside the chat, and which part of it they
    chose for this message."""
    if (known := item_id(document)) is None:
        return None
    return (
        f"The person has the document {known} open beside this chat. When they say this document, or ask for a "
        "change without naming one, they mean it. Read it as it is now before you change it." + _chosen_line(chosen)
    )


def _chosen_line(chosen: Json | None) -> str:
    if not chosen:
        return ""
    if after := chosen.get("after"):
        return (
            f" They ask for something new right after the piece {after}: add it there, in the document and not only "
            "in your reply, and leave every other piece as it is."
        )
    pieces = ", ".join(str(p) for p in cast("list[JsonValue]", chosen["pieces"]))
    only = " Of its text they chose only the words given as `chosen`; keep the rest." if chosen.get("words") else ""
    return (
        f" They chose this part of it for this message: {pieces}. By this they mean that part. Make "
        "the change they ask for in the document: new wording that is only in your reply changes nothing. Leave every "
        f"other piece as it is.{only}"
    )


def sent_now() -> str:
    """The time a message is sent, as `moment` reads it back when its turn runs."""
    return now_utc().isoformat()


def moment(value: object) -> datetime | None:
    """The time `value` names, else None: a run's raw input may carry any text here, and only a time is read."""
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    # The first and last years are refused: moving them to a time zone can leave the calendar.
    return at if at is not None and at.tzinfo is not None and 1 < at.year < 9999 else None


def turn_time(sent_at: object = None) -> datetime:
    """The time a turn runs on: when its message was sent, or now when that is not known."""
    return moment(sent_at) or now_utc()


# The `time_zone` and `sent_at` of the turn that is running, for the helper agents it asks.
TURN_TIME: ContextVar[Json | None] = ContextVar("ops_turn_time", default=None)


@contextmanager
def in_turn_time(time_zone: object, at: datetime) -> Generator[None]:
    token = TURN_TIME.set({"time_zone": known_zone(time_zone), "sent_at": at.isoformat()})
    try:
        yield
    finally:
        TURN_TIME.reset(token)


class HeldAgents(Protocol):
    """The agents of `ids` the current tenant holds, each with its owning team. The catalogue holds every tenant's live
    agents by id, so a run that names its agent in its input checks it here before serving it."""

    async def tenant_owners(self, ids: set[str]) -> dict[str, str]: ...


@dataclass(frozen=True)
class GraphDeps:
    catalog: Catalog
    ports: KernelPorts
    models: GraphModels
    replies: ReplySender
    model_alias: str
    # An attachment's text by files-service file id, from its reading in documents-service (E4, E6).
    files: FileReader | None = None
    # Checks each model call against the thread's budget and records its usage (E12); None meters nothing.
    meter: Meter | None = None
    # Starts a published workflow as a child thread when an agent calls it as a tool; None offers no workflow tools.
    workflows: WorkflowRunner | None = None
    # The tools an agent may be granted (tools-service's registry); None reads the fixture catalogue (unit tests).
    tools: ToolDirectory | None = None
    # Runs a specialist agent's turn when the team's default agent calls it as a tool; None offers none.
    agents: AgentRunner | None = None
    # What the agent remembers about the turn's person: their profile and search_memory; None remembers nothing.
    memory: MemoryRunner | None = None
    # The team's apps and the person's sign-in to each, for the team's default agent; None names no apps.
    apps: AppsRunner | None = None
    # The Ops tools for the team's default agent; None offers none.
    ops: OpsRunner | None = None
    # Which agents the run's tenant holds (the agent registry); None checks nothing (unit tests).
    held_agents: HeldAgents | None = None
    # Which of some replies saved a document (GatewayClient.written_turns); None says nothing of any reply.
    written: Callable[[Sequence[str]], Awaitable[list[str]]] | None = None
    # The tool port of an agent's reply, which goes on when a call gets no answer; a workflow's step runs on
    # `ports.tools`, which raises then. None replies on `ports.tools` too (unit tests).
    reply_tools: ToolExecutor | None = None


async def needs_step_up(deps: GraphDeps, tool: str) -> bool:
    """Whether approving a call to `tool` needs a step-up: only when its operation asks for one."""
    ops = await (deps.tools or CatalogTools(deps.catalog)).operations()
    return any(o.name == tool and o.step_up for o in ops)


async def agent_grants(deps: GraphDeps, agent: AgentDefinition) -> list[ToolGrant]:
    """The registry's grants for the tools `agent` holds, with each one's description and input schema."""
    return await grants_for(deps.tools or CatalogTools(deps.catalog), agent.granted_tools())


class WorkflowRunner(Protocol):
    """The API side of workflows as agent tools (docs/architecture/workflows-as-tools.md), so this layer does not
    import the API."""

    async def offers(self, granted: list[str]) -> list[ToolGrant]:
        """Tool grants for the `workflow:<id>` names an agent holds whose workflow is published."""
        ...

    async def holds(self, granted: list[str]) -> set[str]:
        """Those same workflows, by tool name, whoever the turn is for; asked by `held_with_no_person` alone."""
        ...

    async def run(
        self,
        *,
        workflow: str,
        arguments: Json,
        key: str,
        parent_thread_id: str,
        parent_run_id: str | None,
        graph_input: Json | None = None,
        meta: Json | None = None,
    ) -> ToolOutcome:
        """Finds or creates the child thread for `key`, runs it, and returns its result or a handle to its review.
        `graph_input` is the child's whole state when it is more than an email; `meta` overrides the thread meta."""
        ...

    async def of_chat(self, chat_id: str, *, since: str | None, ids: Sequence[str]) -> list[EarlierRun]:
        """The runs a chat started that its next reply reads, as they stand now: those not ended, those ended since
        `since` and those named in `ids`."""
        ...

    async def withheld(self, granted: list[str]) -> list[str]:
        """One sentence for each granted workflow the turn's person may not run."""
        ...


@dataclass(frozen=True)
class WorkflowTools:
    """The kernel's tool port with workflow tools routed to the runner; every other tool goes to `inner`."""

    inner: ToolExecutor
    runner: WorkflowRunner

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if not tool.startswith(WORKFLOW_TOOL_PREFIX):
            return await self.inner.execute(tool, arguments, key=key, approval_token=approval_token)
        configurable = get_config().get("configurable") or {}
        return await self.runner.run(
            workflow=tool.removeprefix(WORKFLOW_TOOL_PREFIX),
            arguments=arguments,
            key=key,
            parent_thread_id=str(configurable["thread_id"]),
            parent_run_id=configurable.get("run_id"),
        )


MEMORY_TOOL = "search_memory"
# The Ops tools: the team default agent's reads of the person's cases, Human Tasks, runs and workflows.
OPS_SERVER = "ops"
# The built-in tools that find one of the team's files by name (tools-service file_tools).
FILE_TOOLS = ("read_file", "read_document")


class OpsRunner(Protocol):
    """The API side of the Ops tools (api/ops_tools.py), so this layer does not import the API."""

    async def offers(self, agent_id: str) -> list[ToolGrant]:
        """The Ops tools when `agent_id` is its team's default agent and the turn has a person; none otherwise."""
        ...

    async def holds(self, agent_id: str) -> set[str]:
        """The Ops tools the agent itself holds, whoever the turn is for; asked by `held_with_no_person` alone."""
        ...

    async def run(self, tool: str, arguments: Json) -> ToolOutcome: ...


@dataclass(frozen=True)
class OpsTools:
    """The kernel's tool port with the Ops tools routed to their runner; every other tool goes to `inner`."""

    inner: ToolExecutor
    runner: OpsRunner
    names: frozenset[str]

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if tool not in self.names:
            return await self.inner.execute(tool, arguments, key=key, approval_token=approval_token)
        return await self.runner.run(tool, arguments)


class MemoryRunner(Protocol):
    """The API side of memory, so this layer does not import the API."""

    async def profile(self, agent_id: str) -> PromptFragment | None:
        """The turn's person's remembered facts and preferences as one fragment; None when there are none."""
        ...

    async def offers(self, agent_id: str) -> list[ToolGrant]:
        """The `search_memory` grant when the agent remembers and the turn has a person."""
        ...

    async def holds(self, agent_id: str) -> set[str]:
        """`search_memory` when the agent remembers, whoever the turn is for; asked by `held_with_no_person` alone."""
        ...

    async def run(self, arguments: Json) -> ToolOutcome: ...


@dataclass(frozen=True)
class MemoryTools:
    """The kernel's tool port with `search_memory` routed to the memory runner."""

    inner: ToolExecutor
    runner: MemoryRunner

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if tool != MEMORY_TOOL:
            return await self.inner.execute(tool, arguments, key=key, approval_token=approval_token)
        return await self.runner.run(arguments)


@dataclass(frozen=True)
class Asker:
    """The agent a turn runs as, read from the definition the turn runs: a draft under test, the version a widget
    pins, or the live one. Who it may ask is decided from this and never from the live catalogue, which holds only
    the published version and none for an agent never published."""

    agent_id: str
    version: int
    # The ids of the agents its `agent:<id>` grants name.
    grants: tuple[str, ...]

    @classmethod
    def of(cls, agent_id: str, version: int, tools: list[str]) -> Asker:
        return cls(agent_id, version, tuple(t.removeprefix("agent:") for t in tools if t.startswith("agent:")))


class AgentRunner(Protocol):
    """The API side of specialist agents as tools, so this layer does not import the API."""

    async def offers(self, asker: Asker, resuming: str | None = None) -> list[ToolGrant]:
        """`agent__<id>` grants for the agents `asker` may ask on this turn: its own `agent:<id>` grants, every
        specialist for its team's default agent on a turn with a person, and none its chain refuses. `resuming` is
        the key of the paused call a resumed turn goes on with: the agent that call already asked stays offered."""
        ...

    async def holds(self, asker: Asker) -> set[str]:
        """The agents `asker` itself may ask, by tool name, whoever the turn is for; asked by `held_with_no_person`
        alone."""
        ...

    async def run(
        self, *, asker: Asker, agent: str, arguments: Json, key: str, parent_thread_id: str, parent_run_id: str | None
    ) -> ToolOutcome:
        """Runs `agent`'s own turn on the question for the turn's person and returns its reply."""
        ...

    async def hand_targets(self, wanted: list[str]) -> list[str]:
        """The agents of `wanted` this turn may hand the conversation to: the checks an ask makes, with no chain."""
        ...

    async def stays_with(self, agent: str) -> bool:
        """Whether the conversation goes on with `agent`, which an earlier message was handed to."""
        ...


@dataclass(frozen=True)
class AgentTools:
    """The kernel's tool port with specialist calls routed to the runner; every other tool goes to `inner`."""

    inner: ToolExecutor
    runner: AgentRunner
    asker: Asker

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if not tool.startswith(AGENT_TOOL_PREFIX):
            return await self.inner.execute(tool, arguments, key=key, approval_token=approval_token)
        configurable = get_config().get("configurable") or {}
        return await self.runner.run(
            asker=self.asker,
            agent=tool.removeprefix(AGENT_TOOL_PREFIX),
            arguments=arguments,
            key=key,
            parent_thread_id=str(configurable["thread_id"]),
            parent_run_id=configurable.get("run_id"),
        )


async def ports_with_workflows(
    deps: GraphDeps, granted: list[str], *, agent_id: str | None = None, version: int = 0, resuming: str | None = None
) -> tuple[KernelPorts, list[ToolGrant]]:
    """The ports and extra grants for an agent turn: workflow tools for its granted, published workflows, and the
    specialists the person may ask. `granted` and `version` are those of the definition the turn runs, so a draft
    under test is offered what the draft grants."""
    ports, offers = deps.ports, list[ToolGrant]()
    if deps.reply_tools is not None:
        ports = replace(ports, tools=deps.reply_tools)
    if deps.workflows is not None and (
        found := await deps.workflows.offers([g for g in granted if g.startswith("workflow:")])
    ):
        ports, offers = replace(ports, tools=WorkflowTools(ports.tools, deps.workflows)), found
    asker = Asker.of(agent_id, version, granted) if agent_id else None
    if deps.agents is not None and asker is not None and (specialists := await deps.agents.offers(asker, resuming)):
        ports, offers = replace(ports, tools=AgentTools(ports.tools, deps.agents, asker)), [*offers, *specialists]
    if deps.memory is not None and agent_id and (search := await deps.memory.offers(agent_id)):
        ports, offers = replace(ports, tools=MemoryTools(ports.tools, deps.memory)), [*offers, *search]
    if deps.ops is not None and agent_id and (reads := await deps.ops.offers(agent_id)):
        names = frozenset(g.name for g in reads)
        ports, offers = replace(ports, tools=OpsTools(ports.tools, deps.ops, names)), [*offers, *reads]
    return ports, offers


async def held_with_no_person(deps: GraphDeps, granted: list[str], *, agent_id: str, version: int) -> set[str]:
    """The tools of `ports_with_workflows` that the agent itself holds now, by name, on a turn that has no person, such
    as one that goes on after a review: by the checks of an offer, less those on the person. Empty on a turn with one,
    whose offers already say it all, asked here once for every `holds`. It answers what the agent may still be told, so
    none of them is offered or run."""
    held = set[str]()
    if TURN_PERSON.get() is not None:
        return held
    if deps.workflows is not None:
        held |= await deps.workflows.holds([g for g in granted if g.startswith("workflow:")])
    if deps.agents is not None:
        held |= await deps.agents.holds(Asker.of(agent_id, version, granted))
    if deps.memory is not None:
        held |= await deps.memory.holds(agent_id)
    if deps.ops is not None:
        held |= await deps.ops.holds(agent_id)
    return held


class AppsRunner(Protocol):
    """The API side of the apps line (api/apps_line.py), so this layer does not import the API."""

    async def fragment(self, agent_id: str) -> PromptFragment | None:
        """Which apps are on for the turn's team and whether its person is signed in to each; None when the agent is
        not the team's default or there is no person."""
        ...

    async def skill_needs(self, agent_id: str) -> dict[str, str]:
        """Each pinned skill's app and its state, by skill id ("needs Salesforce: you are not signed in"), for the
        skills whose tools belong to an app; read with the same apps as the line."""
        ...


async def with_apps(deps: GraphDeps, settings: AgentSettings, agent_id: str) -> AgentSettings:
    """The turn's settings with the apps line after the agent's own instructions, as a volatile fragment, and each
    skill's index line saying which app it needs and that app's state."""
    if deps.apps is None or (fragment := await deps.apps.fragment(agent_id)) is None:
        return settings
    needs = await deps.apps.skill_needs(agent_id)
    skills = [
        replace(s, use_when=f"{s.use_when} ({n})") if (n := needs.get(s.skill_id)) else s for s in settings.skills
    ]
    return replace(settings, instructions=[*settings.instructions, fragment], skills=skills)


async def with_memory(deps: GraphDeps, settings: AgentSettings, agent_id: str) -> AgentSettings:
    """The turn's settings with the person's remembered profile after the agent's own instructions."""
    if deps.memory is None or (fragment := await deps.memory.profile(agent_id)) is None:
        return settings
    return replace(settings, instructions=[*settings.instructions, fragment])


class FileReader(Protocol):
    async def read_file(self, file_id: str) -> str: ...


def reply_call(email: Mapping[str, object], draft: str, review_id: str) -> dict[str, Any]:
    """The send_reply call a review approves. The human node puts it in the interrupt and the send node makes exactly
    this call, so the approval token, bound to its input, matches what runs."""
    return {
        "tool": "send_reply",
        "input": {"to": email["sender"], "subject": f"Re: {email['subject']}", "body": draft},
        "step": f"{review_id}:reply",
    }


def approval_token(decision: Mapping[str, JsonValue] | None) -> str | None:
    """The review service's token from an approved decision; it rides in the checkpointed decision, so a resume in a
    new process still has it. Returned as stored: the gateway, not this read, refuses a token that is not one."""
    d = decision or {}
    return cast("str | None", d.get("approval_token")) if d.get("decision") == "approved" else None


def emit(event: str, node: str, data: Any = None) -> None:
    """Puts one event on the run's stream (LangGraph `custom` mode); a no-op outside a streamed run."""
    try:
        writer = get_stream_writer()
    except RuntimeError:
        return
    writer({"event": event, "node": node, "data": data})


async def kernel_turn(
    node: str,
    req: TurnRequest,
    ports: KernelPorts,
    meter: Meter | None = None,
    alias: str = "-",
    *,
    unchanged: Callable[[], Awaitable[bool]] | None = None,
    changed: Callable[[], Awaitable[bool]] | None = None,
    gone: Callable[[], Awaitable[bool]] | None = None,
) -> TurnResult:
    """Runs one kernel turn, streaming its text and tool events from this node, once its budget is not spent (E12).
    A turn that was not told the date is told it in UTC. `unchanged`, given when the person chose a part of a
    document, answers after the reply whether that document is as it was, and `gone` whether the part is no longer
    in it."""
    if req.today is None:
        req = replace(req, today=today())
    return await metered(meter, lambda: _kernel_turn(node, req, ports, unchanged=unchanged, changed=changed, gone=gone))


def _call_data(c: ToolCallRecord) -> Json:
    """The whole call as plain data, so a reader of the event log can show it without the kernel's types."""
    return {
        "id": c.tool_call_id,
        "tool": c.tool,
        "server": c.server,
        "access": c.access,
        "input": c.input,
        "output": c.output,
        "status": c.status,
        "durationMs": c.duration_ms,
        "view": c.view,
        **({"cached": True} if c.cached else {}),
        **({"signedIn": c.signed_in} if c.signed_in else {}),
        **({"writesDocument": True} if c.writes_beside else {}),
    }


def _may_still_save(calls: Sequence[ToolCallRecord]) -> bool:
    """Whether a document may still change after the turn: a write of one that was sent and never answered, or a
    helper or a workflow, which can write one, that was not answered, did not end well or goes on."""
    others = (AGENT_TOOL_PREFIX, WORKFLOW_TOOL_PREFIX)
    return any(
        (c.unanswered and c.writes_beside)
        or (c.tool.startswith(others) and (c.unanswered or c.status != "ok" or bool(c.not_ended)))
        for c in calls
    )


async def _kernel_turn(
    node: str,
    req: TurnRequest,
    ports: KernelPorts,
    *,
    unchanged: Callable[[], Awaitable[bool]] | None,
    changed: Callable[[], Awaitable[bool]] | None,
    gone: Callable[[], Awaitable[bool]] | None,
) -> TurnResult:
    def tell(ev: ToolInputAvailable | ToolOutput) -> None:
        emit("tool_start" if isinstance(ev, ToolInputAvailable) else "tool_end", node, _call_data(ev.call))

    result: TurnResult | None = None
    ports = replace(ports, told=tell)
    async for ev in run_turn(req, ports):
        match ev:
            case StatusChanged(phase=phase):
                emit("status", node, phase)
            case TextDelta(delta=delta):
                emit("text", node, delta)
            case TextReplaced(text=text):
                emit("text_replaced", node, text)
            case ToolInputAvailable() | ToolOutput():
                tell(ev)
            case CitationsReady(citations=refs):
                emit(
                    "citation",
                    node,
                    [
                        {
                            "n": r.n,
                            "documentId": r.passage.document_id,
                            "title": r.passage.title,
                            "section": r.passage.section,
                            "version": r.passage.version,
                            **({"page": r.passage.page} if r.passage.page else {}),
                            **({"pieceNumber": r.passage.piece_number} if r.passage.piece_number else {}),
                            # An attached file opens in Files; every other passage is a knowledge item.
                            **({"fileId": r.passage.document_id} if r.passage.kb_id == ATTACHMENT_KB else {}),
                            **({"verified": True} if r.passage.verified else {}),
                            **({"reviewOverdue": True} if r.passage.review_overdue else {}),
                            "snippet": r.passage.text[:CITED_CHARS],
                        }
                        for r in refs
                    ],
                )
            case SkillLoaded(skill_id=sid, version=v, name=name, matched=matched, part=part, how=how, inputs=inputs):
                # The run journal's record of each load (spec 11 5.3.7), with the part and how it entered the reply.
                extra = {k: x for k, x in (("part", part), ("how", how), ("inputs", inputs)) if x}
                emit("skill_loaded", node, {"skillId": sid, "version": v, "name": name, "matched": matched, **extra})
            case SkillRunChanged(run=run):
                emit("skill_run", node, run.model_dump(mode="json", by_alias=True))
            case ModeChanged(mode=mode, reason=reason, fixed=fixed, at_step=at_step):
                # The run trace's mode steps are read back from these (api/run_trace.py).
                emit("mode", node, {"mode": mode, "reason": reason, "fixed": fixed, "atStep": at_step})
            case PlanChanged(plan=plan, revision=revision):
                emit("plan", node, {"title": plan["title"], "steps": plan["steps"], "revision": revision})
            case TurnFinished(result=r):
                result = r
                # The record the next reply goes on from, whichever way the turn ended; an ended skill is kept too.
                carried = req.carried_run is not None or req.resume is not None
                if r.run is not None and (carried or r.run != SkillRunState()):
                    emit("skill_run", node, r.run.model_dump(mode="json", by_alias=True))
                # The audit record of what a guardrail kept from the person (withheld, never shown) or took back
                # after it streamed (retracted, what they saw before the replacement); the conversation shows neither.
                for kind, text in (("withheld", r.withheld), ("retracted", r.retracted)):
                    if text:
                        emit(
                            f"guardrail_{kind}",
                            node,
                            {"guardrail": r.guardrail, "stopReason": r.stop_reason, "text": text},
                        )
                # Not said of a reply that waits for a review, or that a change may still land after.
                settled = r.status != "interrupted" and not _may_still_save(r.tool_calls)
                saved = changed is not None and await changed()
                # A part this reply removed itself is a change it made, so nothing is lost to it.
                wrote = saved or any(c.writes_beside and c.status == "ok" for c in r.tool_calls)
                lost = gone is not None and settled and not wrote and await gone()
                said = lost or (unchanged is not None and settled and await unchanged())
                event = turn_event(r, loop=req.loop.kind, version=req.settings.version, document_unchanged=said)
                if lost:
                    event["documentUnchangedReason"] = CHOSEN_PART_GONE
                elif said and any(_refused_outside(c) for c in r.tool_calls):
                    event["documentUnchangedReason"] = OUTSIDE_CHOICE
                if saved:
                    event["documentChanged"] = True
                emit("turn", node, event)
                asked = req.search_text or req.user_turn
                # A question whose search did not finish is not yet one the bases cannot answer.
                if r.no_answer and not r.search_unfinished and req.kb_ids and asked:
                    emit(WITHHELD, node, {"kbIds": list(req.kb_ids), "question": asked})
            case _:
                pass
    assert result is not None, "run_turn always ends with TurnFinished"
    u = result.usage
    report_usage(Usage(u.input_tokens, u.output_tokens, max(u.requests, 1)))
    return result


def _refused_outside(c: ToolCallRecord) -> bool:
    """Whether this call was an edit refused for reaching outside the chosen part."""
    output = cast("object", c.output)
    return isinstance(output, dict) and cast(Json, output).get("code") == OUTSIDE_CHOICE


def turn_event(r: TurnResult, *, loop: str, version: int | None, document_unchanged: bool = False) -> Json:
    """The `turn` event a finished turn is journalled as; the run trace reads it back (api/run_trace.py)."""
    return {
        "model": r.model_name,
        "status": r.status,
        # Why the turn ended (TurnResult.stop_reason); the run trace shows it.
        "stopReason": r.stop_reason,
        "noAnswer": r.no_answer,
        "documentUnchanged": document_unchanged,
        "error": r.error,
        "errorCode": r.error_code,
        # Which guardrails this turn checked and which the builder switched off.
        "guardrails": cast(JsonValue, {"checked": r.guardrails_checked, "off": r.guardrails_off}),
        "modes": [{"mode": m.mode, "reason": m.reason, "fixed": m.fixed} for m in r.modes],
        # The loop, version and spend the run trace's header and model step show.
        "loop": loop,
        "agentVersion": version,
        "usage": {
            "calls": r.usage.requests,
            "inputTokens": r.usage.input_tokens,
            "outputTokens": r.usage.output_tokens,
        },
        # Beside `usage`, whose fields a version without this count reads with a model that refuses any other. Left
        # out when no call of the turn reported the count: 0 would say none was read from a cache.
        **({"cachedInputTokens": n} if (n := r.usage.cached_input_tokens) is not None else {}),
        **({"barMet": r.bar_met} if r.bar_met is not None else {}),
        # The discovery cap a call reached; the turn may still have answered, so the stop reason alone does not say.
        **({"discoveryCapReached": r.discovery_cap_reached} if r.discovery_cap_reached is not None else {}),
        # The streamed text is replaced by the checked one when a guardrail rewrote the answer.
        **({"guardrail": cast(JsonValue, r.guardrail), "text": r.text} if r.guardrail else {}),
    }


class PendingApproval(TypedDict):
    """A paused kernel turn as the approval nodes checkpoint it (`pending` in a graph's state): the interrupt, the call
    it holds, the loop library's history base64-encoded, and the skills and plan the resumed turn goes on with."""

    interrupt_id: str
    needed: str
    tool_call_id: str
    key: str
    action_id: str
    tool: str
    server: str
    access: Access
    input: Json
    input_hash: str
    history: str
    loaded_skills: list[LoadedSkill]
    plan: Plan | None
    # The running-skill record at the pause and the tools held for the rest of that reply; absent on a pause stored
    # before skills had steps.
    run: NotRequired[Json | None]
    held: NotRequired[dict[str, list[str]]]
    # A helper agent's pause the turn waits on (Interrupt.nested); absent for the turn's own call.
    nested: NotRequired[Json]
    # What the turn's person may not use (Interrupt.withheld); absent on a pause stored without it.
    withheld: NotRequired[list[str]]


def pending_approval(i: Interrupt) -> PendingApproval:
    """An Interrupt as plain data the checkpointer can store."""
    p = i.pending_call
    out: PendingApproval = {
        "interrupt_id": i.interrupt_id,
        "needed": i.needed,
        "tool_call_id": p.tool_call_id,
        "key": p.key,
        "action_id": p.action_id,
        "tool": p.tool,
        "server": p.server,
        "access": p.access,
        "input": p.input,
        "input_hash": p.input_hash,
        "history": base64.b64encode(i.history).decode(),
        "loaded_skills": i.loaded_skills,
        "plan": i.plan,
        "run": i.run.model_dump(mode="json", by_alias=True) if i.run is not None else None,
        "held": {k: [*v] for k, v in i.held.items()},
        "withheld": [*i.withheld],
    }
    if i.nested:
        out["nested"] = i.nested
    return out


def interrupt_to_state(i: Interrupt) -> Json:
    """`pending_approval` as a graph state's `pending` key holds it: every value, the skills and plan included, is
    JSON."""
    return cast(Json, pending_approval(i))


def interrupt_from_state(d: Json) -> Interrupt:
    """The Interrupt a checkpointed `pending` holds. Unchecked: a key it lacks raises KeyError, as the turn it resumes
    wrote every one."""
    v = cast(PendingApproval, d)
    call = PendingCall(
        tool_call_id=v["tool_call_id"],
        key=v["key"],
        action_id=v["action_id"],
        tool=v["tool"],
        server=v["server"],
        access=v["access"],
        input=v["input"],
        input_hash=v["input_hash"],
    )
    return Interrupt(
        v["interrupt_id"],
        "approval",
        v["needed"],
        call,
        base64.b64decode(v["history"]),
        list(v.get("loaded_skills") or []),
        v.get("plan"),
        SkillRunState.model_validate(run) if (run := v.get("run")) else None,
        {k: [*held] for k, held in (v.get("held") or {}).items()},
        v.get("nested"),
        [*(v.get("withheld") or [])],
    )
