# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
# langgraph.graph ships without complete type information (no stubs; StateGraph.add_node is partially Unknown).
"""An agent as a graph (one runtime): the kernel turn, a human approval when a gated tool stops it, and the resumed
turn. Split into nodes because LangGraph re-runs a node from its start on resume; only the approval node, which does
no work before interrupt(), runs twice."""

from __future__ import annotations

import operator
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from typing import Annotated, Any, Final, Literal, NamedTuple, NotRequired, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.config import get_config
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from ops_agent_kernel.ports import ToolExecutor
from ops_agent_kernel.types import (
    AgentSettings,
    AttachedFile,
    EarlierRun,
    Passage,
    PastCall,
    Resume,
    Skill,
    SkillInput,
    ToolGrant,
    TranscriptMessage,
    TurnRequest,
    TurnResult,
)
from ops_agents.activities.attachments import ATTACHMENT_KB
from ops_agents.activities.catalog import AgentDefinition
from ops_agents.activities.gateway import LIVE, TEST, acting_as, current_run_context
from ops_agents.activities.overrides import limits_for
from ops_agents.activities.tool_directory import CatalogTools, OperationRef
from ops_agents.activities.tools import fill
from ops_agents.domain.accounts import chosen_accounts
from ops_contracts.chat import EffectiveSettings
from ops_contracts.skill_run import AGENT_TOOL_PREFIX, SkillProgram, SkillRunState
from ops_service_kit.http import Json, JsonList, JsonValue

from .chat_items import chat_items, data_block, left_as_it_was, open_revision, part_gone, saved_in
from .common import (
    GraphDeps,
    PendingApproval,
    agent_grants,
    approval_token,
    emit,
    in_turn_time,
    interrupt_from_state,
    interrupt_to_state,
    item_id,
    kernel_turn,
    needs_step_up,
    open_beside,
    part_limit,
    ports_with_workflows,
    today,
    turn_time,
    with_apps,
    with_memory,
)
from .handovers import Handovers, HandoverTools, run_with_handovers
from .handovers import grants as handover_grants
from .metering import STEP_KEY, turn_ids
from .part_chosen import ask_again
from .which_one import which_one

# How many earlier lines of reads a turn is given, newest kept.
EARLIER_READS = 8


def _earlier(source: Sequence[Mapping[str, JsonValue]]) -> tuple[list[Json], list[str]]:
    """The skills the last reply loaded and the reads of the last two replies, for a follow-up to build on. A skill
    with steps that started is not among them: the running-skill record carries it (`_carried_run`)."""
    replies = [m for m in source if m.get("role") == "assistant"]
    carried = list(cast(list[Json], replies[-1].get("skills") or [])) if replies else []
    reads = [str(r) for m in replies[-2:] for r in cast(JsonList, m.get("reads") or [])]
    return [c for c in carried if c.get("how") != "started"], reads[-EARLIER_READS:]


def _said(source: Sequence[Json], tools: Sequence[ToolGrant]) -> list[TranscriptMessage]:
    """The conversation as the model reads it. A reply's document calls are shown only to an agent that still holds
    the tool: a provider refuses a call of a tool the request does not offer."""
    held = {t.name for t in tools if t.opens_beside}
    return [
        TranscriptMessage(
            "user" if m["role"] == "user" else "assistant",
            str(m["content"]),
            tuple(
                PastCall(str(c["name"]), cast(Json, c["input"]), c["output"])
                for c in cast(list[Json], m.get("edits") or [])
                if c["name"] in held
            ),
        )
        for m in source
    ]


def _carried_run(source: Sequence[Mapping[str, JsonValue]]) -> SkillRunState | None:
    """The running-skill record of the newest reply that has one, so a reply that failed before it could write its
    own does not hide where the skill is."""
    for m in reversed(source):
        if m.get("role") == "assistant" and m.get("skillRun"):
            return SkillRunState.model_validate(m["skillRun"])
    return None


async def _chat_runs(deps: GraphDeps, since: object, plan: object) -> list[EarlierRun]:
    """The conversation's workflow runs as the turn takes them up (`WorkflowRunner.of_chat`): those not ended, those
    that ended since `since`, and those the open `plan`'s steps name. The runs remember their conversation on their
    own rows, so nothing a reply stored is needed to find them."""
    if deps.workflows is None:
        return []
    thread_id = str((get_config().get("configurable") or {}).get("thread_id") or "")
    steps = cast(JsonList, cast(Json, plan).get("steps") or []) if isinstance(plan, dict) else []
    named = [str(i) for s in steps if isinstance(s, dict) for i in cast(JsonList, s.get("runs") or [])]
    return await deps.workflows.of_chat(thread_id, since=str(since) if since else None, ids=named)


