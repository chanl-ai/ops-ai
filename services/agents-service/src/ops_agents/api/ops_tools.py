"""The Ops tools: the team's default agent finds the turn's person's cases, Human Tasks, runs and the workflows
they may start, and answers with cards the console draws from the record itself.

Every tool reads through the facade its route uses, as the turn's person (`TURN_PERSON`), and asks the view cell its
record's page asks (`PAGE_OF`), when it is offered, when it is called and when a card is filled, so a person reads
here what they would see on the page and nothing else. A visitor of an embedded page is offered none. The person and
the team never come from a tool argument: the tools take none, and whatever else the model passes is dropped. Each
answer is `{"cards": [{type, id}], "summary"}`: references only, never a record's field values, so a card cannot be
misstated by the model. Nothing here writes; deciding a task and starting a run are the person's own presses on the
card.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import TYPE_CHECKING, TypedDict, cast

from fastapi.responses import JSONResponse
from langgraph.config import get_config

from ops_access import can
from ops_access.platform_events import POLICY_CHANGED, TEAM_CREATED, Handler
from ops_access.reads import require_view
from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.types import ToolGrant
from ops_contracts.chat import ToolCall
from ops_engine.compiler import LINK
from ops_engine.node_types import start_form
from ops_service_kit.errors import ApiError, Conflict, Forbidden
from ops_service_kit.http import Json, JsonList
from ops_service_kit.logging import get_logger
from ops_store import isolation

from ..activities.catalog import AgentDefinition
from ..activities.gateway import carded
from ..activities.tool_directory import DOCUMENT_TOOLS
from ..domain.turn_person import TURN_PERSON
from ..graphs.common import FILE_TOOLS, OPS_SERVER
from ..store.cases import CaseEventRecord, CaseNotFound, CaseRecord, CaseStore
from ..store.graphs import StoredThread
from ..store.publish_log import PLATFORM
from ..store.team_defaults import TeamDefaults
from ..store.tenancy import ASSISTANT_CATCH_UP, current_tenant
from . import hitl_facade
from .agent_registry import (
    SEED_FIELDS,
    go_live,
    live_agent,
    refuse_new_turns,
    registry,
    seed_agent_version,
    spec_from_seed,
)
from .auth import Principal, caller_of, reader_teams
from .child_runs import ChildRuns, engine_workflows
from .deps import Runtime
from .run_starts import REGISTRY
from .runs import graph_store

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .chat_threads import MessageDraft

log = get_logger("ops_agents.ops_tools")
# Every team's Ops Assistant id starts so; the start-up catch-up finds the teams by it.
ASSISTANT_PREFIX = "ag_ops_"

LIMIT = 5
# From this many matching cases, find_cases answers with one table instead of a card each: a list reads as rows, and a
# stack of large cards pushes the answer off screen.
TABLE_FROM = 3
# Who the registry records as having made a team's Ops Assistant: the platform.
SYSTEM = PLATFORM
# The built-in read tools tools-service provisions in every team (its BUILT_IN apps): the assistant is granted
# them like any other tool, through the team's tool gateway.
BUILT_IN_READS = ("search_knowledge", *FILE_TOOLS)
# The Workspace built-in app's tools (tools-service seed.WORKSPACE_TOOLS), granted the same way, so a new team can
# build and manage its workspace from chat: each runs as the person asking, with only their own rights.
WORKSPACE_TOOLS = ("draft_agent", "invite_people")
# The team's Ops Assistant, the team default agents-service provisions: built-in tools, fixed instructions.
# `version` rises with any change here; a team's assistant nobody changed takes it at the next start or first chat.
# The core names no app, team, record type or scenario (tests/unit/test_ops_assistant_prompt.py): what a team can reach
# comes to each turn as data, its apps and the skills their plugins ship, never as a rule written here.
ASSISTANT_FRAGMENTS: dict[str, str] = {
    "identity": "You are the team's assistant in Ops AI. You work for the person you are talking with, as them: you "
    "read only what they may see and change only what they may change. A draft you make is not live until it is "
    "published; a change that takes effect at once waits for the person's yes on a card.",
    "act-first": "Act before asking: look things up with the tools you have, with sensible defaults (the person's own, "
    "open, recent) instead of asking which. Make independent reads together in one step. Before using an app, "
    "load the listed skill whose description fits the ask. Ask one short question only before a change, when "
    "nothing you can reach holds the answer, or when two readings would lead to different work, and ask for "
    "one thing at a time, giving its likely answers as followUps with present. Never ask for a token, "
    "password or address, and never give command-line or API steps. If an app you need is off or not "
    "installed, say so in one line and who can help; when you need a sign-in a Sign in card appears: say in "
    "one line that you carry on once they sign in, never that they should ask again or choose a login; after it "
    'you go on with the same ask. On "again", repeat the last call with the same arguments.',
    "answer-style": "Answer like a colleague: the answer first, then up to four short points. Cite each fact from "
    "knowledge with its [n]. Call a record by a natural name, never its id or a tool's name. Say only what a tool "
    "result or passage holds; never invent records, buttons or apps, and never tell the person which control to "
    "press. When a call failed, say in plain words what happened and the next step. End on a full sentence.",
    "documents": "When the person asks for something to keep, send or present (a letter, a report, a memo, a plan), "
    "make it a document rather than a long reply, with headings, and a table or a chart where numbers "
    "are compared. Look with find_templates first and start from the one that fits. "
    "It opens beside the chat, so do not repeat its text: say in one or two lines what it holds and "
    "what is still open. To change it, read it as it is now and change only the parts asked for.",
    "plan": "When an ask needs a chain of lookups (a later one depends on an earlier result), two or more apps, or a "
    "change, keep a short checklist with plan, mark each step as you go in the same step as its reads, and answer once "
    "at the end; never plan one lookup, and do not stop to ask between steps.",
}


class Fragment(TypedDict):
    text: str


class AssistantSeed(TypedDict):
    """The declared Ops Assistant, as `AgentDefinition` reads a seed agent."""

    name: str
    role: str
    version: int
    instructions: list[Fragment]
    tools: list[str]
    default_kb_ids: list[str]
    all_team_knowledge: bool
    suggestions: list[str]
    max_tool_calls: int
    model_alias: str


OPS_ASSISTANT: AssistantSeed = {
    "name": "Ops Assistant",
    "role": "Answers from the apps and knowledge your team has, as you, and drafts changes for your approval",
    "version": 11,
    "instructions": [{"text": text} for text in ASSISTANT_FRAGMENTS.values()],
    "tools": [*BUILT_IN_READS, *DOCUMENT_TOOLS, "find_templates", "save_as_template", *WORKSPACE_TOOLS],
    "default_kb_ids": [],
    # It answers from every knowledge base of its team, as its role says.
    "all_team_knowledge": True,
    "suggestions": ["What needs me today?", "What can you reach?", "Start a workflow"],
    # Independent reads go together in one step, and the last step is kept for the answer (kernel max_steps).
    "max_tool_calls": 6,
    # Its own alias (models-service seeds it), so the assistant's model moves without moving every other agent's.
    "model_alias": "assistant",
}


def ops_assistant_id(tenant_id: str, team_id: str) -> str:
    """The id a team's Ops Assistant is made with: derived from the tenant and the team, so two tenants' teams of one
    id never share an agent (the registry's key is the id alone), within the 64-character id."""
    digest = hashlib.sha256(f"{tenant_id}\0{team_id}".encode()).hexdigest()[:24]
    return f"{ASSISTANT_PREFIX}{digest}"


def made_before_id(team_id: str) -> str:
    """The id an assistant made before ids took the tenant has, and keeps."""
    return f"{ASSISTANT_PREFIX}{team_id}"


async def assistant_id(rt: Runtime, team_id: str) -> str:
    """The team's Ops Assistant in the caller's tenant: the one it holds under either id with that team as owner, else
    the id a create uses."""
    made = ops_assistant_id(current_tenant(), team_id)
    owners = await registry(rt).tenant_owners({made_before_id(team_id), made})
    return next((aid for aid in (made_before_id(team_id), made) if owners.get(aid) == team_id), made)


def _declared(rt: Runtime, aid: str) -> Json:
    return spec_from_seed(AgentDefinition.model_validate({**OPS_ASSISTANT, "id": aid}), rt.settings.model_alias)


async def follow_declared(rt: Runtime, aid: str) -> None:
    """Brings a team's Ops Assistant `aid` to the declared one (OPS_ASSISTANT) as a new version, when its published
    version is still the platform's; once a person has published a version the assistant is the team's and is left
    alone."""
    reg = registry(rt)
    row = await reg.row(aid)
    if row.published_version is None:
        return
    published = await reg.version(aid, int(row.published_version))
    if published.saved_by != SYSTEM:
        return
    # The caps and the model too: the published version is the platform's, so nothing a person chose is replaced.
    want = {k: v for k, v in _declared(rt, aid).items() if k in (*SEED_FIELDS, "guardrails", "model")}
    if all(published.spec.get(k) == v for k, v in want.items()):
        return

    async def change(s: Json) -> Json:
        return {**s, **want}

    await seed_agent_version(rt, aid, change, f"Ops Assistant {OPS_ASSISTANT['version']}", by=SYSTEM)


async def _serve_as_published(rt: Runtime, aid: str) -> None:
    """Serves the assistant's published version when it is not live yet; raises as `ensure_ops_assistant` says."""
    version = (await registry(rt).row(aid)).published_version
    spec = await registry(rt).published_spec(aid, version) if version is not None else None
    await refuse_new_turns(rt, aid)  # last, so nothing waits between reading that it is not paused and serving it
    if rt.catalog.agent(aid) is not None:
        return
    try:
        if version is None or spec is None:
            raise ValueError("no published version")
        go_live(rt, aid, version, spec)
    except Exception as e:  # whatever its stored settings raise, the person is told what to do
        # The kind of error only: its text can quote the agent's settings.
        log.error(
            "published_agent_not_served", agent=aid, version=version, tenant=current_tenant(), error=type(e).__name__
        )
        raise Conflict(
            "This team's assistant cannot be started, so pick an agent; a team admin sets the default in General "
            "settings.",
            code="no_default_agent",
        ) from None


async def ensure_ops_assistant(rt: Runtime, team_id: str) -> AgentDefinition:
    """The team's Ops Assistant, made, published and set as the team's default on its first chat when the team has no
    default agent, as the declared one. Its id comes from the team, so two first chats at once make one:
    the second insert meets the first's row and serves it. One that was there already is served at its published
    version only. Setting the default is recorded like a team admin's (`TeamDefaults.set_agent`, `by`).

    Raises:
        Conflict: `agent_paused` when the assistant is paused, `no_default_agent` when its published version cannot be
            served.
    """
    aid = await assistant_id(rt, team_id)
    if (live := await live_agent(rt, aid)) is None:
        spec = _declared(rt, aid)
        if await registry(rt).create_if_absent(spec, by=SYSTEM, team_id=team_id, agent_id=aid):
            go_live(rt, aid, 1, spec)
        else:
            await follow_declared(rt, aid)
            await _serve_as_published(rt, aid)
        live = cast(AgentDefinition, rt.catalog.agent(aid))
    await TeamDefaults(rt.db).set_agent(team_id, aid, by=SYSTEM)
    return live


async def catch_up_assistants(rt: Runtime) -> int:
    """At start: every team whose default agent is its Ops Assistant gets the declared one, if nobody changed it; a
    failure in one tenant is logged and the rest go on. Returns how many teams were looked at."""
    seen = 0
    for tenant_id, team_id, agent_id in await TeamDefaults(rt.db).on_agents(ASSISTANT_PREFIX):
        if agent_id not in (made_before_id(team_id), ops_assistant_id(tenant_id, team_id)):
            continue
        seen += 1
        try:
            with isolation.tenant_wide(ASSISTANT_CATCH_UP, tenant_id=tenant_id):
                await follow_declared(rt, agent_id)
        except Exception as e:  # one tenant's failure must not stop the others, nor the service's start
            log.warning("ops_assistant_catch_up_failed", tenant=tenant_id, error=type(e).__name__)
    return seen


_TEXT: Json = {"type": "string", "maxLength": 200}
# The card for an app the team has off: offered only while the team has one (apps_line: installed, off).
REQUEST_APP = "request_app"
APP_OFF = "APP_OFF_FOR_TEAM"

TOOLS: dict[str, tuple[str, Json]] = {
    "find_cases": (
        "Find the team's cases by words in the subject or the customer's name, by status, or assigned to the person "
        "you are talking with. Answers with up to five cases, as cards or, from three, as one table.",
        {
            "type": "object",
            "properties": {
                "search": _TEXT,
                "status": {"type": "string", "enum": ["open", "waiting_on_customer", "resolved", "closed"]},
                "assignedToMe": {
                    "type": "boolean",
                    "description": "Only cases assigned to the person you are talking with",
                },
                "overdue": {"type": "boolean"},
            },
        },
    ),
    "get_case": (
        "Show one case as a card, by its id.",
        {"type": "object", "properties": {"caseId": _TEXT}, "required": ["caseId"]},
    ),
    "my_human_tasks": (
        "The Human Tasks waiting for the person you are talking with (mine), for their team (team), or past their "
        "deadline (overdue). Answers with up to five tasks as cards they can decide from.",
        {"type": "object", "properties": {"which": {"type": "string", "enum": ["mine", "team", "overdue"]}}},
    ),
    "get_human_task": (
        "Show one Human Task as a card, by its id.",
        {"type": "object", "properties": {"taskId": _TEXT}, "required": ["taskId"]},
    ),
    "list_startable_workflows": (
        "The workflows the person you are talking with may start by hand, by id and name.",
        {"type": "object", "properties": {}},
    ),
    "start_workflow_form": (
        "Show a workflow's start form as a card the person fills in and starts themselves, by the workflow's id.",
        {"type": "object", "properties": {"workflowId": _TEXT}, "required": ["workflowId"]},
    ),
    "get_run": (
        "Show one workflow run as a card with its steps, by its id.",
        {"type": "object", "properties": {"runId": _TEXT}, "required": ["runId"]},
    ),
    REQUEST_APP: (
        "When the ask needs an app the apps list says is installed but off for this team, call this with the app's "
        "name instead of answering that it is off: it shows the person a card to ask a team admin to turn it on. It "
        "reads nothing and changes nothing.",
        {"type": "object", "properties": {"app": _TEXT}, "required": ["app"]},
    ),
}

# The area whose view cell opens the page a tool reads (`reader_of` on its route), and the page behind each kind of
# card. request_app reads no record, so it has none.
PAGE_OF: dict[str, str] = {
    "find_cases": "cases",
    "get_case": "cases",
    "my_human_tasks": "reviews",
    "get_human_task": "reviews",
    "list_startable_workflows": "workflows",
    "start_workflow_form": "workflows",
    "get_run": "workflows",
}
PAGE_OF_CARD: dict[str, str] = {"case": "cases", "task": "reviews", "run": "workflows", "start": "workflows"}


def _opens(person: Principal, tool: str) -> bool:
    try:
        if area := PAGE_OF.get(tool):
            require_view(caller_of(person), area)
    except Forbidden:
        return False
    return True


def declared_args(tool: str, arguments: Json) -> Json:
    """Only the arguments the tool declares: a person, email or team the model adds is dropped here."""
    declared = cast(Json, TOOLS[tool][1].get("properties") or {})
    return {k: v for k, v in arguments.items() if k in declared}


def _answer(cards: list[dict[str, str]], summary: str) -> ToolOutcome:
    return ToolOutcome(True, {"cards": cards, "summary": summary})


def _brief(row: CaseRecord, events: list[CaseEventRecord]) -> str:
    """One case for the model to answer from: subject and status, customer, when it is due, and its notes in order, so
    a "prep me" names the client and the points the case holds instead of making them up."""
    notes = [str(e.detail.get("text")) for e in events if e.kind == "note" and e.detail.get("text")]
    parts = [f"{row.subject} ({row.status})"]
    if row.customer_name:
        parts.append(f"customer {row.customer_name}")
    if row.resolution_due_at:
        parts.append(f"due {row.resolution_due_at[:16].replace('T', ' ')}")
    parts.append("notes: " + " | ".join(notes) if notes else "no notes")
    return "; ".join(parts)


def _case_rows(rows: list[CaseRecord]) -> Json:
    """The cases as one table part: subject first, the id last, which the chat's table keeps behind its View menu."""
    data: JsonList = [
        {
            "subject": r.subject,
            "customer": r.customer_name or "",
            "status": r.status.replace("_", " "),
            "due": r.resolution_due_at[:10],
            "id": r.id,
        }
        for r in rows
    ]
    return {"type": "widget", "id": "", "shape": "rows", "data": data, "hint": {"title": "Cases"}}


def _refused(message: str) -> ToolOutcome:
    return ToolOutcome(False, {"error": message})


def _turn_thread_id() -> str:
    """The running turn's thread; empty outside a graph run, where there is no turn."""
    try:
        return str((get_config().get("configurable") or {}).get("thread_id") or "")
    except RuntimeError:
        return ""


class OpsReads:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    async def offers(self, agent_id: str) -> list[ToolGrant]:
        """The Ops tools when `agent_id` is its team's default agent (the Ops Assistant while the team has set none) and
        the turn has a person who is no visitor of an embedded page; none otherwise."""
        return await self.offers_in(agent_id, _turn_thread_id())

    async def holds(self, agent_id: str) -> set[str]:
        if await self._thread_of_default(agent_id, _turn_thread_id()) is None:
            return set()
        # Whether an app is off, so that it can be asked for, is read for a person only.
        return {name for name in TOOLS if name != REQUEST_APP}

    async def offers_in(self, agent_id: str, thread_id: str) -> list[ToolGrant]:
        """The Ops tools for `agent_id` on a turn of `thread_id`: those whose page the turn's person may open."""
        person = TURN_PERSON.get()
        if person is None:
            return []
        thread = await self._thread_of_default(agent_id, thread_id)
        if thread is None:
            return []
        off = await self._off_apps(thread.team_id)
        return [
            ToolGrant(name, OPS_SERVER, description, "read", schema)
            for name, (description, schema) in TOOLS.items()
            if (name != REQUEST_APP or off) and _opens(person, name)
        ]

    async def _thread_of_default(self, agent_id: str, thread_id: str) -> StoredThread | None:
        """The thread, when `agent_id` is its team's default agent and it is no chat on an embedded page."""
        thread = await graph_store(self.rt).thread_row(thread_id) if thread_id else None
        if thread is None or await TeamDefaults(self.rt.db).agent(thread.team_id) != agent_id:
            return None
        return None if await ChildRuns(self.rt).on_a_page(thread_id) else thread

    async def _off_apps(self, team: str) -> list[Json]:
        """The installed apps the team has off, as the apps line reads them for the turn's person; none when that list
        cannot be read, so the card is never offered for an app nobody can see."""
        person = TURN_PERSON.get()
        apps_line = self.rt.apps_line
        if person is None or not person.email or apps_line is None or self.rt.app_states is None:
            return []
        # An app card as tools-service lists it: its own JSON, read for the three keys the offer needs.
        cards: list[Json] = await apps_line.cards(team, person.email) or []
        return [
            c
            for c in cards
            # Off for the team (with or without an auth config yet): a team admin turns it on.
            if c.get("appGroup") == "needs_admin"
            and not cast(Json, c.get("plugin") or {}).get("teamOn")
            and c.get("name")
        ]

    async def run(self, tool: str, arguments: Json) -> ToolOutcome:
        person = TURN_PERSON.get()
        if person is None:
            return _refused("This conversation's person is not known to this turn; ask again.")
        if tool not in TOOLS:
            return _refused(f"There is no Ops tool named {tool}.")
        # Asked again here, not only when offered: a turn resumed after a wait runs with the rights held now.
        if not _opens(person, tool) or await ChildRuns(self.rt).on_a_page():
            return _refused(f"{tool} is not open to the person in this conversation.")
        args = declared_args(tool, arguments)
        required = cast(list[str], TOOLS[tool][1].get("required") or [])
        if missing := [k for k in required if not args.get(k)]:
            return _refused(f"{tool} needs {', '.join(missing)}.")
        try:
            return await getattr(self, f"_{tool}")(person, args)
        except ApiError as e:
            return _refused(str(e))

    async def _find_cases(self, person: Principal, args: Json) -> ToolOutcome:
        rows, total = await CaseStore(self.rt.db).list(
            [str(person.team_id)],
            # The model's arguments, passed on as they came: the store reads them as it always has.
            status=[cast(str, args["status"])] if args.get("status") else [],
            priority=[],
            assignee=(person.email or person.sub) if args.get("assignedToMe") else None,
            customer_id=None,
            overdue=bool(args.get("overdue")),
            search=cast(str | None, args.get("search")),
            page=1,
            size=LIMIT,
        )
        named = "; ".join(f"{r.subject} ({r.status})" for r in rows)
        summary = f"{total} case(s) match; showing {len(rows)}: {named}" if rows else "No case matches."
        if len(rows) == 1:
            # The one match is the case asked about: its brief saves a get_case call.
            events = await CaseStore(self.rt.db).events(rows[0].id)
            summary = f"1 case matches: {_brief(rows[0], events)}"
        if len(rows) >= TABLE_FROM:
            # The table is drawn in place of the cards, so the cases are shown once.
            return ToolOutcome(True, {"cards": [], "summary": summary}, {"part": _case_rows(rows)})
        return _answer([{"type": "case", "id": r.id} for r in rows], summary)

    async def _get_case(self, person: Principal, args: Json) -> ToolOutcome:
        case_id = str(args["caseId"])
        try:
            row = await CaseStore(self.rt.db).get(case_id, [str(person.team_id)])
        except CaseNotFound:
            return _refused(f"There is no case {case_id} in this team.")
        events = await CaseStore(self.rt.db).events(case_id)
        return _answer([{"type": "case", "id": case_id}], _brief(row, events))

    async def _my_human_tasks(self, person: Principal, args: Json) -> ToolOutcome:
        """`mine`: the open tasks assigned to the person; when none is, the open tasks they may decide. `team`: every
        open task of the team; `overdue`: those past their deadline. The answer states the counts Human Tasks shows
        (Assigned to me, All open), so what the agent says always agrees with that page."""
        which = str(args.get("which") or "mine")
        names = frozenset(n for n in (person.email, person.name) if n)
        view = {"mine": "open", "team": "open", "overdue": "overdue"}[which]
        rows = await hitl_facade.list_reviews(
            self.rt, view=view, filters={}, search=None, page_no=1, size=50, me=names, teams=reader_teams(person)
        )
        counts = rows["viewCounts"]
        data = cast(list[Json], rows["data"])
        mine, open_ = counts.get("mine", 0), counts.get("open", 0)
        if which == "mine":
            assigned = [r for r in data if r.get("assignee") in names]
            if assigned:
                data = assigned
                lead = f"{mine} assigned to you; {open_} open in your team."
            else:
                data = [r for r in data if await hitl_facade.can_decide(self.rt, person, str(r["id"]))]
                lead = f"Nothing is assigned to you; {open_} open in your team" + (
                    ", these you may decide." if data else "."
                )
        elif which == "team":
            lead = f"{open_} open in your team."
        else:
            lead = f"{counts.get('overdue', 0)} past their deadline."
        # As Human Tasks shows each one to the person: real values only where they may decide it.
        data = [cast(Json, hitl_facade.as_seen_by(person, r)) for r in data[:LIMIT]]
        cards = [{"type": "task", "id": str(r["id"])} for r in data]
        named = "; ".join(str(r.get("title") or r["id"]) for r in data)
        return _answer(cards, f"{lead} {named}".strip() if data else lead)

    async def _get_human_task(self, person: Principal, args: Json) -> ToolOutcome:
        task_id = str(args["taskId"])
        # review_for says whether they may decide it now, so the asker of an ask-first step reads what they answer.
        review = hitl_facade.as_seen_by(person, await hitl_facade.review_for(self.rt, person, task_id))
        return _answer([{"type": "task", "id": task_id}], str(review.get("title") or task_id))

    async def _startable(self, person: Principal) -> list[Json]:
        runner = ChildRuns(self.rt)
        out: list[Json] = []
        for row in await engine_workflows(self.rt):
            if start_form(cast(Json, row["definition"] or {}), REGISTRY) is None:
                continue  # started only by its source (a mailbox, a schedule), not by hand
            if await runner.refused_for_person(str(row["workflow_id"]), row.get("team_id")) is None:
                out.append(row)
        return out

    async def _list_startable_workflows(self, person: Principal, args: Json) -> ToolOutcome:
        rows = await self._startable(person)
        named = "; ".join(
            f"{r['workflow_id']} ({cast(Json, r['definition'] or {}).get('name') or r['workflow_id']})" for r in rows
        )
        return _answer(
            [], f"Workflows you may start: {named}" if rows else "There is no workflow you may start by hand."
        )

    async def _start_workflow_form(self, person: Principal, args: Json) -> ToolOutcome:
        workflow = str(args["workflowId"])
        if workflow not in {str(r["workflow_id"]) for r in await self._startable(person)}:
            return _refused(f"{workflow} is not a workflow you may start by hand.")
        return _answer([{"type": "start", "id": workflow}], f"The start form of {workflow}.")

    async def _request_app(self, person: Principal, args: Json) -> ToolOutcome:
        """The refusal a call on an app the team has off gets at the gateway, so chat draws the same card: the app, its
        id and the team, which the card's Ask an admin names."""
        asked = str(args["app"]).strip().lower()
        team = str(person.team_id)
        card = next((c for c in await self._off_apps(team) if str(c["name"]).lower() == asked), None)
        if card is None:
            return _refused(
                f"No app named {args['app']} is installed and off for this team; use its tools if it is on."
            )
        name = str(card["name"])
        error = {
            "code": APP_OFF,
            "message": f"{name} is off for this team; a team admin turns it on.",
            "details": {"app": name, "appId": str(card["id"]), "teamId": team},
        }
        return ToolOutcome(False, {"error": error}, for_model=carded({"error": error}))

    async def _get_run(self, person: Principal, args: Json) -> ToolOutcome:
        from .routers.engine import visible_run  # noqa: PLC0415 - the router imports this module's neighbours

        run_id = str(args["runId"])
        run = await visible_run(self.rt, run_id, person)
        return _answer([{"type": "run", "id": run_id}], f"Run {run_id} of {run.workflow_id}: {run.status}")


def _data(response: JSONResponse) -> Json:
    return cast(Json, json.loads(bytes(response.body))["data"])


async def _filled(rt: Runtime, me: Principal, card: Json) -> Json:
    """One card reference with its record's view as `me` reads it on the record's own page; `missing` when the record
    is gone or out of `me`'s reach, so the card says so and offers nothing."""
    from .routers import case_records, reviews  # noqa: PLC0415 - the routers import this module's neighbours
    from .routers import engine as engine_routes  # noqa: PLC0415

    kind, ref = str(card.get("type") or ""), str(card.get("id") or "")
    view: Json
    try:
        if area := PAGE_OF_CARD.get(kind):
            # The routes are called here as functions, so the view check their dependency makes is made here.
            require_view(caller_of(me), area)
        if kind == "case":
            view = _data(await case_records.get_case(rt=rt, me=me, case_id=ref))
        elif kind == "task":
            view = _data(await reviews.get_review(rt=rt, me=me, thread_id=ref))
        elif kind == "run":
            view = _data(await engine_routes.get_engine_run(rt=rt, me=me, run_id=ref))
            # A card is drawn into a conversation; the link that answers the step is read on the run's own page.
            held = cast(Json, view.get("waiting") or {})
            cast(Json, held.get("payload") or {}).pop(LINK, None)
        elif kind == "start":
            definition = await engine_routes.definition_view(rt, me, ref)
            can(caller_of(me), "workflows", "run", team=definition.get("teamId"), what=f"workflow {ref}")
            view = definition
        else:
            return {"type": kind, "id": ref, "missing": True}
    except ApiError as e:
        log.info("ops_card_missing", card=kind, ref=ref, status=e.status, reason=str(e))
        return {"type": kind, "id": ref, "missing": True}
    return {"type": kind, "id": ref, "view": view}


async def fill_cards(rt: Runtime, me: Principal, messages: Sequence[MessageDraft]) -> None:
    """Fills each Ops tool call's card references in place as `me`, the person reading the thread, so a card always
    draws its record's current state and only what the reader may see. Called on every thread read."""
    for message in messages:
        # A record drawn once in a reply is not drawn again when a later call there returns it too (find_cases, then
        # get_case on the same case).
        drawn: set[tuple[str, str]] = set()
        calls: list[ToolCall] = []
        for call in message.tool_calls or []:
            calls.append(call)
            raw: object = call.output
            if call.server != OPS_SERVER or not isinstance(raw, dict):
                continue
            output = cast(Json, raw)
            cards = output.get("cards")
            if not isinstance(cards, list):
                continue
            refs = [c for c in cards if isinstance(c, dict)]
            fresh = [c for c in refs if (str(c.get("type")), str(c.get("id"))) not in drawn]
            drawn |= {(str(c.get("type")), str(c.get("id"))) for c in fresh}
            filled = {**output, "cards": [await _filled(rt, me, c) for c in fresh]}
            calls[-1] = call.model_copy(update={"output": filled})
        if message.tool_calls:
            message.tool_calls = calls


def team_created_handlers(runtime: Callable[[], Runtime]) -> dict[str, Handler]:
    """A team platform-service just made gets its Ops Assistant as its default agent, unless the team
    already has a default (a repeat delivery after a team admin chose another), which is left as it is."""

    async def provision(_tenant: str, team_id: str, _payload: Json) -> int:
        rt = runtime()
        if await TeamDefaults(rt.db).agent(team_id) is not None:
            return 0
        await ensure_ops_assistant(rt, team_id)
        return 1

    async def policy_changed(tenant: str, team_id: str, _payload: Json) -> int:
        # The tool list kept for the team carries each write's answer; drop it so the next turn reads the new ones.
        forget = getattr(runtime().directory(), "forget_for", None)
        if forget is None:
            return 0
        forget(tenant, team_id)
        return 1

    return {
        TEAM_CREATED: Handler("agents", "create", provision),
        POLICY_CHANGED: Handler("agents", "create", policy_changed),
    }
