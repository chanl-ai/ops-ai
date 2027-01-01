"""Specialist agents as tools: the team's default agent asks another agent by calling `agent__<id>`, and that
agent answers with its own turn: its knowledge, tools, guardrails and approvals, for the same person.

Who may be asked is decided per turn, for the turn's verified caller (`TURN_PERSON`: a person, or the service
identity a run was started under): the agents the caller holds chat.run on, among the agent's own `agent:<id>` grants
and, for the team's default agent, every specialist. The asking agent's grants and version are those of the definition
the turn runs (`graphs.common.Asker`), so a draft under test asks what the draft grants; the agents asked are live.
A turn with no person follows the rule every such turn does (`child_runs.refused_with_no_person`): a scheduled run
acts as its agent and asks the agents of its own team, a chat turn resumed after a decision asks no one, and the
thread's event log says which grants were withheld.

Each call carries a chain record (`ops_contracts.chain.ChainRecord`), kept on the specialist's thread: who the chain
runs for, the thread it started on, the agents on it and how deep it may go. The record decides who may be asked next,
for the offer and for the call: never an agent already on the path, never past its depth (one today, so a specialist
asks no one). A specialist
has no budget of its own: its model calls name the budget of the thread the chain started on, which the model gateway
admits each against (api/budgets.py). A specialist stopped at that budget returns what it has written, with no
closing call of its own, and the asking agent reads `budget_reached`.
"""

from __future__ import annotations

import hashlib
from typing import Any, cast

from langgraph.config import get_config

from ops_access import can
from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.types import ToolGrant
from ops_agents.activities.gateway import current_run_context, with_starts
from ops_agents.graphs.common import TURN_TIME, Asker
from ops_contracts.chain import ChainRecord, ChainRefusedError
from ops_contracts.skill_run import called_as
from ops_identity import Principal as Caller
from ops_service_kit import narrow
from ops_service_kit.errors import Forbidden, NotFound
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.ids import new_id, now_iso

from ..activities.catalog import AgentDefinition
from ..domain.turn_person import TURN_PERSON
from ..store.events import EventLog
from ..store.graphs import StoredThread
from ..store.reviews import ReviewStore
from ..store.team_defaults import TeamDefaults
from .agent_registry import registry
from .auth import caller_of
from .chat_threads import CHAT_GRAPH
from .child_runs import ChildRuns, lacks_only_a_person, refused_with_no_person, run_child, turn_email
from .deps import Runtime
from .run_kind import handed_on
from .runs import config, graph_store, pending, resolve

QUESTION_SCHEMA: Json = {
    "type": "object",
    "properties": {"question": {"type": "string", "description": "The whole question, with what the person said"}},
    "required": ["question"],
}

# What the asking agent reads when the budget its chain shares is spent.
BUDGET_REACHED: Json = {
    "status": "budget_reached",
    "code": "chain_budget_reached",
    "error": "The budget this conversation shares with the agents it asks is spent.",
}
# What it reads when the specialist's reply failed (TurnResult.stop_reason): it may have changed something by then.
NO_ANSWER: Json = {
    "status": "no_answer",
    "error": "The agent ended without an answer. A change may have been made: check before asking it again.",
}
# What it reads beside any ending when a person declined a call the specialist made.
DECLINED_THERE: Json = {
    "declined": "A person declined something this agent asked to do, so that was not done. Its answer may not say so. "
    "Ask for it again only if the person wants it."
}
FAILED = ("error", "deadline", "schema_error", "no_output", "guardrail_unavailable")


async def agent_team(rt: Runtime, agent_id: str) -> str | None:
    """The team that owns an agent of the caller's tenant; None for one with no team, which every team of that tenant
    may use. An id the caller's tenant does not hold is NotFound: the serving catalogue holds every tenant's agents."""
    owners = await registry(rt).tenant_owners({agent_id})
    if agent_id not in owners:
        raise NotFound(f"Agent {agent_id}")
    return owners[agent_id] or None


async def reply_team(rt: Runtime, meta: Json, team_id: str | None) -> str | None:
    """The team a reply in a conversation is asked for in: its agent's (`meta`), else the conversation's `team_id`."""
    agent_id = str(meta.get("agentId") or "")
    return (await agent_team(rt, agent_id) if agent_id else None) or team_id or None