async def _withheld(deps: GraphDeps, a: AgentDefinition) -> list[str]:
    """What the agent holds that the turn's person may not use, a sentence each (`WorkflowRunner.withheld`)."""
    granted = [g for g in a.tools if g.startswith("workflow:")]
    return await deps.workflows.withheld(granted) if deps.workflows is not None and granted else []


def _sent_before(source: Sequence[Mapping[str, JsonValue]]) -> JsonValue:
    """When the message before this one was sent."""
    return next((m.get("at") for m in reversed(source) if m.get("role") == "user"), None)


def _with_turn_skills(settings: AgentSettings, turn: Json | None) -> AgentSettings:
    """The agent's settings with the chat's own skills first; a picked or carried part replaces the same pinned entry,
    which has no inputs filled."""
    if not turn:
        return settings
    extra: list[Skill] = []
    for d in cast(list[Json], turn.get("skills") or []):
        fields: dict[str, Any] = {
            **d,
            "guardrails": tuple(cast(list[str], d.get("guardrails") or [])),
            # State is JSON: the steps and the inputs come back as the kernel's own types.
            "program": SkillProgram.model_validate(d["program"]) if d.get("program") else None,
            "inputs": tuple(
                SkillInput(str(i["name"]), bool(i.get("required"))) for i in cast(list[Json], d.get("inputs") or [])
            ),
        }
        extra.append(Skill(**fields))
    keys = {(s.skill_id, s.part) for s in extra}
    kept = [s for s in settings.skills if (s.skill_id, s.part) not in keys]
    return replace(settings, skills=[*extra, *kept])


def turn_environment(state: Mapping[str, Any]) -> str:
    """The kind of run a turn's tool calls are made in: its thread's (api/run_kind.py), else live. An agent tried
    without a thread is a test."""
    if state.get("test_agent") is not None:
        return TEST
    return current_run_context().environment or LIVE


class AgentState(TypedDict):
    # Absent on a published agent's own graph, which is built for one agent.
    agent_id: NotRequired[str]
    # A deployment's pinned version; absent serves the live version.
    agent_version: NotRequired[int | None]
    # A test thread's agent: the newest version, draft included, as the chat route built it for this message.
    # Kept on the run, so the resume after an approval serves the same definition, whatever is live by then.
    test_agent: NotRequired[Json | None]
    message: str
    kb_ids: NotRequired[list[str]]
    messages: Annotated[list[dict[str, str]], operator.add]
    pending: NotRequired[Json | None]
    decision: NotRequired[Json | None]
    reply: NotRequired[str]
    # Why the last reply ended (the kernel's stop reason): an agent that asked this one reads a reply cut at the
    # budget as `budget_reached`, never as an answer (api/agent_calls.py).
    stop: NotRequired[str]
    tool_results: Annotated[list[Json], operator.add]
    # Set by a chat run: the transcript to answer from (earlier turns minus superseded ones) and who asked, which
    # the approval carries so the reviewer's requester check can refuse the asker.
    # Each assistant entry may carry the skills that turn loaded (`skills`), lines for what it read (`reads`) and
    # the documents it wrote (`edits`).
    history: NotRequired[list[Json] | None]
    requested_by: NotRequired[str | None]
    # Set by a chat run only: the person in the conversation, who the agent may ask a question (kernel ask.py). A
    # helper's run, a schedule or a workflow step has none, so it is offered no question tool.
    asker: NotRequired[str | None]
    # The person's time zone, and when the message was sent (ISO). The time is kept so a failed reply run
    # again on a later day repeats the same model calls, which are then not paid for twice; the turn after an
    # approval may come days later and is told the day it runs on.
    time_zone: NotRequired[str | None]
    sent_at: NotRequired[str]
    # The id of the document open beside the chat when the message was sent.
    open_document: NotRequired[str | None]
    # The part of it the message is about (common.chosen_part).
    chosen_part: NotRequired[Json | None]
    # Documents a "which one?" question offered and the person did not take.
    not_documents: NotRequired[list[str] | None]
    # Set on a helper's run only: the limit of the reply that asked it (common.part_limit), kept for its pauses.
    part_limit: NotRequired[Json | None]
    # Kept when a part was chosen: the open document's revision when the message was sent, for a reply that goes on
    # after an approval, as a run of its own.
    open_revision: NotRequired[int | None]
    # The ids of the documents the chat is about, the first it met first.
    chat_documents: NotRequired[list[str]]
    # The apps the person answered "Allow for this chat" for (module id, else server name): kept by the thread's
    # checkpoint. A turn's own tool list does not pause for them; the tools service still decides each call.
    writes_allowed: NotRequired[list[str]]
    # Writes "Allow for this chat" was answered for on a repeated approval; the gateway still judges each call.
    tools_allowed: NotRequired[list[str]]
    # Set by a chat run: the settings the override resolver allowed for this turn, and the raw overrides it
    # resolved them from, kept on the run as they were sent.
    settings: NotRequired[Json | None]
    thread_overrides: NotRequired[Json | None]
    overrides: NotRequired[Json | None]
    # Passages of the files attached in this thread, capped by the chat route; searched before the knowledge bases.
    attached_passages: NotRequired[list[Json] | None]
    # Every file attached in this thread, {fileId, name, unread?}: named to the model whether or not it was read.
    attached_files: NotRequired[list[Json] | None]
    # Set by a chat run (api/skills.py skill_turn): kernel skills beyond the pins (team skills the agent may use, a
    # picked part filled with its inputs, carried picks) and the skills this reply carries or was picked.
    skill_turn: NotRequired[Json | None]
    # Set by a chat run: the turn its message is. The agent step keeps here the turn it ran in, or None, so a resume
    # after an approval, a run of its own, writes as the turn that asked.
    chat_turn: NotRequired[str | None]
    # Set by a chat run: the person's message its reply answers, the same one when the reply is regenerated or
    # retried. Kept by the agent step as chat_turn is.
    asked_message: NotRequired[str | None]
    # The documents the turn started so far (gateway.RunContext.starts), kept so a resume counts on from there.
    letter_starts: NotRequired[dict[str, list[str]]]
    # The agent a hand-over left the conversation with (swarm kind), and each agent's own history, so the agent handed
    # to answers from what it was told, and the first agent's history is intact when the conversation comes back.
    active_agent: NotRequired[str | None]
    loop_states: NotRequired[dict[str, list[Json]]]