def _reaches(thread: StoredThread, who: Caller | None, team: str | None, name: str) -> bool:
    """Whether the turn on `thread`, for caller `who` (None: no person), may reach an agent of `team` named `name`."""
    if who is None:
        return refused_with_no_person(thread, team, f"agent {name}") is None
    # An agent with no team is open to every person of the tenant; a service or a key holds only what its token
    # lists, so it is checked there too.
    if team or who.kind != "person":
        try:
            can(who, "chat", "run", team=team, what=name)
        except Forbidden:
            return False
    return True


class AgentCalls:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    async def offers(self, asker: Asker, resuming: str | None = None) -> list[ToolGrant]:
        try:
            configurable = get_config().get("configurable") or {}
        except RuntimeError:
            return []  # not inside a graph run, so there is no turn to offer specialists to
        thread_id = str(configurable.get("thread_id") or "")
        if TURN_PERSON.get() is None and thread_id:
            await self._log_withheld(asker, thread_id, configurable.get("run_id"))
        out = await self.offers_in(asker, thread_id)
        if resuming and (asked := await self._asked(resuming, thread_id)) is not None:
            # The resumed call reads the answer of the agent it already asked, whoever the resumed turn runs for.
            a = self.rt.catalog.agent(str(asked.meta_object().get("agentId") or ""))
            if a is not None and all(g.name != called_as("agent", a.id) for g in out):
                out.append(self._grant(a))
        return out

    async def _asked(self, key: str, parent_thread_id: str) -> StoredThread | None:
        """The helper thread the call with idempotency key `key` opened from `parent_thread_id`; None when it opened
        none. It was opened only after the call passed every check, so going on with it needs none again."""
        row = await graph_store(self.rt).thread_by_key(f"tool:{key}")
        return row if row is not None and row.parent_thread_id == parent_thread_id else None

    async def _declined(self, thread_id: str) -> bool:
        """Whether a person declined any call the specialist made on its thread, also when they approved a later one."""
        decisions = await ReviewStore(graph_store(self.rt).engine).decisions_of(thread_id)
        return any(d.decision == "rejected" for d in decisions.values())

    async def _log_withheld(self, asker: Asker, thread_id: str, run_id: object) -> None:
        """Records, on the turn's thread, the agent grants the rule for a turn with no person withheld, and why."""
        agent_id, granted = asker.agent_id, list(asker.grants)
        thread = await graph_store(self.rt).thread_row(thread_id) if granted else None
        if thread is None:
            return
        owners = await registry(self.rt).tenant_owners(set(granted))
        refused = {
            sid: why.code
            for sid in granted
            if sid in owners
            and (why := refused_with_no_person(thread, owners[sid] or None, f"agent {sid}")) is not None
        }
        if not refused:
            return
        await EventLog(graph_store(self.rt).engine).append(
            thread_id=thread_id,
            team_id=thread.team_id,
            run_id=str(run_id) if run_id else None,
            type_="agent_call_refused",
            # One thread gives one reason: its person is not known, or the agents are another team's.
            data={"agentId": agent_id, "withheld": list(refused), "code": next(iter(refused.values()))},
        )

    def _grant(self, a: Any) -> ToolGrant:
        return ToolGrant(
            name=called_as("agent", a.id),
            server="agents",
            description=f"Ask {a.name}, the {a.role}. It answers from its own knowledge and tools.",
            access="read",
            input_schema=QUESTION_SCHEMA,
        )

    def _chain(self, thread: StoredThread, asker: Asker, run_id: str | None = None) -> ChainRecord:
        """The chain the turn of `asker` on `thread` is on: the record written when its agent was asked, or, for a
        thread nobody asked, a chain that starts here on the version the turn runs."""
        meta = thread.meta_object()
        agent_id = asker.agent_id
        if not meta.get("calledBy"):
            person = TURN_PERSON.get()
            return ChainRecord.starting(
                agent_id=agent_id,
                version=asker.version,
                # Its person, the service identity it runs under or, with no person or for an API key, the
                # agent itself: a key's email is its creator's, whose rights the key does not hold.
                started_for=turn_email()
                or (
                    (person.email or caller_of(person).sub)
                    if person is not None and not person.is_key
                    else f"agent:{agent_id}"
                ),
                thread_id=thread.id,
                run_id=run_id,
            )
        if meta.get("chain"):
            return ChainRecord.model_validate(meta["chain"])
        # A specialist's thread opened before chains were recorded: one call deep, as deep as chains then went.
        return ChainRecord(
            started_for=str(meta.get("startedFor") or ""),
            root_thread_id=str(meta.get("parentThreadId") or thread.id),
            path=[f"{meta['calledBy']}@v0", f"{agent_id}@v0"],
            depth=1,
        )

    async def offers_in(self, asker: Asker, thread_id: str) -> list[ToolGrant]:
        """Specialists `asker` may ask on this turn: its `agent:<id>` grants, and every specialist when it is the
        team's default (never on an embedded page), less the ones its chain refuses (already on the path, or past
        its depth) and the ones the turn's caller may not chat with. A turn with no person follows
        `refused_with_no_person`."""
        thread = await graph_store(self.rt).thread_row(thread_id) if thread_id else None
        if thread is None:
            return []
        person = TURN_PERSON.get()
        who = caller_of(person) if person is not None else None
        # Every specialist is the default agent's to ask for a person only; with none, it asks its grants alone.
        found = await self._specialists(asker, thread, as_default=who is not None)
        return [self._grant(a) for a, team in found if _reaches(thread, who, team, a.name)]

    async def holds(self, asker: Asker) -> set[str]:
        thread = await self._turn_thread()
        if thread is None:
            return set()
        return {
            called_as("agent", a.id)
            for a, team in await self._specialists(asker, thread, as_default=True)
            if lacks_only_a_person(refused_with_no_person(thread, team, f"agent {a.name}"))
        }

    async def _specialists(
        self, asker: Asker, thread: StoredThread, *, as_default: bool
    ) -> list[tuple[AgentDefinition, str | None]]:
        """The live agents of the thread's tenant that `asker` may ask, each with the team that owns it, less the ones
        its chain refuses, whoever the turn runs for: its grants and, `as_default`, every specialist while it is its
        team's default (never on an embedded page)."""
        agent_id = asker.agent_id
        on = self._chain(thread, asker)
        out: list[tuple[AgentDefinition, str | None]] = []
        granted = list(dict.fromkeys(asker.grants))
        if (
            as_default
            and await TeamDefaults(self.rt.db).agent(thread.team_id) == agent_id
            and not await ChildRuns(self.rt).on_a_page(thread.id)
        ):
            granted = list(dict.fromkeys([*[a.id for a in self.rt.catalog.agents if a.id != agent_id], *granted]))
        # Only the agents of the thread's tenant: the catalogue holds every tenant's.
        owners = await registry(self.rt).tenant_owners({sid for sid in granted if sid != agent_id})
        for sid in granted:
            if sid == agent_id or sid not in owners:
                continue
            a = self.rt.catalog.agent(sid)
            if a is None:
                continue
            try:
                on.extended(a.id, a.version)
            except ChainRefusedError:
                continue
            out.append((a, owners[sid] or None))
        return out

    async def hand_targets(self, wanted: list[str]) -> list[str]:
        """The agents of `wanted` this turn may hand the conversation to: agents of the thread's tenant that the
        turn's caller may chat with, by the same check an ask makes. A hand-over is no call, so no chain applies."""
        thread = await self._turn_thread()
        if thread is None or not wanted:
            return []
        person = TURN_PERSON.get()
        who = caller_of(person) if person is not None else None
        owners = await registry(self.rt).tenant_owners(set(wanted))
        return [
            sid
            for sid in wanted
            if sid in owners
            and (a := self.rt.catalog.agent(sid)) is not None
            and _reaches(thread, who, owners[sid] or None, a.name)
        ]

    async def stays_with(self, agent: str) -> bool:
        """Whether the conversation goes on with `agent`, which an earlier message was handed to: the turn's caller may
        chat with it. A chat turn whose person is not known here (a spent budget continued, a reply another process
        took over) finishes a message that passed this check, so it stays; the person's next message asks again."""
        if TURN_PERSON.get() is None:
            thread = await self._turn_thread()
            if thread is not None and thread.meta_object().get("chat"):
                return True
        return bool(await self.hand_targets([agent]))

    async def _turn_thread(self) -> StoredThread | None:
        """The thread of the running turn, None outside a graph run."""
        try:
            configurable = get_config().get("configurable") or {}
        except RuntimeError:
            return None
        thread_id = str(configurable.get("thread_id") or "")
        return await graph_store(self.rt).thread_row(thread_id) if thread_id else None

    async def run(
        self, *, asker: Asker, agent: str, arguments: Json, key: str, parent_thread_id: str, parent_run_id: str | None
    ) -> ToolOutcome:
        store = graph_store(self.rt)
        parent = await store.thread_row(parent_thread_id)
        assert parent is not None, "a tool runs inside its parent's run"
        parent_meta = parent.meta_object()
        caller = asker.agent_id
        callee = self.rt.catalog.agent(agent)
        on = self._chain(parent, asker, parent_run_id)
        asked = await self._asked(key, parent_thread_id)
        try:
            chain = on.extended(agent, callee.version if callee is not None else 0)
        except ChainRefusedError as e:
            return ToolOutcome(ok=False, output={"error": e.message, "code": e.code, "path": [*on.path]})
        # Checked again here, not only when offered: a model may name a tool it was never given. A call going on
        # after a pause reads the thread it opened, which passed this check then.
        offered = asked is not None and asked.meta_object().get("agentId") == agent
        if not offered and called_as("agent", agent) not in {
            g.name for g in await self.offers_in(asker, parent_thread_id)
        }:
            message = "That agent cannot be asked on this turn."
            return ToolOutcome(ok=False, output={"error": message, "code": "specialist_not_offered"})
        assert callee is not None, "offered above"
        # The helper's own team: who may open its steps is decided there (chat_threads.may_open_helper).
        team = (await registry(self.rt).tenant_owners({callee.id})).get(callee.id) or parent.team_id
        started_for = chain.started_for
        path: list[JsonValue] = [*chain.path]
        base: Json = {"agent": callee.id, "agentName": callee.name, "path": path}
        meta: Json = {
            "calledBy": caller,
            "calledByName": parent_meta.get("agentName"),
            "agentId": callee.id,
            "agentName": callee.name,
            "agentVersion": callee.version,
            "agentTeamId": team,
            "startedFor": started_for,
            "parentThreadId": parent_thread_id,
            "parentRunId": parent_run_id,
            # Kept on the thread, so a turn resumed after an approval is on the same chain.
            "chain": chain.wire(),
            **await handed_on(store, parent),
        }
        row, created = await store.open_thread(
            new_id("th"),
            CHAT_GRAPH,
            meta,
            parent.team_id,
            now_iso(),
            external_key=f"tool:{key}",
            parent_thread_id=parent_thread_id,
        )
        thread_id = row.id
        run_id = "run_" + hashlib.sha256(key.encode()).hexdigest()[:16]
        if created:
            graph_input: Json = {
                "agent_id": callee.id,
                "message": str(arguments.get("question") or ""),
                "history": [],
                # Who an approval's card names as the asker, the one its call acts for; a run with no person has
                # none to name.
                "requested_by": turn_email(),
                # The helper's edits are held to what the asking reply's are.
                "part_limit": current_run_context().only,
                # The helper is told the same day as the agent that asks it.
                **(TURN_TIME.get() or {}),
            }
            await run_child(self.rt, thread_id, graph_input, run_id=run_id)
        _, graph = await resolve(self.rt, thread_id)
        snap = await graph.aget_state(config(thread_id))
        values = narrow.an_object(snap.values or {}, "the specialist's values")
        # The helper's documents count in this turn, those it started after a pause of its own included, so the next
        # ask of the same helper starts another.
        kept = cast("dict[str, list[str]]", values.get("letter_starts") or {})
        with_starts(current_run_context().starts, kept)
        base = base | {"threadId": thread_id, "runId": run_id, "teamId": team}
        if waiting := pending(snap):
            # The helper waits on a person: the asking turn pauses on the same decision (the interrupt names the
            # helper's), and goes on once the helper has answered (hitl_facade carries the resume up).
            needed = str(narrow.an_object(waiting[0].get("payload") or {}, "the helper's pause").get("needed") or "")
            return ToolOutcome(
                ok=True,
                output=base | {"status": "waiting_review"},
                needs_review=f"{callee.name}: {needed}" if needed else callee.name,
                nested={"threadId": thread_id, "interruptId": str(waiting[0]["id"])},
            )
        declined = await self._declined(thread_id)
        if declined:
            base = base | DECLINED_THERE
        runs = await store.runs(thread_id)
        if runs and runs[-1].status == "error":
            return ToolOutcome(ok=False, output=base | {"status": "failed"})
        if values.get("stop") == "budget_reached":
            # The specialist's reply ended at the budget its chain shares: the asking agent reads what it had written
            # and answers from that.
            return ToolOutcome(ok=False, output=base | BUDGET_REACHED | {"answer": values.get("reply")})
        if values.get("stop") in FAILED:
            return ToolOutcome(ok=False, output=base | NO_ANSWER | {"written": values.get("reply")})
        # Not a success when something was declined: the step it was asked for is not done by its answer.
        answered = base | {"status": "answered", "answer": values.get("reply")}
        return ToolOutcome(ok=not declined, output=answered, declined=declined)