class ChatTurn(NamedTuple):
    """The chat turn a step's calls belong to, the message it answers and the documents started in it."""

    turn: str | None
    message: str | None
    starts: dict[str, list[str]]

    def kept(self) -> Json:
        """The turn as the state keeps it for a resume."""
        starts = cast(JsonValue, {act: list(keys) for act, keys in self.starts.items()})
        return {"chat_turn": self.turn, "asked_message": self.message, "letter_starts": starts}


# The fields the server sets for one turn. A thread keeps every field it was given, so a turn that has none of one
# writes it empty: what an earlier turn left never answers a later message.
OF_ONE_TURN: Final = (
    "agent_version",
    "test_agent",
    "history",
    "requested_by",
    "asker",
    "settings",
    "thread_overrides",
    "overrides",
    "attached_passages",
    "attached_files",
    "skill_turn",
    "open_document",
    "chosen_part",
    "not_documents",
    "part_limit",
)


def new_turn(given: Json) -> Json:
    """`given`, a new turn's input, with every field of one turn it does not set written empty."""
    return {**dict.fromkeys(OF_ONE_TURN), **given}


def build(
    deps: GraphDeps, checkpointer: BaseCheckpointSaver[Any] | None, *, agent_id: str | None = None
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """`agent_id` fixes the agent, for the graph a publish registers as `agent:<id>`; without it the input names one."""

    def agent_of(state: AgentState, *, in_flight: bool = False):
        """The agent for a turn. A new turn needs it live; finishing one (the resume after an approval) may use the
        definition it started on even if the agent was paused since."""
        if (snapshot := state.get("test_agent")) is not None:
            return AgentDefinition.model_validate(snapshot)
        aid = state.get("active_agent") or agent_id or state.get("agent_id")
        # The pin is the first agent's version; an agent handed to serves its live version.
        pinned = state.get("agent_version") if aid == (agent_id or state.get("agent_id")) else None
        # A pinned version serves a new turn only while the agent is live: a pause stops widget turns too.
        live = in_flight or (aid is not None and deps.catalog.agent(aid) is not None)
        if aid and pinned is not None and live and (at := deps.catalog.agent_at(aid, pinned)) is not None:
            return at
        agent = (deps.catalog.agent_in_flight(aid) if in_flight else deps.catalog.agent(aid)) if aid else None
        if agent is None:
            raise ValueError(f"Agent {aid} is not live, so it takes no new turns.")
        return agent

    async def held(state: AgentState) -> None:
        """A run naming its agent in its input (the shared wrapper) serves only an agent of the run's tenant; the
        `agent:<id>` graph's agent was checked when its thread was made."""
        if agent_id is not None or state.get("test_agent") is not None or deps.held_agents is None:
            return
        aid = state.get("agent_id")
        if aid and aid not in await deps.held_agents.tenant_owners({aid}):
            raise ValueError(f"Agent {aid} is not live, so it takes no new turns.")

    async def within_reach(state: AgentState) -> AgentState:
        """The state without the agent an earlier message was handed to, when the conversation does not go on with it
        (`stays_with`): the thread's own agent answers, as it did before the hand-over."""
        active = state.get("active_agent")
        if not active or active == (agent_id or state.get("agent_id")) or deps.agents is None:
            return state
        # One that is not live is refused by agent_of, which says so.
        if deps.catalog.agent(active) is None or await deps.agents.stays_with(active):
            return state
        return cast(AgentState, {**state, "active_agent": None})

    async def agent(state: AgentState) -> Json:
        await held(state)
        state = await within_reach(state)
        a = agent_of(state)
        history = state.get("history")
        source = cast(list[Json], history if history is not None else state["messages"])
        # An agent handed to on an earlier message answers from its own history, not the conversation's.
        if (active := state.get("active_agent")) and active != (agent_id or state.get("agent_id")):
            source = (state.get("loop_states") or {}).get(active) or []
        loop, turn = a.loop_settings(), turn_of(state)
        states = {k: list(v) for k, v in (state.get("loop_states") or {}).items()}
        # The open document's revision as the reply's first turn read it (one_turn).
        sent_at_revision: list[int | None] = []
        if loop.kind != "swarm" or not a.handoffs:
            result = await one_turn(state, a, state["message"], source, None, chat=turn, seen=sent_at_revision)
            pair: list[Json] = [
                {"role": "user", "content": state["message"]},
                {"role": "assistant", "content": result.text},
            ]
            out: Json = {
                "messages": cast(JsonValue, pair),
                "pending": interrupt_to_state(result.interrupt) if result.interrupt else None,
                "reply": result.text,
                "stop": result.stop_reason,
                "open_revision": next(iter(sent_at_revision), None),
                **turn.kept(),
                # The agent this turn ran on, for the resume after an approval and for the next message.
                "active_agent": state.get("active_agent"),
            }
            if states:
                # A conversation that was handed over keeps each agent's own history, this agent's included.
                states[a.id] = [*states.get(a.id, []), *pair]
                out["loop_states"] = cast(JsonValue, states)
            return out

        async def handed(aid: str, said: str, h: Handovers) -> TurnResult:
            who = a if aid == a.id else deps.catalog.agent(aid)
            if who is None:
                raise ValueError(f"Agent {aid} is not live, so it takes no new turns.")
            own = source if aid == a.id else states.get(aid) or []
            r = await one_turn(state, who, said, own, h, chat=turn, seen=sent_at_revision)
            states[aid] = [
                *states.get(aid, []),
                {"role": "user", "content": said},
                {"role": "assistant", "content": r.text},
            ]
            # A turn that asked for a hand-over and then paused keeps the conversation, so no frame goes out for it.
            if h.asked is not None and r.status == "completed":
                to = deps.catalog.agent(h.asked[0])
                emit(
                    "handoff",
                    "agent",
                    {"to": h.asked[0], "toName": to.name if to else h.asked[0], "message": h.asked[1]},
                )
            return r

        turns = await run_with_handovers(a.id, state["message"], handed, Handovers(loop.max_handoffs))
        last, result = turns[-1]
        text = "\n\n".join(r.text for _, r in turns if r.text)
        return {
            "messages": [{"role": "user", "content": state["message"]}, {"role": "assistant", "content": text}],
            "pending": interrupt_to_state(result.interrupt) if result.interrupt else None,
            "reply": text,
            "stop": result.stop_reason,
            "open_revision": next(iter(sent_at_revision), None),
            **turn.kept(),
            "active_agent": last,
            "loop_states": cast(JsonValue, states),
        }

    async def one_turn(
        state: AgentState,
        a: AgentDefinition,
        message: str,
        source: list[Json],
        h: Handovers | None,
        *,
        chat: ChatTurn,
        seen: list[int | None],
    ) -> TurnResult:
        """One agent's turn on `message`, answering from `source`; with `h`, it may hand the conversation over. Its
        calls belong to `chat`."""
        ports, offers = await ports_with_workflows(deps, list(a.tools), agent_id=a.id, version=a.version)
        if h is not None:
            # Only agents the turn's caller may chat with, as for an ask; with no runner there is no one to check.
            wanted = [i for i in a.handoffs if i != a.id]
            allowed = await deps.agents.hand_targets(wanted) if deps.agents is not None else []
            targets = {t.id: t.name for i in allowed if (t := deps.catalog.agent(i)) is not None}
            ports = replace(ports, tools=HandoverTools(ports.tools, h, a.id, frozenset(targets)))
            offers = [*offers, *handover_grants(targets)]
        carried, reads = _earlier(source)
        if (turn := state.get("skill_turn")) is not None:
            carried = list(cast(list[Json], turn.get("carried") or []))
        replies = [m for m in source if m.get("role") == "assistant"]
        open_plan = cast(Json | None, replies[-1].get("plan")) if replies else None
        effective = _effective(state)
        grants = _kb_grants(a, deps.model_alias, effective)
        chosen = _kb_choice(state, a.id, agent_id)
        attached = [
            Passage(
                cast(str, p["documentId"]),
                cast(str, p["title"]),
                cast(str, p["section"]),
                "attached",
                cast(str, p["text"]),
                ATTACHMENT_KB,
                cast("int | None", p.get("page")),
            )
            for p in state.get("attached_passages") or []
        ]
        ids = turn_ids("agent")
        at = turn_time(state.get("sent_at"))
        tools = [*await asked(state, _switched_on(await agent_grants(deps, a), effective)), *offers]
        req = TurnRequest(
            run_id=ids[0],
            turn_id=ids[1],
            settings=_with_turn_skills(
                await with_apps(
                    deps,
                    await with_memory(deps, deps.catalog.settings_for(a, deps.model_alias, effective), a.id),
                    a.id,
                ),
                state.get("skill_turn"),
            ),
            loop=a.loop_settings(),
            asker=state.get("asker") or None,
            tools=tools,
            transcript=_said(source, tools),
            carried_skills=carried,
            earlier_reads=reads,
            carried_plan=open_plan,
            carried_run=_carried_run(source),
            handed_to=a.id if h is not None and h.count else None,
            earlier_runs=await _chat_runs(deps, _sent_before(source), open_plan),
            withheld=await _withheld(deps, a),
            user_turn=message,
            kb_ids=_granted(chosen, grants),
            all_team_knowledge=a.all_team_knowledge,
            attached=attached,
            attachments=[
                AttachedFile(str(f["fileId"]), str(f["name"]), cast("str | None", f.get("unread")))
                for f in state.get("attached_files") or []
            ],
            knowledge_withdrawn=bool(chosen.get("kb_ids")) and not _granted(chosen, grants) and not attached,
            # A conversation that named knowledge bases, or attached a file, asked for knowledge; one that named none
            # gets the agent's passages when they match, and finding none is not a no-answer.
            knowledge_asked=bool(chosen.get("kb_ids")) or bool(attached),
            today=today(state.get("time_zone"), at),
            now_line=open_beside(state.get("open_document"), state.get("chosen_part")),
            check_reply=ask_again if state.get("chosen_part") else None,
        )
        # The agent is the actor of every call its turn makes, in the gateway's log, on the accounts it and the chat
        # chose.
        with (
            acting_as(
                f"agent:{a.id}",
                turn_environment(state),
                turn_accounts(a, state),
                chat.turn,
                message=chat.message,
                starts=chat.starts,
                only=_limit(state),
            ),
            in_turn_time(state.get("time_zone"), at),
        ):
            # Read as the person, by the agent's own tool, so it is told of nothing it could not read itself.
            items = await chat_items(
                ports.tools,
                req.tools,
                state.get("chat_documents"),
                state.get("open_document"),
                state.get("chosen_part"),
            )
            unchanged = None
            if state.get("chosen_part"):
                if not seen:
                    seen.append(open_revision(items))
                unchanged = partial(left_as_it_was, ports.tools, req.tools, state.get("open_document"), seen[0])
            gone = _gone(ports.tools, req.tools, state)
            req = replace(req, data=data_block(items), question=which_one(ports.tools, req.tools, items))
            return await kernel_turn(
                "agent",
                req,
                ports,
                deps.meter,
                deps.model_alias,
                unchanged=unchanged,
                gone=gone,
                changed=_changed(deps, req.tools, chat.turn),
            )

    async def operations() -> list[OperationRef]:
        return await (deps.tools or CatalogTools(deps.catalog)).operations()

    async def allowed_now(state: AgentState, decision: Json | None) -> list[str]:
        """The app the decision being resumed answered "Allow for this chat" for; none for any other answer."""
        d = decision or {}
        if d.get("decision") != "approved" or not d.get("for_chat"):
            return []
        tool = (state.get("pending") or {}).get("tool")
        return [app_of(o) for o in await operations() if o.name == tool][:1]

    async def asked(state: AgentState, grants: list[ToolGrant], allowed: list[str] | None = None) -> list[ToolGrant]:
        """The grants with each write its app asks the person about made to pause (ask_first)."""
        catalog = await operations()
        kept = state.get("tools_allowed") or []
        apps = [app_of(o) for o in catalog if o.name in kept]
        return ask_first(
            grants,
            catalog,
            person=state.get("requested_by"),
            live=turn_environment(state) == LIVE,
            allowed=[*(state.get("writes_allowed") or []), *apps, *(allowed or [])],
        )

    async def approval(state: AgentState) -> Json:
        # The paused turn as the agent step checkpointed it (common.pending_approval); a key it lacks raises, as before.
        p = cast(PendingApproval, state.get("pending") or {})
        op = next((o for o in await operations() if o.name == p["tool"]), None)
        # The person in the chat answers this one themselves (Allow, Deny, Allow for this chat): their app asks before
        # changes and no reviewer's approval holds the write.
        asks = bool(state.get("requested_by")) and asks_person(op, live=turn_environment(state) == LIVE)
        definition = deps.catalog.tool(p["tool"])
        tpl = definition.approval if definition else None
        values = {k: str(v) for k, v in p["input"].items()}
        decision = interrupt(
            {
                "kind": "approval",
                "review_id": f"REV-{p['action_id'][:6].upper()}",
                "tool": p["tool"],
                "action": fill(tpl.action, values) if tpl else p["needed"],
                "input": p["input"],
                "input_hash": p["input_hash"],
                "step_up": await needs_step_up(deps, p["tool"]),
                "reviewers": tpl.reviewers if tpl else None,
                "call": {"tool": p["tool"], "input": p["input"], "step": p["key"]},
                "server": p["server"],
                "access": p["access"],
                "action_id": p["action_id"],
                "needed": p["needed"],
                # A helper's pause this turn waits on: the decision is the helper's ({threadId, interruptId}).
                **({"nested": nested} if (nested := p.get("nested")) else {}),
                **({"requested_by": asker} if (asker := state.get("requested_by")) else {}),
                **({"ask_first": True, "app": app_of(op)} if asks and op is not None else {}),
                # The role whose holders approve this write; nobody else, and never the asker.
                **({"reviewer_role": op.reviewer_role} if op is not None and not asks and op.reviewer_role else {}),
            }
        )
        return {"decision": decision}

    async def resume(state: AgentState) -> Json:
        await held(state)
        a = agent_of(state, in_flight=True)
        key = cast("str | None", (state.get("pending") or {}).get("key"))
        ports, offers = await ports_with_workflows(deps, list(a.tools), agent_id=a.id, version=a.version, resuming=key)
        d = state.get("decision") or {}
        approved = d.get("decision") == "approved"
        now = await allowed_now(state, d)
        effective = _effective(state)
        resume_ids = turn_ids("resume")
        at = turn_time()
        req = TurnRequest(
            run_id=resume_ids[0],
            turn_id=resume_ids[1],
            settings=_with_turn_skills(
                await with_apps(
                    deps,
                    await with_memory(deps, deps.catalog.settings_for(a, deps.model_alias, effective), a.id),
                    a.id,
                ),
                state.get("skill_turn"),
            ),
            loop=a.loop_settings(),
            asker=state.get("asker") or None,
            tools=[*await asked(state, _switched_on(await agent_grants(deps, a), effective), now), *offers],
            # The same bases as the turn it resumes, so a search after the approval keeps to them.
            kb_ids=_granted(_kb_choice(state, a.id, agent_id), _kb_grants(a, deps.model_alias, effective)),
            all_team_knowledge=a.all_team_knowledge,
            resume=Resume(
                interrupt=interrupt_from_state(state.get("pending") or {}),
                decision="approved" if approved else "rejected",
                reason=cast("str | None", d.get("reason")),
                # The review service's signed token when there is one. Without a gateway the local executor only needs
                # to see that a decision was made, which the fallback marker says.
                approval_token=(approval_token(d) or f"approval:{d.get('step_up_token') or 'policy'}")
                if approved
                else None,
            ),
            # Since the reply that paused was sent: a run that ended while it waited is read here.
            earlier_runs=await _chat_runs(
                deps, state.get("sent_at"), interrupt_from_state(state.get("pending") or {}).plan
            ),
            today=today(state.get("time_zone"), at),
            now_line=open_beside(state.get("open_document"), state.get("chosen_part")),
        )
        kept = {act: list(keys) for act, keys in (state.get("letter_starts") or {}).items()}
        chat = ChatTurn(state.get("chat_turn"), state.get("asked_message"), kept)
        with (
            acting_as(
                f"agent:{a.id}",
                turn_environment(state),
                turn_accounts(a, state),
                chat.turn,
                message=chat.message,
                starts=chat.starts,
                only=_limit(state),
            ),
            in_turn_time(state.get("time_zone"), at),
        ):
            unchanged = None
            if state.get("chosen_part"):
                unchanged = partial(
                    left_as_it_was, ports.tools, req.tools, state.get("open_document"), state.get("open_revision")
                )
            gone = _gone(ports.tools, req.tools, state)
            result = await kernel_turn(
                "resume",
                req,
                ports,
                deps.meter,
                deps.model_alias,
                unchanged=unchanged,
                gone=gone,
                changed=_changed(deps, req.tools, chat.turn),
            )
        out: Json = {
            "messages": [{"role": "assistant", "content": result.text}],
            "pending": interrupt_to_state(result.interrupt) if result.interrupt else None,
            "decision": None,
            "writes_allowed": [*(state.get("writes_allowed") or []), *now],
            "reply": result.text,
            "stop": result.stop_reason,
            "tool_results": [{"tool": c.tool, "status": c.status, "output": c.output} for c in result.tool_calls],
            **chat.kept(),
        }
        return out | _resumed_states(state, a.id, result.text)

    def after_turn(state: AgentState) -> Literal["approval", "__end__"]:
        return "approval" if state.get("pending") else "__end__"

    g = StateGraph(AgentState)
    g.add_node("agent", agent)
    g.add_node("approval", approval)
    g.add_node("resume", resume)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", after_turn, ["approval", END])
    g.add_edge("approval", "resume")
    g.add_conditional_edges("resume", after_turn, ["approval", END])
    return g.compile(checkpointer=checkpointer, name=f"agent:{agent_id}" if agent_id else "agent_wrapper")


def _gone(tools: ToolExecutor, grants: Sequence[ToolGrant], state: AgentState) -> Callable[[], Awaitable[bool]] | None:
    """Asks whether the chosen part is still in the open document, for a message that chose one."""
    chosen, document = state.get("chosen_part"), item_id(state.get("open_document"))
    return partial(part_gone, tools, grants, document, chosen) if chosen and document else None


def _changed(deps: GraphDeps, tools: Sequence[ToolGrant], turn: str | None) -> Callable[[], Awaitable[bool]] | None:
    """Asks whether the reply `turn` saved a document, for an agent that holds a document tool or a helper."""
    held = any(t.read_anew or t.name.startswith(AGENT_TOOL_PREFIX) for t in tools)
    if deps.written is None or not turn or not held:
        return None
    return partial(saved_in, deps.written, turn)


def turn_of(state: AgentState) -> ChatTurn:
    """The chat turn an agent step runs in: the one its chat run's input names, while that turn is the one running.
    The state keeps an earlier turn's id, and a workflow's step runs under its own key, so neither is taken for this
    run's. A turn's own step starts with no documents, so a try at it again counts them from the first. A helper
    agent's step has the turn of the chat that asked it, and its record of documents."""
    named = state.get("chat_turn")
    if named is not None and named == STEP_KEY.get():
        return ChatTurn(named, state.get("asked_message"), {})
    ctx = current_run_context()
    return ChatTurn(ctx.turn, ctx.message, ctx.starts)


def turn_accounts(agent: AgentDefinition, state: AgentState) -> dict[str, str]:
    """The account each app's calls use in a turn: the chat's pick (its thread's `accounts`) over the agent's own."""
    chosen = cast(dict[str, str], (state.get("thread_overrides") or {}).get("accounts") or {})
    return chosen_accounts(agent=agent.accounts, chat=chosen)


def app_of(op: OperationRef) -> str:
    """The app an "Allow for this chat" answer covers: the operation's module, else its server's name."""
    return op.module_id or op.module_name


def _limit(state: AgentState) -> Json | None:
    """What this turn's edits are held to: the asking reply's limit for a helper, else its own message's."""
    return state.get("part_limit") or part_limit(
        state.get("open_document"), state.get("chosen_part"), state.get("not_documents")
    )


def asks_person(op: OperationRef | None, *, live: bool) -> bool:
    """Whether a write's wait is the person in chat's to answer first (Allow / Deny / Allow for this chat): the tool
    waits (`requiresApproval`), the team, app or tool chose "ask the person" over a reviewer, and it does not land on a
    test account (a test turn on an app that has one). An operation with no tools-service row (`module_id` None, the
    agents' own catalogue) has no team setting that chose the person, so its wait goes to a reviewer."""
    return bool(
        op
        and op.access not in ("read", "workflow")
        and op.requires_approval
        and op.module_id is not None
        and op.answer == "person"
        and (live or not op.test_account)
    )


def ask_first(
    grants: list[ToolGrant], ops: list[OperationRef], *, person: str | None, live: bool, allowed: list[str]
) -> list[ToolGrant]:
    """The turn's grants with the waits the person in chat does not need to answer lifted: an app they allowed for
    this chat, and a test turn on an app with a test account. Every other wait stays as the tool declares it, so the
    kernel stops before it and the chat draws the card. A turn with nobody in it (a workflow's or a schedule's agent)
    keeps its grants as they are."""
    if not person:
        return grants
    by_name = {o.name: o for o in ops}
    return [
        replace(g, requires_approval=False)
        if g.requires_approval
        and (op := by_name.get(g.name)) is not None
        and op.access not in ("read", "workflow")
        and (app_of(op) in allowed or (not live and op.test_account))
        else g
        for g in grants
    ]


def _effective(state: AgentState) -> EffectiveSettings | None:
    raw = state.get("settings")
    return EffectiveSettings.model_validate(raw) if raw else None


def _switched_on(grants: list[ToolGrant], effective: EffectiveSettings | None) -> list[ToolGrant]:
    """The agent's grants less the ones the person switched off; nothing is ever added here."""
    off = set(effective.tools_off) if effective else set[str]()
    return [g for g in grants if g.name not in off]


def _kb_grants(agent: AgentDefinition, runtime_alias: str, effective: EffectiveSettings | None) -> list[str]:
    """The bases a turn may search. Knowledge chosen through overrides may be any base the agent's limits allow; the
    bases picked when the thread started, or none, are cut to the agent's defaults as they are now."""
    chosen = effective is not None and effective.sources.get("knowledgeBaseIds") in ("thread", "turn")
    return list(limits_for(agent, runtime_alias).allowed_knowledge_base_ids) if chosen else list(agent.default_kb_ids)


def _resumed_states(state: AgentState, aid: str, text: str) -> Json:
    """A conversation that was handed over keeps each agent's own history: the paused agent's reply there, cut at the
    pause, ends with what it answered once resumed, so its next message reads the whole answer."""
    states = {k: list(v) for k, v in (state.get("loop_states") or {}).items()}
    own = states.get(aid)
    if not own or own[-1].get("role") != "assistant":
        return {}
    said = "\n\n".join(t for t in (str(own[-1].get("content") or ""), text) if t)
    own[-1] = {"role": "assistant", "content": said}
    return {"loop_states": cast(JsonValue, states)}


def _kb_choice(state: AgentState, aid: str, fixed: str | None) -> AgentState:
    """The state whose knowledge choice an agent's turn reads: the thread's, which its own agent made. An agent the
    conversation was handed to never made that choice, so its turn searches the knowledge it holds itself."""
    if aid == (fixed or state.get("agent_id")) or "kb_ids" not in state:
        return state
    return cast(AgentState, {k: v for k, v in state.items() if k != "kb_ids"})


def _granted(state: AgentState, grants: list[str]) -> list[str]:
    """The knowledge bases this turn searches: the thread's choice cut to the agent's grants as they are now, since
    kb-service searches whatever ids it is sent. A thread whose every choice was taken away searches none, never all
    of the agent's; a run that names none searches all the agent holds."""
    if "kb_ids" not in state:
        return list(grants)
    return [k for k in state["kb_ids"] if k in grants]
