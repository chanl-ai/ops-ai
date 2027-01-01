"""Runtime threads as the console's Cases runs and Reviews, on the console's own HTTP contract
(`apps/console/src/lib/api/cases-contract.ts` and the `reviews` area of `contract.ts`).

Every row is built here, joined with its state, journal, SLA timers and decisions, so the console renders what it gets
and never joins two lists. This is the human-in-loop facade until `hitl-service` exists; the routes move there then.

Decide then resume (`docs/architecture/service-map.md`): the decision is recorded first, keyed by the paused step's
interrupt id (the decision id), then the thread is resumed under a run id derived from it. A resume that fails leaves
the decision standing with `resumed_at` unset, and the next decide with the same decision retries the resume once.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NotRequired, TypedDict, cast

from langgraph.types import Command

from ops_access import can
from ops_agent_kernel import plan as planner
from ops_agent_kernel.pii import masked
from ops_agents.graphs.definition import WorkflowDefinition, option_declarations, option_name
from ops_contracts.chat import ApprovalWidget, ChatMessage, LabelValue
from ops_contracts.skill_run import hands_to_agent
from ops_service_kit import narrow
from ops_service_kit.errors import ApiError, Conflict, NotFound, Unprocessable, ValidationFailed
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.ids import now_iso
from ops_service_kit.logging import get_logger
from ops_store import isolation

from ..store.cases import CaseStore
from ..store.events import EventLog
from ..store.graphs import RunJournal, ThreadRow
from ..store.leases import LeaseHeldError
from ..store.review_assignments import ReviewAssignments
from ..store.review_sources import ReviewSources
from ..store.reviews import HELPER, DecisionOut, ReviewStore
from ..store.timers import TimerStore
from . import engine_reviews, publish_reviews
from .agent_input import is_agent_graph, sent_to_agent
from .agent_registry import ReviewPolicy, ReviewView, registry
from .auth import (
    Principal,
    caller_of,
    require_asker,
    require_not_own,
    require_reviews_decide,
    require_step_up,
    review_teams,
    step_up_ref,
    workspace_step_up,
)
from .deps import Runtime
from .helper_change import (
    CHANGE,
    HELPER_TEAM,
    HIDDEN,
    NO_VALUES,
    NOT_SHOWN,
    WHO_APPROVES,
    HelperChange,
    change_in,
    helper_team,
    may_open_helper,
    on_task,
    require_sight,
)
from .option_inputs import apply_inputs, held_calls, held_steps, is_blank
from .review_answers import (
    ANSWERS,
    OTHER_VALUES,
    Answer,
    Answers,
    agreed,
    answer_hash,
    answers_of,
    with_answers,
    without_words,
)
from .review_sla import sla_hours
from .review_text import currency_of, describe_call, operations, under_choice
from .run_person import requester_in_record
from .runs import Graph, config, definition, execute, graph_store, pending, resolve, resolve_rows
from .team_names import deciding_team
from .tool_access import policy_of

# Chat agents run on threads too; only workflows are runs on the Cases page.
log = get_logger("ops_agents.api.hitl_facade")
CASE_GRAPHS_EXCLUDED = {"agent_wrapper"}


def is_chat_graph(graph: str) -> bool:
    """Agent graphs: the shared wrapper and the per-agent `agent:<id>` graphs a publish registers. Cases never shows
    them; Reviews lists a chat's write approvals, decided there or in the conversation."""
    return graph in CASE_GRAPHS_EXCLUDED or graph.startswith("agent:")


class ThreadCall(TypedDict, total=False):
    """A write a paused thread step holds (`call`, an option's call, a `calls` entry): its operation, its input and the
    step key its approval binds to. The graphs write it (graphs/common.reply_call, the approval nodes, definition's
    levy calls); a workflow run's step holds the same keys (engine_reviews.ProposedCall), typed there for the stored
    check this checkpoint value is not read through."""

    tool: str
    input: Json
    step: str


class ThreadPayload(TypedDict, total=False):
    """What a paused thread step waits with (the interrupt's value in the LangGraph checkpoint): a workflow review
    (definition's human node, complex_workflow.human), a chat or agent node's write approval (the approval nodes) or
    an exhausted budget (metering.guard). A checkpoint can hold values that are not JSON and keys of any type, so the
    fields name the shape the graphs write and nothing here checks it: each read below behaves as it did on a dict."""

    kind: str
    node: str
    review_id: str
    to: str
    draft: JsonValue
    score: float
    attempts: int
    customer: Json
    error: JsonValue
    call: ThreadCall
    calls: dict[str, ThreadCall]
    options: list[JsonValue]
    ask_first: bool
    requested_by: JsonValue
    reviewer_role: JsonValue
    step_up: bool
    agent_name: str


class ChatReview(TypedDict):
    """A paused thread step as the console's `Review` (review_view), in reply order, then who it is assigned to and
    whether the caller may decide it, which the list and the routes add."""

    origin: Json
    id: JsonValue
    title: str
    customer: JsonValue
    workflowId: JsonValue
    workflowName: JsonValue
    agentSlug: JsonValue
    kind: str
    risk: str
    confidence: float
    proposal: str
    actionTool: JsonValue
    actionLabel: str | None
    currency: str | None
    policy: ReviewPolicy
    slaMinutes: int | None
    approvals: list[str]
    # What each person answered so far, for `as_seen_by`, which leaves it out.
    answersSoFar: NotRequired[list[Answer]]
    approvalsNeeded: int
    status: str
    createdAt: JsonValue
    reasoning: list[str]
    evidence: list[Json]
    stepUp: bool
    amount: float | None
    options: list[Json] | None
    optionsError: str | None
    calls: dict[str, ThreadCall] | None
    error: JsonValue
    consequence: str | None
    actionFields: list[dict[str, str]]
    decidingTeam: dict[str, str | None] | None
    assignee: NotRequired[JsonValue]
    caseTitle: NotRequired[str | None]
    canDecide: NotRequired[bool]
    canAssign: NotRequired[bool]
    canReassign: NotRequired[bool]
    canReturn: NotRequired[bool]
    viewerApproved: NotRequired[bool]
    # The waiting step a decision names (step_name).
    approvalId: NotRequired[str]


# One review as GET /reviews/{id} and a decision answer it: a paused thread step, a run's review step, a publish
# request, or a decided thread review (its stored review, so JSON).
Review = ChatReview | engine_reviews.EngineReview | ReviewView | Json
# A review as the list reads it: also a run's review step as all_rows lists it, until expand builds it.
Listed = Review | engine_reviews.EngineRow


# What names a task and is nobody's personal data: its ids, state and timing, and the team and person it is with. They
# stay as they are for every reader, so a masked task still opens, links and sorts.
_TASK_KEEP = frozenset(
    {
        "id", "runId", "threadId", "reviewId", "workflowId", "workflowVersion", "agentSlug", "caseId", "origin",
        "status", "kind", "risk", "policy", "decidingTeam", "assignee", "canDecide", "canAssign", "canReassign",
        "canReturn", "approvalId", "approvalsNeeded", "viewerApproved", "actionTool", "stepName",
        "workflowName", "createdAt", "dueAt", "decidedAt", "slaMinutes", "href", "url",
    }
)  # fmt: skip


def sees_real_values(reader: Principal, review: Listed) -> bool:
    """Whether `reader` reads a task's real values: an API key or a service reads back the tasks its own calls started
    and decided, so both do; a person does when they hold `reviews.decide` in the task's deciding team, by `can()` (an
    Approver, a Builder and an Admin by default). A publish request holds a definition, not a customer's data, so every
    reader does; any other task that names no deciding team (a decided thread's stored review) is masked for a person,
    so a missing team never shows the real values."""
    if caller_of(reader).kind != "person" or publish_reviews.is_request_id(str(review.get("id") or "")):
        return True
    # Whoever may decide it now reads what they decide, as `can_decide` says: the asker of an "ask the person" step
    # answers it alone, whatever roles they hold.
    if review.get("canDecide") is True:
        return True
    team = narrow.json_object(review.get("decidingTeam") or {}).get("id")
    return sees_real_values_in(reader, team if isinstance(team, str) else None)


def sees_real_values_in(reader: Principal, team: str | None, *, asker: str | None = None) -> bool:
    """`sees_real_values` for what a paused step holds where no task view is built (a thread's state, its events): an
    API key or a service does, the asker of an "ask the person" step (`asker`) does, and a person who holds
    `reviews.decide` in `team`."""
    if caller_of(reader).kind != "person" or (asker is not None and reader.email == asker):
        return True
    return team is not None and team in review_teams(reader)


def asker_of(row: Json, payload: object, *, requester: str | None = None) -> str | None:
    """Who alone answers a paused step: whoever asked for it (`requester_of`, or the `requester` a decision recorded),
    when it asks them first. None for any other step, and for a turn sent to an agent by no person, as an API key
    sends one: nobody could answer it, so a reviewer does (`check_thread_decider`)."""
    step: Json = cast(Json, payload) if isinstance(payload, dict) else {}
    if not step.get("ask_first"):
        return None
    asked = requester or requester_of(row, step)
    return None if sent_to_agent(row) and asked.startswith("workflow:") else asked


def as_seen_in[T](reader: Principal, team: str | None, value: T, *, asker: str | None = None) -> T:
    """`value`, held by a step paused in `team`, as `reader` reads it (`sees_real_values_in`): as it is, or masked."""
    return value if sees_real_values_in(reader, team, asker=asker) else cast(T, masked(value))


def event_as_seen_in(reader: Principal, row: Json, wire: Json) -> Json:
    """An event of the thread `row` as `reader` reads it: a waiting step's payload (`{id, payload}`) is a task's data,
    real only to who may decide it (`as_seen_in`); any other event as it is. An event outlives its turn and the row
    names the latest sender, so its asker is the person both name."""
    data = wire.get("data")
    if not isinstance(data, dict) or "payload" not in data:
        return wire
    payload = narrow.json_object(cast(Json, data).get("payload"))
    asker = asker_of(row, payload)
    if asker != payload.get("requested_by"):
        asker = None
    return {**wire, "data": as_seen_in(reader, cast(str | None, row.get("team_id")), cast(Json, data), asker=asker)}


def as_seen_by(reader: Principal, review: Listed) -> Listed:
    """A task as `reader` reads it (`sees_real_values`): its real values, or its personal data masked by the same rule
    as a run's page (`ops_pii.masked`), its ids, state and team kept at its top so it still opens, links and sorts; a
    tool input's own id or status is masked like any other value. A helper agent's change shows its values only to who
    may open the helper's steps (helper_change), and the task says when a value is hidden or left out, and while it
    waits who can approve it. What was answered so far is said in the task's words (review_answers.with_answers)."""
    if ANSWERS in review:
        task = review.copy()
        answers = cast(list[Answer], task.pop(ANSWERS))
        if HELPER_TEAM in review and not may_open_helper(reader, cast(str | None, review.get(HELPER_TEAM))):
            answers = [without_words(a) for a in answers]
        real, needed = sees_real_values(reader, review), cast(int, review.get("approvalsNeeded", 1))
        told = with_answers(cast(Json, as_seen_by(reader, task)), answers, real=real, needed=needed)
        return cast(Listed, told)
    if HELPER_TEAM not in review:
        return review if sees_real_values(reader, review) else cast(Listed, masked(review, keep=_TASK_KEEP))
    task = review.copy()
    team, fields, note = cast(str | None, task.pop(HELPER_TEAM)), task.get("actionFields"), ""
    if not may_open_helper(reader, team):
        note, task = NOT_SHOWN, task | NO_VALUES
        if task.get("status") in ("pending", "in_review"):
            task["finishedBy"] = WHO_APPROVES
    if not sees_real_values(reader, task):
        task = masked(task, keep=_TASK_KEEP)
        note = note or (HIDDEN if task.get("actionFields") != fields else "")
    return {**task, "consequence": f"{task.get('consequence')} {note}"} if note else task


# What an approval card says that is not a customer's data: which card, app and step it is, its state and who decided.
_CARD_VALUES = frozenset({"title", "tool_label", "action", "summary", "fields", "consequence", "reason"})


def card_as_seen_by(reader: Principal, card: ApprovalWidget, team: str | None) -> ApprovalWidget:
    """A chat's approval card, the task of a write waiting in `team`, as `reader` reads it by the task rule
    (`sees_real_values`): who may decide it now (`can_decide`) or holds reviews.decide in the team reads its values;
    anyone else, the conversation's owner and a reader of every chat included, reads them masked as the task is. A
    helper agent's change says so when a value is masked."""
    task: Json = {"id": card.review_id, "canDecide": card.can_decide is True, "decidingTeam": {"id": team}}
    if sees_real_values(reader, task):
        return card
    shown = cast(Json, masked(card.model_dump(include=set(_CARD_VALUES))))
    rows = [LabelValue.model_validate(r) for r in cast(list[Json], shown.pop("fields"))]
    if hands_to_agent(card.tool) and rows != card.fields:
        shown["summary"] = f"{shown['summary']} {HIDDEN}"
    return card.model_copy(update={**shown, "fields": rows})


def message_as_seen_by[M: ChatMessage](reader: Principal, message: M, team: str | None) -> M:
    """`message` with each approval card as `reader` reads it (`card_as_seen_by`); its other cards as they are."""
    if not any(isinstance(w, ApprovalWidget) for w in message.widgets or []):
        return message
    widgets = [card_as_seen_by(reader, w, team) if isinstance(w, ApprovalWidget) else w for w in message.widgets or []]
    return message.model_copy(update={"widgets": widgets})


class ReviewStats(TypedDict):
    unassigned: int
    medianDecisionMinutes: int
    medianDecisionTrendMinutes: int
    approvedAsProposedRate: float
    decidedToday: int


class ReviewPage(TypedDict):
    """One page of Human Tasks (list_reviews), in reply order: the rows, where the page sits, the view's facets,
    the count per view and the queue's stats."""

    data: list[Listed]
    pagination: Json
    facets: dict[str, dict[str, int]]
    viewCounts: dict[str, int]
    stats: ReviewStats


class QueuePlace(TypedDict):
    """Where a review sits in a view (queue_place): None for position, previous and next when it is not in it."""

    position: int | None
    total: int
    previous: str | None
    next: str | None


class RunStep(TypedDict):
    """One step of a Cases run (`RunStep` in apps/console/src/lib/types/cases.ts), from its runs' journals."""

    nodeId: str
    label: str
    kind: str
    status: str
    durationMs: NotRequired[int]
    detail: NotRequired[Any]


class SummaryRow(TypedDict):
    """One case thread as the Cases views, counts, search and facets read it (`summary_rows`); `thread` is its row."""

    id: str
    workflowId: str
    subject: str
    state: str
    status: str
    startedAt: str
    durationMs: int
    queue: str | None
    slaMinutes: int | None
    slaDueAt: str | None
    parentThreadId: str | None
    thread: Json


class Paged[T](TypedDict):
    """One page of rows and where it sits (`page`)."""

    data: list[T]
    pagination: Json


class RunPage(TypedDict):
    """One page of Cases runs (list_runs), in reply order: the rows, where the page sits, and the view's facets and
    counts."""

    data: list[Json]
    pagination: Json
    facets: dict[str, dict[str, int]]
    viewCounts: dict[str, int]


STEP_KIND = {
    "human": "review",
    "send_reply": "action",
    "close": "end",
    **dict.fromkeys(["classify", "extract", "draft", "grade", "answer"], "agent"),
}


def _title(graph: str) -> str:
    return graph.replace("_", " ").capitalize()


def _get(d: object, key: str) -> Any:
    """`d[key]` for a JSON object from the journal or an interrupt, None for anything else. Unchecked: a checkpoint's
    value need not be JSON, and each caller reads it as it reads any other value."""
    return narrow.json_object(d).get(key)


def _parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def _minutes_until(ts: str | None, now: datetime) -> int | None:
    due = _parse(ts)
    return None if due is None else int((due - now).total_seconds() // 60)


def _steps(runs: list[Json], waiting_at: list[str]) -> list[RunStep]:
    steps: list[RunStep] = [
        {"nodeId": "trigger", "label": "Started", "kind": "trigger", "status": "done", "durationMs": 0}
    ]
    for r in runs:
        if r["kind"] == "sla":
            continue
        open_steps: dict[str, list[RunStep]] = {}
        for e in cast(list[Json], r["events"]):
            # A journal's node is a step name; read unchecked, as each read below reads it.
            node = cast(str | None, e.get("node"))
            if e.get("event") == "node_start" and node:
                step: RunStep = {
                    "nodeId": node,
                    "label": _title(node),
                    "kind": STEP_KIND.get(node, "tool"),
                    "status": "done",
                }
                step["durationMs"] = 0
                steps.append(step)
                open_steps.setdefault(node, []).append(step)
            elif e.get("event") == "node_end" and node and open_steps.get(node):
                step = open_steps[node].pop(0)
                if _get(e.get("data"), "interrupted"):
                    step["status"] = "waiting"
            elif e.get("event") == "error":
                for left in open_steps.values():
                    for step in left:
                        step["status"] = "failed"
                        step["detail"] = _get(e.get("data"), "message")
    # A resume re-runs the paused node from its start, so only the latest step per waiting node is still waiting.
    for step in steps:
        if step["status"] == "waiting" and step is not next(
            s for s in reversed(steps) if s["nodeId"] == step["nodeId"]
        ):
            step["status"] = "done"
    if not waiting_at:
        for step in steps:
            if step["status"] == "waiting":
                step["status"] = "done"
    return steps


async def _decisions(rt: Runtime, thread_ids: list[str] | None = None) -> dict[str, DecisionOut]:
    """Latest decision per thread."""
    return await ReviewStore(graph_store(rt).engine).latest_decisions(thread_ids)


def requester_of(row: Json, payload: ThreadPayload | Json) -> str:
    """Who asked for the paused step: in a chat or a helper agent's turn the person on the interrupt, in any other
    thread the one it records, who sent the turn or started the workflow, by hand or through an agent; with neither,
    the workflow itself (the process principal), which no person can be."""
    on_the_step = is_agent_graph(str(row.get("graph") or "")) and not sent_to_agent(row)
    asked = payload.get("requested_by") if on_the_step else requester_in_record(row)
    return str(asked or f"workflow:{row.get('graph')}")


CHAT_GRAPH = "agent_wrapper"


def _is_chat(row: Json) -> bool:
    """A chat thread (POST /chat/threads): its id is the conversation's, and its meta names the agent."""
    return bool(_meta(row).get("chat"))


def _meta(row: Json) -> Json:
    """A thread row's meta (a JSON object column; empty when unset). A value of another type fails the read, as
    reading a key of it did."""
    return narrow.an_object(row.get("meta") or {}, "a thread's meta")


class OptionsUnresolved(Exception):
    """A step's options cannot be read: the stored row names them but the workflow version, step or runtime cannot
    declare them. Listed with the reason, never a 500."""


async def resolved_options(
    rt: Runtime,
    row: Json,
    payload: ThreadPayload | Json,
    versions: Mapping[tuple[str, int], WorkflowDefinition] | None = None,
) -> list[Json]:
    """The declarations of the step's options. A row stores them as the step declared them at pause time; one paused
    before the declaration existed stores names only, which are resolved against the published version's step
    (the declaration is a property of the workflow version, not of the row) with the calls the row carries.
    `versions`: the workflow versions a list already read, so its rows read none again."""
    raw: JsonList = list(cast(JsonList, payload.get("options") or []))
    if not raw:
        return []
    if all(isinstance(o, dict) and "name" in o for o in raw):
        return [dict(cast(Json, o)) for o in raw]
    names = [option_name(o) for o in raw]
    if row.get("version") is None:
        raise OptionsUnresolved(f"The step offers {', '.join(names)} but the thread pins no workflow version.")
    try:
        graph, version = str(row["graph"]), int(cast(int, row["version"]))
        d = (versions or {}).get((graph, version)) or await definition(rt, graph, version)
    except NotFound as e:
        raise OptionsUnresolved(f"The thread's workflow version {row['graph']} v{row['version']} is gone.") from e
    node = d.node(str(payload.get("node") or ""))
    if node is None or node.kind != "human" or not node.config.get("options"):
        raise OptionsUnresolved(f"Step {payload.get('node')} of {d.name} v{d.version} declares no options.")
    if rt.graph_deps is None:
        raise OptionsUnresolved("Options cannot be declared without the graph runtime (no model configured).")
    calls: dict[str, Json] = dict(cast(dict[str, Json], payload.get("calls") or {}))
    declared = await option_declarations(rt.graph_deps, list(node.config["options"]), calls)
    by_name = {str(o["name"]): o for o in declared}
    missing = [n for n in names if n not in by_name]
    if missing:
        raise OptionsUnresolved(
            f"Option {', '.join(missing)} of the paused step is not in {d.name} v{d.version}'s declaration."
        )
    return [by_name[n] for n in names]


async def interrupt_view(rt: Runtime, row: Json, interrupt: Json) -> Json:
    """The pending interrupt as GET state serves it: a step's options as declarations (resolved_options), or the
    names it stored with `optionsError` saying why they could not be declared."""
    payload: Json = dict(cast(Json, interrupt.get("payload") or {}))
    if not payload.get("options"):
        return interrupt
    try:
        payload["options"] = cast(JsonList, await resolved_options(rt, row, payload))
    except OptionsUnresolved as e:
        payload["optionsError"] = str(e)
    return {**interrupt, "payload": payload}


def sent_by_tools(payload: ThreadPayload | Json) -> bool:
    """Whether the call a step waits on is one tools-service sends, so its policy and its pass are asked there. An
    agent's plan, and its question to a helper agent whose own change waits, never reach it: they are decided by the
    same people and need no pass."""
    tool = _get(payload.get("call"), "tool")
    return not payload.get("nested") and (payload.get("server"), tool) != (planner.SERVER, planner.NAME)


async def _needs_step_up(rt: Runtime, payload: ThreadPayload | Json) -> bool:
    """Approving needs a step-up when the operation asks for one (its policy's `stepUp`).
    A step with options needs one when any option's call does."""
    if not sent_by_tools(payload):
        return bool(payload.get("step_up"))
    raw_listed: JsonList = list(cast(JsonList, payload.get("options") or []))
    listed_options: list[Json] = [dict(o) for o in raw_listed if isinstance(o, dict)]
    calls: list[object] = [payload.get("call"), *(o.get("call") for o in listed_options)]
    for tool in {str(_get(c, "tool")) for c in calls if _get(c, "tool")}:
        if (await policy_of(rt, tool)).step_up:
            return True
    return bool(payload.get("step_up"))


@dataclass(frozen=True)
class PageReads:
    """What `run_row` reads besides the checkpoint, for a whole page of threads: each thread's graph (or the error
    resolving it raised), its latest decision and its runs' journals, oldest first."""

    graphs: dict[str, Graph | ApiError]
    decisions: dict[str, DecisionOut]
    journals: dict[str, list[RunJournal]]


async def page_reads(rt: Runtime, threads: list[ThreadRow]) -> PageReads:
    """The graphs, decisions and run journals of `threads` in a fixed number of statements, so a page's reads do not
    grow with its rows."""
    ids = [t.id for t in threads]
    journals: dict[str, list[RunJournal]] = {}
    for run in await graph_store(rt).run_events(ids):
        journals.setdefault(run.thread_id, []).append(run)
    return PageReads((await resolve_rows(rt, threads)).graphs, await _decisions(rt, ids), journals)


async def run_row(summary: SummaryRow, reads: PageReads) -> Json:
    """One thread as a Cases RunRow (`RunRow` in apps/console/src/lib/types/cases.ts). State, status, subject, queue
    and SLA come from its summary row (`summary_rows`), as the list's do; this adds what only the checkpoint and the
    journal hold: the steps, the waiting call, the error and the trigger. Raises the error resolving its graph
    raised (a version removed, a digest changed)."""
    row = summary["thread"]
    thread_id = cast(str, row["id"])
    graph = reads.graphs[thread_id]
    if isinstance(graph, ApiError):
        raise graph
    snap = await graph.aget_state(config(thread_id))
    waiting = summary["state"] == "waiting"
    interrupts = pending(snap)
    work = [r for r in reads.journals.get(thread_id, []) if r.kind != "sla"]
    decision = reads.decisions.get(thread_id)
    values: Json = snap.values or {}
    email = cast(Json, values.get("email") or {})
    events = work[-1].events if work else []
    error = next((_get(e.get("data"), "message") for e in events if e.get("event") == "error"), None)
    payload: Json = cast(Json, interrupts[0]["payload"]) if waiting and interrupts else {}
    approved = 1 if decision and decision.decision == "approved" and decision.resumed_at else 0
    graph_name, meta = cast(str, row["graph"]), cast(Json, row["meta"])
    return {
        "id": row["id"],
        "workflowId": row["graph"],
        "workflowName": meta.get("workflowName") or _title(graph_name),
        "version": row["version"] or 1,
        "subject": summary["subject"],
        "status": summary["status"],
        "startedAt": summary["startedAt"],
        "durationMs": summary["durationMs"],
        **({"reviewId": row["id"]} if waiting else {}),
        **({"error": error} if summary["state"] == "failed" and error else {}),
        **_trigger(meta or {}, email),
        "steps": cast(
            JsonList, _steps([{"kind": r.kind, "events": cast(JsonList, r.events)} for r in work], list(snap.next))
        ),
        "state": summary["state"],
        "waitingOn": "Reviewers" if waiting else None,
        "queue": summary["queue"],
        "assignee": None,
        "slaDueAt": summary["slaDueAt"],
        "slaMinutes": summary["slaMinutes"],
        "actionsApproved": approved,
        "actionsPending": 1 if payload.get("call") or payload.get("options") else 0,
        "caseId": None,
        "parentThreadId": row.get("parent_thread_id"),
        "children": cast(JsonList | None, children_view(values, meta or {})),
    }


def children_view(values: Mapping[str, JsonValue], meta: Mapping[str, JsonValue]) -> list[Json] | None:
    """A parent's child cases with their current outcome: the list the run wrote (`children` in its state, frozen at
    open time) with each child's finish, written to the parent's meta by `child_runs.tell_parent`, laid over it."""
    # `dict()` of each entry, as before: an entry that is not an object raises or copies its pairs.
    raw_opened: JsonList = list(cast(JsonList, values.get("children") or []))
    raw_finished: JsonList = list(cast(JsonList, meta.get("children") or []))
    opened: list[Json] = [dict(cast(Json, c)) for c in raw_opened]
    finished: list[Json] = [dict(cast(Json, c)) for c in raw_finished]
    if not opened and not finished:
        return None
    by_id = {c.get("threadId"): c for c in opened}
    for f in finished:
        by_id[f.get("threadId")] = {**by_id.get(f.get("threadId"), {}), **f}
    return list(by_id.values())


def _trigger(meta: Json, email: Json) -> dict[str, str]:
    """What started the run when it was not its own trigger: an agent calling the workflow as a tool."""
    if meta.get("startedBy") == "agent":
        return {"trigger": f"Started by agent {meta.get('agentName') or ''}".rstrip()}
    return {"trigger": f"From {email['sender']}"} if email.get("sender") else {}


def _done_today(r: SummaryRow, now: datetime) -> bool:
    if r["state"] not in ("done", "failed"):
        return False
    started = _parse(r["startedAt"])
    finished = started.timestamp() + r["durationMs"] / 1000 if started else 0
    return datetime.fromtimestamp(finished, UTC).date() == now.date()


RUN_VIEWS: dict[str, Callable[[SummaryRow, datetime], bool]] = {
    "needs_person": lambda r, now: r["state"] == "waiting",
    "open": lambda r, now: r["state"] in {"running", "waiting"},
    "past_sla": lambda r, now: r["state"] in ("running", "waiting") and (r["slaMinutes"] or 0) < 0,
    "done_today": _done_today,
}


def _facets(rows: Sequence[SummaryRow] | Sequence[Listed], columns: list[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {c: {} for c in columns}
    for r in rows:
        for c in columns:
            if (value := r.get(c)) is not None:
                out[c][str(value)] = out[c].get(str(value), 0) + 1
    return out


def page[T](rows: list[T], page_no: int, size: int) -> Paged[T]:
    total = len(rows)
    pages = max(1, -(-total // size))
    start = (page_no - 1) * size
    meta: Json = {"page": page_no, "pageSize": size, "total": total, "totalPages": pages}
    meta |= {"hasNext": page_no < pages, "hasPrev": page_no > 1}
    return {"data": rows[start : start + size], "pagination": meta}


async def _resolvable(rt: Runtime) -> set[str]:
    """Graph names a thread can run on: the compiled graphs and every published definition."""
    assert rt.graph_store is not None
    return set(await rt.graph_store.latest_versions()) | set(rt.graphs)


async def summary_rows(rt: Runtime, now: datetime, only: str | None = None) -> list[SummaryRow]:
    """Every case thread (or `only` that one) as the fields the Cases views, counts, search and facets read, from
    three queries in all. These are the only source of a row's state, status, subject, queue and SLA: the list and
    the detail page both take them from here, so they cannot disagree. Building full rows (`run_row`: checkpoint,
    journal, timers per thread) for every thread made the list cost seconds with a thousand threads; `list_runs`
    builds them for the page only."""
    resolvable = await _resolvable(rt)
    # As mappings: each summary row carries its thread as stored ("thread"), and the reads below take it by key.
    threads = [
        t
        for t in [r.model_dump() for r in await graph_store(rt).thread_rows(None)]
        if not is_chat_graph(t["graph"]) and t["graph"] in resolvable and (only is None or t["id"] == only)
    ]
    runs = await graph_store(rt).run_summaries(only)
    # A thread whose last run failed may still be paused (a failed resume leaves the interrupt in place); its
    # checkpoint says which. Every other status says it directly, so only these few threads are read.
    unsure = [t["id"] for t in threads if t["status"] in ("error", "lease_lost")]
    paused = {t["id"] for t in threads if t["status"] == "interrupted"} | await _still_paused(rt, unsure)
    due = await _open_sla_due(rt, sorted(paused))
    rows: list[SummaryRow] = []
    for t in threads:
        work = [r for r in runs.get(t["id"], []) if r.kind != "sla"]
        last = work[-1] if work else None
        waiting = t["id"] in paused and t["status"] != "busy"
        failed = t["status"] == "error" or (last is not None and last.status == "error")
        state = "running" if t["status"] == "busy" else "waiting" if waiting else "failed" if failed else "done"
        started, finished = _parse(t["created_at"]), _parse(last.finished_at if last else None)
        end = now if state in ("running", "waiting") or finished is None else finished
        # The email in the thread's state is the one the latest input run brought.
        email: Json = {}
        for r in reversed(work):
            given = narrow.an_object(narrow.an_object(r.input or {}, "a run's input").get("input") or {}, "its input")
            found_email = given.get("email")
            if found_email:
                email = narrow.an_object(found_email, "the run's email")
                break
        sla_due = due.get(t["id"]) if waiting else None
        rows.append(
            {
                "id": t["id"],
                "workflowId": t["graph"],
                "subject": cast(str, email.get("subject") or t["meta"].get("subject") or _title(t["graph"])),
                "state": state,
                "status": {"running": "running", "waiting": "waiting_review", "failed": "failed", "done": "completed"}[
                    state
                ],
                "startedAt": t["created_at"],
                "durationMs": int((end - started).total_seconds() * 1000) if started else 0,
                "queue": "Reviews" if waiting else None,
                "slaMinutes": _minutes_until(sla_due, now),
                "slaDueAt": sla_due,
                "parentThreadId": t.get("parent_thread_id"),
                "thread": t,
            }
        )
    return rows


async def _still_paused(rt: Runtime, thread_ids: list[str]) -> set[str]:
    out: set[str] = set()
    for tid in thread_ids:
        try:
            _, graph = await resolve(rt, tid)
        except (NotFound, Conflict):
            continue
        if pending(await graph.aget_state(config(tid))):
            out.add(tid)
    return out


async def _open_sla_due(rt: Runtime, thread_ids: list[str]) -> dict[str, str]:
    """The time each thread's SLA lapses: its earliest open breach timer, else its earliest open timeout."""
    found = await TimerStore(rt.db).open_due(thread_ids)
    return {tid: (k.get("breach") or k["timeout"]).isoformat() for tid, k in found.items()}


async def list_runs(
    rt: Runtime, *, view: str, filters: dict[str, list[str]], search: str | None, page_no: int, size: int
) -> RunPage:
    now = datetime.now(UTC)
    if view not in RUN_VIEWS:
        raise ValidationFailed(f"Unknown view {view}.")
    rows = await summary_rows(rt, now)
    counts = {name: sum(1 for r in rows if match(r, now)) for name, match in RUN_VIEWS.items()}
    in_view = [r for r in rows if RUN_VIEWS[view](r, now)]
    if search:
        needle = search.lower()
        in_view = [r for r in in_view if needle in r["subject"].lower() or needle in r["id"].lower()]
    facets = _facets(in_view, ["workflowId", "state", "queue"])
    for column, wanted in filters.items():
        if wanted:
            in_view = [r for r in in_view if str(r.get(column)) in wanted]
    paged = page(in_view, page_no, size)
    reads = await page_reads(rt, [ThreadRow.model_validate(r["thread"]) for r in paged["data"]])
    full: list[Json] = []
    for r in paged["data"]:
        try:
            full.append(await run_row(r, reads))
        except (NotFound, Conflict) as e:
            # Its graph cannot be compiled (a version removed, a digest changed): leave it out, not the whole list.
            log.warning("case_row_skipped", thread=r["id"], graph=r["workflowId"], error=e.code)
    return {"data": full, "pagination": paged["pagination"], "facets": facets, "viewCounts": counts}


async def get_run(rt: Runtime, thread_id: str) -> Json:
    now = datetime.now(UTC)
    found = await summary_rows(rt, now, only=thread_id)
    if not found:
        raise NotFound("Run")
    return await run_row(found[0], await page_reads(rt, [ThreadRow.model_validate(found[0]["thread"])]))


# ── Reviews ──


class Known:
    """What building reviews reads once for all their threads: each one's SLA deadline, what was answered by (thread,
    step asked), the workflow versions the threads pin and the helpers their turns wait on, so a list's reads do
    not grow with its rows."""

    def __init__(
        self,
        due: dict[str, str],
        answers: Answers,
        versions: Mapping[tuple[str, int], WorkflowDefinition],
        helpers: Helpers,
    ) -> None:
        self.due = due
        self.answers = answers
        self.versions = versions
        self.helpers = helpers


async def known_for(
    rt: Runtime,
    waiting: list[tuple[Json, Json]],
    helpers: Helpers,
    versions: Mapping[tuple[str, int], WorkflowDefinition] | None = None,
) -> Known:
    """`Known` for the threads `waiting` names, each with the step it waits on, in one statement per kind; `waiting` is
    bounded by the list's rows per source. `helpers`: `helpers_of` those steps."""
    counted = sorted({counted_step(helpers, row, step)[0] for row, step in waiting})
    answers = await answers_of(graph_store(rt).engine, counted)
    return Known(await _open_sla_due(rt, [str(row["id"]) for row, _ in waiting]), answers, versions or {}, helpers)


async def review_view(rt: Runtime, row: Json, interrupt: Json, now: datetime, known: Known | None = None) -> ChatReview:
    """A paused review step as a console `Review`; `status` is pending until a decision is recorded. `known`: what a
    list read once for all its rows; one review reads its own."""
    known = known or await known_for(rt, [(row, interrupt)], await helpers_of(rt, [interrupt]))
    # The checkpoint's value as it is: a payload that is not an object fails its first read, as it did.
    payload = cast(ThreadPayload, interrupt["payload"])
    call = cast(Json, payload.get("call") or {})
    policy = await policy_of(rt, cast(str, call["tool"])) if call.get("tool") and sent_by_tools(payload) else None
    access = policy.access if policy else "unknown"
    due = known.due.get(str(row["id"]))
    chat = _is_chat(row)
    meta = cast(Json, row["meta"])
    # The agent whose call waits. A pause that does not hold it is titled without an agent: the conversation's may be
    # another one.
    agent_name = str(payload.get("agent_name") or "")
    chat_with = agent_name or str(meta.get("agentName") or meta.get("agentId") or "")
    options_error: str | None = None
    try:
        options = await resolved_options(rt, row, payload, known.versions)
    except OptionsUnresolved as e:
        options, options_error = [], str(e)
    payload = cast(ThreadPayload, {**payload, "options": options})
    for o in options:
        # Per option, so a form asks for the step-up only when the chosen call needs it.
        o["stepUp"] = await _needs_step_up(rt, {"call": o.get("call")})
    # As many people as the strictest of the step's calls asks for; a helper's step has its own calls and answers.
    where, asked = counted_step(known.helpers, row, interrupt)
    counted = payload if asked is interrupt else cast(ThreadPayload, asked["payload"])
    held = held_calls(cast(Json, counted)) if sent_by_tools(counted) else []
    needed = max([(await policy_of(rt, str(c["tool"]))).approvers for c in held], default=1)
    two = needed > 1
    answers = known.answers.get((where, str(asked["id"])), [])
    subject = str(meta.get("subject") or "")
    if chat and call.get("tool"):
        # Worded without its inputs: the title is searched for every reader, so it holds none of their values.
        named = await describe_call(rt, {**call, "input": {}}, currency=None, money_key=None)
        title = f"{named['label']} for {agent_name}" if agent_name else named["label"]
    elif payload.get("to"):
        title = f"Send reply to {payload.get('to')}"
    elif subject:
        title = subject
    else:
        title = f"Review {_title(cast(str, row['graph']))}"
    # What the proposal would move: the first option's (or the call's) input named amount, as the operation spells it.
    proposals: list[Json] = [dict(cast(Json, o.get("call") or {})) for o in options] + ([call] if call else [])
    amount = _amount_of(proposals)
    # The currency of the call the amount is read from; none is guessed when it names none.
    moves = next((p for p in proposals if _amount_of([p]) is not None), None)
    currency = currency_of(moves.get("input")) if moves is not None else None
    money_key = _money_key(call) if amount is not None else None
    # The step's own call in words, as a workflow review words it (engine_reviews.view): what approving does and sends.
    described = (
        await describe_call(rt, call, currency=currency_of(call.get("input")), money_key=money_key)
        if call.get("tool")
        else None
    )
    for o in options:
        # Each choice's own call in the same words, so the reviewer reads what that choice sends.
        sends = cast(Json, o.get("call") or {})
        said = (
            await describe_call(rt, sends, currency=currency_of(sends.get("input")), money_key=_money_key(sends))
            if sends.get("tool")
            else None
        )
        o["consequence"] = under_choice(str(o.get("name")), said) if said else None
        o["fields"] = cast(JsonList, said["fields"]) if said else []
    customer: Json = dict(payload.get("customer") or {})
    origin: Json = {"kind": "chat", "threadId": row["id"], "agentName": chat_with} if chat else {"kind": "workflow"}
    view: ChatReview = {
        "origin": origin,
        "id": row["id"],
        "title": title,
        "customer": payload.get("to") or customer.get("name") or customer.get("id") or "",
        "workflowId": row["graph"],
        "workflowName": meta.get("workflowName") or _title(cast(str, row["graph"])),
        "agentSlug": row["graph"],
        "kind": "approval",
        "risk": "high" if two else "medium" if access == "write" else "low",
        "confidence": float(payload.get("score") or 0),
        "proposal": str(payload.get("draft") or ""),
        "actionTool": call.get("tool") or "",
        "actionLabel": described["label"] if described else None,
        "currency": currency,
        "policy": {
            "id": f"{row['graph']}:{payload.get('kind', 'review')}",
            "name": "Human review",
            "condition": "Every outgoing reply" if call.get("tool") == "send_reply" else "Every paused step",
            "reviewers": "Reviewers",
            "sla": "Per workflow",
            "onTimeout": "Per workflow",
            "fourEyes": two,
        },
        # None when the step set no SLA: a row then says so instead of "0m left".
        "slaMinutes": _minutes_until(due, now) if due else None,
        "approvals": agreed(answers),
        "approvalsNeeded": needed,
        "status": "pending",
        "createdAt": row["updated_at"],
        "reasoning": _reasoning(payload),
        "evidence": [{"kind": "tool", "label": call["tool"], "detail": str(call.get("input") or {})}] if call else [],
        "stepUp": await _needs_step_up(rt, payload),
        "amount": amount,
        "options": options or None,
        "optionsError": options_error,
        "calls": payload.get("calls") or None,
        "error": payload.get("error") or None,
        "consequence": (described["consequence"] or described["sentence"]) if described else None,
        "actionFields": described["fields"] if described else [],
        # Who decides it, as check_thread_decider checks: a write's approving team, else the thread's team.
        "decidingTeam": await deciding_team(rt, cast(str | None, row.get("team_id"))),
    }
    if answers:
        view[ANSWERS] = answers
    drawn = await drawn_step(rt, interrupt, known.helpers)
    if chat:
        view["approvalId"] = step_name(drawn)
    change = change_in(drawn)
    if change is None and helper_team(row)[0]:
        # A helper's own thread, opened by its id, says its change as the turn that waits on it does.
        change = await _change_of(rt, str(row["id"]), drawn, row)
        agent_name = change["asker"]
    return view if change is None else cast(ChatReview, {**view, **on_task(change, agent_name)})


def _amount_of(proposals: list[Json]) -> float | None:
    """The first proposed call input named amount (as the operation spells it), when it is a number."""
    for proposal in proposals:
        inputs: Json = dict(cast(Json, proposal.get("input") or {}))
        for key, value in inputs.items():
            if key.replace("_", "").casefold().endswith("amount") and isinstance(value, int | float):
                return float(value)
    return None


def _money_key(call: Json) -> str | None:
    """The call's input `_amount_of` reads as its amount, so describe_call shows that one as money."""
    inputs: Json = dict(cast(Json, call.get("input") or {}))
    return next((k for k in inputs if k.replace("_", "").casefold().endswith("amount")), None)


def _reasoning(payload: ThreadPayload | Json) -> list[str]:
    out: list[str] = []
    if payload.get("score") is not None:
        out.append(f"The draft was graded {payload.get('score')}.")
    if payload.get("attempts"):
        out.append(f"Drafted in {payload.get('attempts')} attempts.")
    return out


# What a recorded decision keeps of its step for check_thread_decider, so a repeat after the resume is checked by the
# same rule as the decision; never part of the review a reader is sent.
DECIDED_STEP = "decidedStep"
# On a decision a turn took up from its helper agent: the name the caller decided it under, the helper's step.
HELPER_APPROVAL = "helperApprovalId"


def _decider_fields(row: Json, payload: Json) -> Json:
    """`requester` is kept because the thread's row names whoever sent its latest message, by then maybe another."""
    kept = {k: payload[k] for k in ("ask_first", "requested_by", "reviewer_role", "tool") if payload.get(k) is not None}
    return {**kept, "requester": requester_of(row, payload)}


def _of_short(d: DecisionOut) -> Json:
    """The review of a decision carried from a helper agent's thread in the short form (ReviewStore._as_made), which
    kept no words of the step: what a page needs to list and open it."""
    return {
        **d.review,
        "origin": {"kind": "chat", "threadId": d.thread_id, "agentName": ""},
        "id": d.thread_id,
        "title": "A helper agent's change",
        "customer": "",
        "workflowId": CHAT_GRAPH,
        "workflowName": _title(CHAT_GRAPH),
        "agentSlug": CHAT_GRAPH,
        "kind": "approval",
        "risk": "low",
        "confidence": 0.0,
        "proposal": "",
        "actionTool": "",
        "approvals": d.review.get("approvals") or [],
        "approvalsNeeded": d.review.get("approvalsNeeded") or 1,
        "createdAt": d.decided_at,
        "reasoning": [],
        "evidence": [],
        "stepUp": False,
        "actionFields": [],
        # The thread's team decides it, as the full review of such a step says.
        "decidingTeam": {"id": d.team_id, "name": None},
    }


def _decided(d: DecisionOut) -> Json:
    review: Json = dict(d.review) if "id" in d.review or HELPER not in d.review else _of_short(d)
    review.pop(DECIDED_STEP, None)
    review.setdefault("id", d.thread_id)
    # A decision stored without a name is named by the step it was recorded for.
    review["approvalId"] = review.pop(HELPER_APPROVAL, None) or review.get("approvalId") or d.decision_id
    # A decision recorded before reviews named their origin was a workflow's: chat approvals were not listed then.
    review.setdefault("origin", {"kind": "workflow"})
    resume: Json = dict(cast(Json, review.get("resume") or {}))
    return review | {
        "status": d.decision,
        "decidedBy": d.decided_by,
        "decidedAt": d.decided_at,
        "decisionReason": d.reason,
        "option": resume.get("option"),
        "stepUpRef": d.step_up_ref,
    }


@dataclass(frozen=True)
class HeldStep:
    """A waiting thread review's thread and the paused step's payload (the interrupt's value, JSON in the checkpoint),
    as the list read them."""

    thread: ThreadRow
    payload: Mapping[str, JsonValue]


# The list's waiting thread reviews, by review id.
Held = dict[str, HeldStep]


@dataclass(frozen=True)
class ReviewReads:
    """What the review list reads from this service's own tables before any review is built: the waiting graph
    threads with their decisions, the workflow versions they pin, the helpers they wait on, and the engine's review
    steps."""

    threads: list[tuple[Json, Json | None, DecisionOut | None]]
    versions: dict[tuple[str, int], WorkflowDefinition]
    helpers: Helpers
    engine: engine_reviews.RowReads | None


async def read_reviews(rt: Runtime) -> ReviewReads:
    """The local reads that say which tools and teams the reviews name, for a caller that holds one transaction."""
    threads, versions = await _thread_reviews(rt)
    helpers = await helpers_of(rt, [waiting for _, waiting, _ in threads if waiting])
    return ReviewReads(threads, versions, helpers, await engine_reviews.read_rows(rt))


async def ask_outside(rt: Runtime, reads: ReviewReads) -> None:
    """Asks tools-service for each held write's policy, and warms the deadline policy, the tool directory and the team
    names the reviews are worded with, so building them makes none of those calls while a transaction is open. Each
    answer is kept for the request by `one_read_per_tool` and the request-wide directory read; a caller outside the
    first asks again where it builds."""
    tools: set[str] = set()
    teams: set[str] = set()
    for row, waiting, _ in reads.threads:
        if not waiting:
            continue
        if row.get("team_id"):
            teams.add(str(row["team_id"]))
        # A turn that waits on a helper is approved as the helper's change is.
        payload = counted_step(reads.helpers, row, waiting)[1]["payload"]
        if isinstance(payload, dict) and not sent_by_tools(cast(Json, payload)):
            continue
        raw_options: list[object] = list(_get(payload, "options") or [])
        calls: list[object] = [_get(payload, "call"), *(_get(o, "call") for o in raw_options)]
        by_option: Any = _get(payload, "calls") or {}
        calls += list(by_option.values())
        tools |= {str(_get(c, "tool")) for c in calls if _get(c, "tool")}
    if reads.engine is not None:
        tools |= set(reads.engine.tools)
        teams |= {str(run["team_id"]) for run, _ in reads.engine.steps if run.get("team_id")}
    await engine_reviews.ask_policies(rt, sorted(tools))
    await sla_hours(rt)
    await operations(rt)
    for team in sorted(teams):
        await deciding_team(rt, team)


async def read_then_ask(rt: Runtime) -> ReviewReads:
    """`read_reviews` in its own transaction, then `ask_outside` with none open: the first of the two transactions
    a review list or the Overview holds, the second building the reviews from these reads."""
    async with isolation.request_transaction():
        reads = await read_reviews(rt)
    await ask_outside(rt, reads)
    return reads


async def build_reviews(rt: Runtime, reads: ReviewReads) -> tuple[list[Listed], Held]:
    """Every review the selected team may see, each with who it is assigned to. A workflow step is the row
    engine_reviews.all_rows makes, enough to count, filter and page on; `engine_reviews.expand` builds the full review
    of the rows a caller shows. Also each waiting thread review's thread and step payload, so the list says who may
    decide each without reading its thread again."""
    now = datetime.now(UTC)
    out: list[Listed] = []
    held: Held = {}
    threads = reads.threads
    known = await known_for(rt, [(row, step) for row, step, _ in threads if step], reads.helpers, reads.versions)
    for row, waiting, d in threads:
        if waiting:
            out.append(await review_view(rt, row, waiting, now, known))
            held[str(row["id"])] = HeldStep(ThreadRow.model_validate(row), cast(Json, waiting["payload"]))
        elif d is not None:
            out.append(_decided(d))
    # Agent and workflow publish requests are reviews too: one list, counted and filtered with the rest.
    rows = out + await publish_reviews.all_views(rt) + await engine_reviews.build_rows(rt, reads.engine)
    assigned = await _assignees(rt, rows)
    listed: list[Listed] = []
    for r in rows:
        with_who = r.copy()
        with_who["assignee"] = assigned.get(str(r["id"]), r.get("assignee"))
        listed.append(with_who)
    return listed, held


async def all_reviews(rt: Runtime) -> tuple[list[Listed], Held]:
    """`build_reviews` after its reads, for a caller that holds no transaction of its own."""
    return await build_reviews(rt, await read_then_ask(rt))


async def _places(rt: Runtime) -> list[Json]:
    """all_reviews by id and status alone, in its order, for a task's place in its queue: no review is built."""
    threads: list[Json] = [
        {"id": row["id"], "status": "pending" if waiting or d is None else d.decision}
        for row, waiting, d in (await _thread_reviews(rt))[0]
    ]
    published: list[Json] = [{"id": r["id"], "status": r["status"]} for r in await publish_reviews.all_views(rt)]
    return threads + published + await engine_reviews.all_places(rt)


async def _thread_reviews(
    rt: Runtime,
) -> tuple[
    list[tuple[Json, Json | None, DecisionOut | None]],
    dict[tuple[str, int], WorkflowDefinition],
]:
    """Each graph thread that holds a review, with the interrupt it waits on (None once decided) and its decision, of
    the newest `review_list_rows_per_source` threads; their decisions only are read. Also the workflow versions their
    graphs were resolved from, read once for every thread."""
    out: list[tuple[Json, Json | None, DecisionOut | None]] = []
    capped = await ReviewSources(graph_store(rt).engine).threads(rt.settings.review_list_rows_per_source)
    decisions = await _decisions(rt, [t.id for t in capped])
    # A chat's write approval is listed, so a second approver need not be sent a chat link; other agent graph threads
    # take no review here yet.
    threads = [
        r for r in (t.model_dump() for t in capped) if not (is_chat_graph(cast(str, r["graph"])) and not _is_chat(r))
    ]
    # A run marks its thread idle only when it ends with nothing pending (runs.execute), so an idle thread waits on no
    # review and its graph and checkpoint are not read: only its decision, if any, is listed.
    listed = {r["id"] for r in threads if r["status"] != "idle"}
    resolved = await resolve_rows(rt, [t for t in capped if t.id in listed])
    for row in threads:
        d = decisions.get(row["id"])
        # A decision stored with no view of its step has nothing a list row can show, unless it names the helper agent's
        # thread it was made on (_of_short).
        shown = d if d is not None and ("title" in d.review or HELPER in d.review) else None
        if row["status"] == "idle":
            if shown is not None:
                out.append((row, None, shown))
            continue
        graph = resolved.graphs[row["id"]]
        if isinstance(graph, ApiError):
            # A thread whose graph cannot be resolved now (no model configured, a version gone) is left out; the
            # rest of the queue still lists rather than refusing every review.
            log.warning("review_row_skipped", thread=row["id"], graph=row["graph"], error=graph.code)
            continue
        waiting = pending(await graph.aget_state(config(row["id"])))
        if waiting and not (d and d.decision_id == waiting[0]["id"]):
            out.append((row, waiting[0], d))
        elif shown is not None:
            out.append((row, None, shown))
    return out, resolved.versions


async def _assignees(rt: Runtime, rows: Sequence[Listed]) -> dict[str, str]:
    """Who each row is assigned to, by its id, in one read. An open question assigned before questions had ids of their
    own is stored under its run's id, which is read when nothing is stored under the question's."""
    ids = [str(r["id"]) for r in rows]
    older = {
        str(r["id"]): engine_reviews.run_of(str(r["id"]))
        for r in rows
        if r.get("kind") == engine_reviews.QUESTION_KIND and r.get("status") == "pending"
    }
    held = await ReviewAssignments(rt.db).current([*ids, *older.values()])
    return {i: held[at] for i in ids if (at := i if i in held else older.get(i, i)) in held}


async def with_assignee(rt: Runtime, review: Review) -> Review:
    """One review with who it is assigned to now."""
    assigned = await _assignees(rt, [review])
    out = review.copy()
    out["assignee"] = assigned.get(str(review["id"]), review.get("assignee"))
    return out


def _elapsed_minutes(start: str, end: str) -> float:
    a, b = _parse(start), _parse(end)
    return (b - a).total_seconds() / 60 if a and b else 0.0


REVIEW_VIEWS: dict[str, Callable[[Listed], bool]] = {
    # Open and assigned to the caller; list_reviews puts the caller's names in.
    "mine": lambda r: False,
    "open": lambda r: r["status"] in ("pending", "in_review"),
    # A review whose step set no SLA (slaMinutes None) is never overdue.
    "overdue": lambda r: r["status"] in ("pending", "in_review") and cast(float, r.get("slaMinutes") or 0) < 0,
    "resolved": lambda r: r["status"] in ("approved", "rejected", "returned", "withdrawn"),
    "all": lambda r: True,
}


GROUPS = frozenset({"case"})


def by_case(rows: list[Listed]) -> list[Listed]:
    """Rows grouped by case: each case's rows together, the case whose soonest deadline is soonest first, then
    the rows inside a case by their own deadline. A row on no case is its own group. Rows with no deadline (`dueAt`
    is set on workflow steps only) sort last, keeping the order they came in, so the list and the place agree."""
    first: dict[str, int] = {}
    soonest: dict[str, str] = {}
    for i, r in enumerate(rows):
        group = str(r.get("caseId") or r["id"])
        first.setdefault(group, i)
        due = cast(str | None, r.get("dueAt"))
        if due and (group not in soonest or due < soonest[group]):
            soonest[group] = due

    def key(item: tuple[int, Listed]) -> tuple[bool, str, int, bool, str, int]:
        i, r = item
        group = str(r.get("caseId") or r["id"])
        due = cast(str | None, r.get("dueAt"))
        return (group not in soonest, soonest.get(group, ""), first[group], not due, due or "", i)

    return [r for _, r in sorted(enumerate(rows), key=key)]


def _grouped(rows: list[Listed], group: str | None) -> list[Listed]:
    if group is None:
        return rows
    if group not in GROUPS:
        raise ValidationFailed(f"Unknown group {group}; use case.")
    return by_case(rows)


async def list_reviews(
    rt: Runtime,
    *,
    view: str,
    filters: dict[str, list[str]],
    search: str | None,
    page_no: int,
    size: int,
    me: frozenset[str] = frozenset(),
    group: str | None = None,
    teams: list[str],
    approver: Principal | None = None,
    reads: ReviewReads | None = None,
) -> ReviewPage:
    """`me` is every name the caller is recorded by (email, name); Assigned to me lists open reviews assigned to one.
    `group="case"` orders the view by case and names each row's case from `teams`, the teams the caller reads in.
    With `approver`, each row of the page says whether they may decide it now (`canDecide`). `reads` (from
    `read_then_ask`) lets the caller hold one transaction for everything after the outside calls."""
    if view not in REVIEW_VIEWS:
        raise ValidationFailed(f"Unknown view {view}.")

    def mine(r: Listed) -> bool:
        return REVIEW_VIEWS["open"](r) and r.get("assignee") in me

    views = REVIEW_VIEWS | {"mine": mine}
    rows, held = await build_reviews(rt, reads) if reads is not None else await all_reviews(rt)
    counts = {name: sum(1 for r in rows if match(r)) for name, match in views.items() if name != "all"}
    today = datetime.now(UTC).date()
    decided = [r for r in rows if r.get("decidedAt")]
    # A decided row's decidedAt is set (the filter above), so get() reads it as indexing did.
    minutes = sorted(_elapsed_minutes(cast(str, r["createdAt"]), cast(str, r.get("decidedAt"))) for r in decided)
    stats: ReviewStats = {
        "unassigned": sum(1 for r in rows if REVIEW_VIEWS["open"](r) and not r.get("assignee")),
        "medianDecisionMinutes": round(minutes[len(minutes) // 2]) if minutes else 0,
        "medianDecisionTrendMinutes": 0,
        "approvedAsProposedRate": round(sum(1 for r in decided if r["status"] == "approved") / len(decided), 2)
        if decided
        else 0,
        "decidedToday": sum(1 for r in decided if cast(str, r.get("decidedAt"))[:10] == today.isoformat()),
    }
    in_view = [r for r in rows if views[view](r)]
    if search:
        # A typed task's title comes from its task, so a search reads the full reviews it matches against.
        needle = search.lower()
        in_view = await engine_reviews.expand(rt, in_view)
        # The customer and the case's name are matched only where the reader reads them (as_seen_by), so a search is
        # never a way to find a task by a name its reader sees masked; a case of a team they are not in has no name.
        ids = sorted({str(r.get("caseId")) for r in in_view if r.get("caseId")})
        cases = await CaseStore(rt.db).summaries(ids, teams) if ids else {}

        def hit(r: Listed) -> bool:
            if needle in cast(str, r["title"]).lower() or needle in cast(str, r["id"]).lower():
                return True
            if approver is not None and not sees_real_values(approver, r):
                return False
            case = cases.get(str(r.get("caseId")))
            named = [str(r.get("customer") or ""), case.subject if case else ""]
            return any(needle in n.lower() for n in named)

        in_view = [r for r in in_view if hit(r)]
    facets = _facets(in_view, ["risk", "workflowId", "kind", "agentSlug", "status"])
    for column, wanted in filters.items():
        if wanted:
            in_view = [r for r in in_view if str(r.get(column)) in wanted]
    shown = page(_grouped(in_view, group), page_no, size)
    shown["data"] = await engine_reviews.expand(rt, shown["data"])
    if group == "case":
        # One read for the page; a case of a team the caller is not in is left out, so its row has no title.
        ids = sorted({str(r.get("caseId")) for r in shown["data"] if r.get("caseId")})
        named = await CaseStore(rt.db).summaries(ids, teams)
        titled: list[Listed] = []
        for r in shown["data"]:
            with_case = r.copy()
            with_case["caseTitle"] = case.subject if (case := named.get(str(r.get("caseId")))) else None
            titled.append(with_case)
        shown["data"] = titled
    if approver is not None:
        decidable: list[Listed] = []
        for r in shown["data"]:
            decides = await _may_decide(rt, approver, r, held)
            decidable.append(with_rights(approver, r, decides))
        shown["data"] = decidable
    return {
        "data": shown["data"],
        "pagination": shown["pagination"],
        "facets": facets,
        "viewCounts": counts,
        "stats": stats,
    }


def with_rights[R: Listed](viewer: Principal, review: R, can_decide: bool) -> R:
    """`review` with what `viewer` may do with it now, each flag by the check its own route runs, so the More menu
    offers nothing the route then refuses: `canDecide` as given (can_decide); Assign and Reassign (POST /reviews/assign)
    for someone who may decide it and decides reviews in the team they act in, by whether it has an assignee; Return
    (a decision of `returned`) only on a publish request, the one kind that takes it. `viewerApproved`: `viewer` is
    already one of its approvals; who answered otherwise is not, and can still give the same answer."""
    waiting = review.get("status") in ("pending", "in_review")
    assigns = can_decide and waiting and (viewer.team_id or "") in review_teams(viewer)
    approvals = cast(list[object], review.get("approvals") or [])
    rights: Json = {
        "canDecide": can_decide,
        "canAssign": assigns and not review.get("assignee"),
        "canReassign": assigns and bool(review.get("assignee")),
        "canReturn": can_decide and publish_reviews.is_request_id(str(review.get("id") or "")),
        "viewerApproved": viewer.email in approvals,
    }
    # Each kind of review is a different TypedDict; the flags are the same on every one.
    return cast(R, cast(Json, dict(review)) | rights)


async def _may_decide(rt: Runtime, approver: Principal, review: Listed, held: Held) -> bool:
    """can_decide for a listed review: a waiting thread review is checked on the thread row and step the list read,
    as can_decide checks them after reading both again, and on the helper's team its view names; any other review
    asks can_decide."""
    review_id = str(review["id"])
    if review.get("status") not in ("pending", "in_review"):
        return False
    if HELPER_TEAM in review and not may_open_helper(approver, cast(str | None, review.get(HELPER_TEAM))):
        return False
    if review_id not in held:
        return await can_decide(rt, approver, review_id)
    step = held[review_id]
    payload = dict(step.payload)
    try:
        await check_thread_decider(rt, approver, step.thread.model_dump(), payload, held_calls(payload))
    except ApiError:
        return False
    return True


async def queue_place(
    rt: Runtime, review_id: str, view: str = "open", group: str | None = None, reads: ReviewReads | None = None
) -> QueuePlace:
    """Where a review sits in a view, in the order Human Tasks lists it: its position, the total, and the reviews either
    side, so a task's page says "5 of 24" and steps through the queue without the console fetching it."""
    if view not in REVIEW_VIEWS:
        raise ValidationFailed(f"Unknown view {view}.")
    # Overdue reads each review's deadline, which only a built review has; the other views need the id and status.
    if view != "overdue":
        rows = await _places(rt)
    else:
        rows = (await build_reviews(rt, reads))[0] if reads is not None else (await all_reviews(rt))[0]
    ids = [str(r["id"]) for r in _grouped([r for r in rows if REVIEW_VIEWS[view](r)], group)]
    # A run's id names the review it waits on (`<run>:<step>:<iteration>`), as GET /reviews/{id} reads it.
    if review_id not in ids:
        review_id = next((i for i in ids if i.startswith(f"{review_id}:")), review_id)
    if review_id not in ids:
        return {"position": None, "total": len(ids), "previous": None, "next": None}
    at = ids.index(review_id)
    return {
        "position": at + 1,
        "total": len(ids),
        "previous": ids[at - 1] if at > 0 else None,
        "next": ids[at + 1] if at + 1 < len(ids) else None,
    }


ALREADY_DECIDED = "This approval was already decided."


async def drawn_step(rt: Runtime, interrupt: Json, helpers: Helpers | None = None) -> Json:
    """The paused step as a card or a task draws it. A turn that waits on a helper agent stored the helper's step as it
    first paused; the helper may have stopped again, so its step of now, or the one decided last when it waits on none,
    is read: `nested.interruptId` names it, and the change it asks for is put beside it (helper_change). `helpers`:
    `helpers_of` this step, when the caller has read it."""
    helper = nested_thread(interrupt)
    if helper is None:
        return interrupt
    if helpers is None:
        helpers = await helpers_of(rt, [interrupt])
    row, waiting = helpers.get(helper, (None, None))
    if waiting is not None:
        return await _asking(rt, interrupt, await drawn_step(rt, waiting, helpers), row=row)
    d = (await _decisions(rt, [helper])).get(helper)
    return await decided_step(rt, interrupt, _named(d) if d is not None else step_name(interrupt))


def _named(d: DecisionOut) -> str:
    """The name of the step `d` decided, as a card drew it: a helper's, where the thread waited on one."""
    return str(d.review.get(HELPER_APPROVAL) or d.decision_id)


async def decided_step(rt: Runtime, interrupt: Json, name: str) -> Json:
    """`interrupt`, a turn's pause on its helper, brought up to the helper's step `name`, read from the helper's log."""
    return await _asking(rt, interrupt, await _logged_step(rt, str(nested_thread(interrupt)), name), name)


async def _logged_step(rt: Runtime, thread_id: str, name: str) -> Json | None:
    """The step `name` a helper's thread, or a helper of that helper, paused on; None when no log has it."""
    for e in await EventLog(graph_store(rt).engine).for_threads([thread_id]):
        if e.type != "waiting_review":
            continue
        step = cast(Json, e.data)
        below = nested_thread(step)
        if str(step.get("id")) == name:
            return step if below is None else await decided_step(rt, step, step_name(step))
        if below is not None and (found := await _logged_step(rt, below, name)) is not None:
            return await _asking(rt, step, found)
    return None


async def _asking(rt: Runtime, interrupt: Json, step: Json | None, name: str = "", *, row: Json | None = None) -> Json:
    """`interrupt`, a turn's pause on its helper, brought up to the helper's `step`, or only to its `name` when the
    step cannot be read. `row`: the helper's thread, when the caller has read it."""
    payload = cast(Json, interrupt["payload"])
    nested = cast(Json, payload["nested"])
    change = (step and change_in(step)) or await _change_of(rt, str(nested.get("threadId")), step, row)
    named: Json = {**nested, "interruptId": step_name(step) if step is not None else name}
    return {**interrupt, "payload": {**payload, "nested": named, CHANGE: cast(Json, change)}}


async def _change_of(rt: Runtime, thread_id: str, step: Json | None, row: Json | None = None) -> HelperChange:
    """The change the helper on `thread_id` asks for at `step`, in the words a call of its own would have. A step that
    cannot be read is still said to be the helper's, without a tool's own name. `row`: its thread, when already read."""
    if row is None:
        found = await graph_store(rt).thread_row(thread_id)
        row = found.model_dump() if found is not None else {}
    meta = narrow.an_object(row.get("meta") or {}, "thread meta")
    held = cast(Json, step["payload"]) if step is not None else {}
    call: Json = {"tool": held.get("tool"), "input": held.get("input")}
    said = named = None
    if call["tool"]:
        said = await describe_call(rt, call, currency=currency_of(call["input"]), money_key=_money_key(call))
        # Worded without its inputs, so the label holds none of their values.
        named = await describe_call(rt, {**call, "input": {}}, currency=None, money_key=None)
    definition = rt.catalog.tool(str(call["tool"]))
    # By its id: `calledByName` is the agent the asking conversation is kept under, another one after a hand-over.
    asker = rt.catalog.agent_in_flight(str(meta.get("calledBy") or ""))
    return {
        "by": str(meta.get("agentName") or "A helper agent"),
        "asker": asker.name if asker is not None else str(meta.get("calledByName") or "this agent"),
        "team": cast(str | None, meta.get("agentTeamId") or row.get("team_id")),
        "app": str(held.get("server") or ""),
        "risk": definition.approval.risk if definition and definition.approval else "high",
        "label": named["label"] if named else "A change",
        "consequence": said["consequence"] if said else None,
        "fields": said["fields"] if said else [],
    }


def step_name(step: Json) -> str:
    """What a decision names a drawn step by (`approvalId`): its own id, or the helper's step it stands for."""
    if nested_thread(step) is None:
        return str(step.get("id"))
    return str(cast(Json, cast(Json, step["payload"])["nested"]).get("interruptId"))


def _changed() -> Conflict:
    return Conflict(ALREADY_DECIDED, code="approval_changed")


async def check_latest(rt: Runtime, thread_id: str, approval_id: str, waiting: list[Json]) -> None:
    """Refuses an `approval_id` that is not the thread's latest approval: the step it waits on, else the one decided."""
    if waiting:
        latest = {str(waiting[0]["id"])}
    else:
        d = (await _decisions(rt, [thread_id])).get(thread_id)
        latest = {d.decision_id, cast(str, d.review.get(HELPER_APPROVAL))} if d else set[str]()
    if approval_id not in latest:
        raise _changed()


def _check_same(
    recorded: DecisionOut, decision: str, inputs: Json | None, amount: float | None, reason: str | None
) -> None:
    """A repeat of what a step was decided with passes; another decision is refused with what it was, and the same
    choice with other values is refused too, so nobody is told theirs were used."""
    resume = cast(Json, recorded.review.get("resume") or {})
    option = resume.get("option")
    if recorded.decision != decision and not (option and option == decision):
        raise Conflict(f"This review was already decided: {option or recorded.decision}.", code="already_decided")
    offered = [o for o in narrow.entries(recorded.review.get("options")) if isinstance(o, dict)]
    chosen = next((o for o in offered if option and o.get("name") == option), None)
    if chosen is None or not resume.get("call") or not (decision == option or inputs or amount is not None):
        return
    try:
        same = answer_hash(resume) == answer_hash({**resume, "call": option_call(chosen, inputs, amount, reason)})
    except ValidationFailed:
        same = False
    if not same:
        raise Conflict(OTHER_VALUES, code="already_decided")


async def get_review(rt: Runtime, thread_id: str) -> Review:
    """One thread's review, chat-agent threads included: decide serves every review-owned interrupt. A publish
    request's id (AGP-…, WFP-…) answers with that request."""
    if publish_reviews.is_request_id(thread_id):
        return await publish_reviews.get(rt, thread_id)
    if engine_reviews.is_engine_id(thread_id):
        return await engine_reviews.get(rt, thread_id)
    row, step, d = await _thread_step(rt, thread_id)
    if step is not None:
        return await review_view(rt, row, step, datetime.now(UTC))
    assert d is not None
    return _decided(d)


async def _thread_step(rt: Runtime, thread_id: str) -> tuple[Json, Json | None, DecisionOut | None]:
    """A graph thread's row, the step it waits on (None once decided) and its decision; not found when it holds no
    review."""
    found = await graph_store(rt).thread_row(thread_id)
    if found is None:
        raise NotFound("Review")
    row = found.model_dump()
    _, graph = await resolve(rt, thread_id)
    waiting = pending(await graph.aget_state(config(thread_id)))
    d = (await _decisions(rt, [thread_id])).get(thread_id)
    if waiting and not (d and d.decision_id == waiting[0]["id"]):
        return row, waiting[0], d
    if d is not None:
        return row, None, d
    raise NotFound("Review")


async def review_for(rt: Runtime, approver: Principal, thread_id: str) -> Review:
    """`get_review` with who it is assigned to and whether `approver` may decide it now (`canDecide`). A graph thread's
    review takes two transactions: the thread and its step, then, once tools-service has answered with none open, the
    review built from them."""
    if publish_reviews.is_request_id(thread_id) or engine_reviews.is_engine_id(thread_id):
        review = await with_assignee(rt, await get_review(rt, thread_id))
        waiting = review.get("status") in ("pending", "in_review")
        return with_rights(approver, review, waiting and await can_decide(rt, approver, str(review["id"])))
    async with isolation.request_transaction():
        row, step, d = await _thread_step(rt, thread_id)
        if step is None:
            assert d is not None
            return with_rights(approver, await with_assignee(rt, _decided(d)), False)
        helpers = await helpers_of(rt, [step])
    await ask_outside(rt, ReviewReads([(row, step, d)], {}, helpers, None))
    async with isolation.request_transaction():
        known = await known_for(rt, [(row, step)], helpers)
        review = await with_assignee(rt, await review_view(rt, row, step, datetime.now(UTC), known))
        held = {str(row["id"]): HeldStep(ThreadRow.model_validate(row), cast(Json, step["payload"]))}
        return with_rights(approver, review, await _may_decide(rt, approver, review, held))


async def decide(
    rt: Runtime,
    approver: Principal,
    thread_id: str,
    *,
    decision: str,
    reason: str | None,
    step_up_token: str | None,
    amount: float | None = None,
    inputs: Json | None = None,
    for_chat: bool = False,
    approval_id: str | None = None,
    skip_stale: bool = False,
) -> Review:
    """Decides as `approver`, from the teams where they hold reviews.decide (any team for dev); a write whose app
    asks before changes is decided by the person who asked instead, and `for_chat` (their "Allow for this chat")
    is kept for the chat. Records the decision,
    then resumes the thread with it. See the module docstring for the retry contract. A publish request's id is decided
    under the publish rules instead (publish_reviews.decide).

    `approval_id` names the step the caller means (step_name). A step that is neither the one waiting nor the one
    last decided is refused, after "not found" and before who may decide it. `skip_stale` (a bulk call) refuses a repeat
    too once the thread waits on another step, since the row it was picked from no longer shows that.

    A step that offers `options` (a levy case: hold, flag) is decided by one of them: the decision is recorded as
    approved with the option beside it, `inputs` (validated against the option's declaration) complete its call, and
    the token is minted for that call alone. `amount` is the console's shorthand for the one input so named."""
    if publish_reviews.is_request_id(thread_id):
        return await publish_reviews.decide(rt, approver, thread_id, decision=decision, reason=reason)
    if engine_reviews.is_engine_id(thread_id):
        return await engine_reviews.decide(
            rt,
            approver,
            thread_id,
            decision=decision,
            reason=reason,
            step_up_token=step_up_token,
            inputs=inputs,
            amount=amount,
        )
    from .routers.reviews import record_approval  # noqa: PLC0415 - the router imports this module

    store = graph_store(rt)
    found = await store.thread_row(thread_id)
    if found is None:
        raise NotFound("Review")
    row = found.model_dump()
    _, graph = await resolve(rt, thread_id)
    waiting = pending(await graph.aget_state(config(thread_id)))
    if waiting and (helper := nested_thread(waiting[0])) is not None:
        # The turn waits on a helper agent's call: the decision is the helper's, under the helper's checks, and this
        # turn goes on once the helper has answered (_carry_up).
        return await decide(
            rt,
            approver,
            helper,
            decision=decision,
            reason=reason,
            step_up_token=step_up_token,
            amount=amount,
            inputs=inputs,
            for_chat=for_chat,
            approval_id=approval_id,
            skip_stale=skip_stale,
        )
    recorded = (await _decisions(rt, [thread_id])).get(thread_id)
    # A step that was decided is named by its own id, and a turn that went on after its helper also by the helper's.
    repeated = (
        approval_id is not None
        and recorded is not None
        and approval_id in (recorded.decision_id, recorded.review.get(HELPER_APPROVAL))
    )
    if approval_id and not repeated and (not waiting or approval_id != waiting[0]["id"]):
        raise _changed()
    if not waiting or repeated or (recorded and recorded.decision_id == waiting[0]["id"]):
        if recorded is None:
            raise Conflict("This thread is not waiting for a decision.", code="run_not_waiting")
        # A repeat is answered, and a decision left waiting resumed, only for someone who may decide the step: the
        # paused step while it waits, else what the decision recorded of it (none on older decisions: the team rule).
        current = waiting and recorded.decision_id == waiting[0]["id"]
        if skip_stale and repeated and waiting and not current:
            raise _changed()
        step = cast(Json, waiting[0]["payload"]) if current else cast(Json, recorded.review.get(DECIDED_STEP) or {})
        asked = None if current else cast(str | None, step.get("requester"))
        await check_thread_decider(rt, approver, row, step, [], requester=asked)
        if decision != "rejected":
            require_sight(approver, await _decided_thread(rt, row, recorded))
        _check_same(recorded, decision, inputs, amount, reason)
        # "Allow for this chat" on a card approved elsewhere: the choice is kept for this chat too.
        if for_chat and recorded.decision == "approved" and step.get("ask_first") and step.get("tool"):
            await graph_store(rt).allow_tool(thread_id, str(step["tool"]), now=now_iso())
        if recorded.resumed_at is None and current:
            await _resume(rt, thread_id, recorded)
        elif not waiting:
            await _carry_up(rt, thread_id, recorded)
        return await get_review(rt, thread_id)

    interrupt = waiting[0]
    # The checkpoint's value as it is: held_calls and the decider read it unchecked.
    payload = cast(ThreadPayload, interrupt["payload"])
    try:
        declared = await resolved_options(rt, row, payload)
    except OptionsUnresolved as e:
        raise ValidationFailed(f"This review cannot be decided: {e}") from e
    payload = cast(ThreadPayload, {**payload, "options": declared})
    names = [str(o["name"]) for o in declared]
    if not names and (inputs or amount is not None):
        raise Unprocessable("This step takes no inputs.")
    if names and decision not in names:
        raise ValidationFailed(f"This review is decided with one of: {', '.join(names)}.")
    if not names and decision not in ("approved", "rejected"):
        raise ValidationFailed("A workflow review is approved or rejected; returning it is not supported.")
    # The call this decision authorises: the option's own, or the step's one call when approved.
    option = decision if names else None
    chosen = next((o for o in declared if o["name"] == option), None)
    call: Json | None = (
        option_call(chosen, inputs, amount, reason)
        if chosen
        else (cast(Json | None, payload.get("call")) if decision == "approved" else None)
    )
    recorded_as = "approved" if option else decision
    # An approval is checked against the call it sends; a rejection against every write the step holds.
    await check_thread_decider(rt, approver, row, payload, [call] if call else held_calls(cast(Json, payload)))
    if recorded_as == "approved":
        require_sight(approver, row)
    # Recorded on the decision only once verified: a token sent where none was needed proves nothing.
    verified_step_up: str | None = None
    # The chosen call's policy decides the step-up, not the step's other options (a flag's note asks for none).
    if call and (
        workspace_step_up(approver) or await _needs_step_up(rt, cast(Json, {**payload, "call": call, "options": []}))
    ):
        require_step_up(rt, approver.email, step_up_token)
        verified_step_up = step_up_ref(step_up_token)
    resume: Json = {"decision": recorded_as}
    if option:
        resume["option"] = option
    if reason:
        resume["reason"] = reason
    if step_up_token:
        resume["step_up_token"] = step_up_token
    if for_chat and recorded_as == "approved" and payload.get("ask_first"):
        resume["for_chat"] = True
    if call and option:
        resume["call"] = call
    approved_by: list[str] = []
    if call and rt.gateway and sent_by_tools(payload):
        approval = await record_approval(
            rt,
            approver,
            thread_id,
            step_up_token,
            call=call,
            review=str(interrupt["id"]),
            option=chosen,
            held=held_steps(cast(Json, payload)),
            reason=reason,
        )
        if approval["approvalToken"] is None:
            # Named by the step approved: the other approver may have completed it, and the turn stopped again, by now.
            counted: Json = {"status": "in_review", "approvalId": interrupt["id"]}
            # Read before the decision is looked up: a thread moves to another step only once this one is decided.
            view = cast(Json, await get_review(rt, thread_id))
            other = (await ReviewStore(store.engine).decisions_of(thread_id)).get(str(interrupt["id"]))
            if other is None:
                return view | counted
            _check_same(other, decision, inputs, amount, reason)
            return _decided(other)
        resume["approval_token"], approved_by = approval["approvalToken"], approval["approvers"]
    review = cast(Json, await review_view(rt, row, interrupt, datetime.now(UTC)))
    review.pop(ANSWERS, None)
    # Those who approved the call that is sent, whatever anyone else answered before.
    review["approvals"] = cast(JsonList, approved_by)
    # Recorded before the resume: the decision stands even if the resume fails, and a retry resumes once.
    first = await ReviewStore(store.engine).record_decision(
        thread_id,
        cast(str, interrupt["id"]),
        decision=recorded_as,
        reason=reason,
        by=approver.email,
        review={**review, "resume": resume, DECIDED_STEP: _decider_fields(row, cast(Json, payload))},
        step_up_ref=verified_step_up,
    )
    recorded = (await ReviewStore(store.engine).decisions_of(thread_id))[str(interrupt["id"])]
    if not first:
        # Someone decided this step after it was read above. Their decision stands and is being carried out.
        _check_same(recorded, option or recorded_as, inputs, amount, reason)
        raise Conflict("This decision is already being sent.", code="run_active")
    await EventLog(store.engine).append(
        thread_id=thread_id,
        team_id=row["team_id"],
        run_id=None,
        type_="decided",
        data={"decision": recorded_as, "option": option, "decisionId": interrupt["id"], "decidedBy": approver.email},
    )
    await _resume(rt, thread_id, recorded)
    return await get_review(rt, thread_id)


async def check_thread_decider(
    rt: Runtime,
    approver: Principal,
    row: Json,
    payload: ThreadPayload | Json,
    calls: Sequence[object],
    *,
    requester: str | None = None,
) -> None:
    """Who may decide a paused thread step: a reviewer or admin of the thread's team, whatever the writes it decides
    (`calls`) are, never the workflow itself, and not who asked for it unless they hold Approvals decide in the
    thread's team. `requester`: who asked for a step decided before, as its decision recorded it; for a waiting step
    the thread says."""
    del calls
    team = str(row["team_id"])
    if (asker := asker_of(row, payload, requester=requester)) is not None:
        # "Ask the person" is a confirmation: the asker alone answers it, whatever roles they hold and whether or not
        # they hold Approvals decide. Nobody else may answer for them.
        require_asker(approver, asker, what="this")
        return
    require_reviews_decide(review_teams(approver), team, "this review")
    if payload.get("reviewer_role"):
        can(
            caller_of(approver),
            "reviews",
            "decide",
            team=team,
            from_any_team=True,
            role=str(payload.get("reviewer_role")),
            what="this review",
        )
    asked_by = [requester or requester_of(row, payload), f"workflow:{row.get('graph')}"]
    require_not_own(approver, asked_by, team=team, what="this")


async def can_decide(rt: Runtime, approver: Principal, review_id: str) -> bool:
    """reviews/decide for the caller on a review waiting now, by the checks its decision route runs."""
    try:
        if publish_reviews.is_request_id(review_id):
            req = await registry(rt).request(review_id)
            await publish_reviews.require_publish_decider(rt, req, approver)
            return req.status == "pending"
        if engine_reviews.is_engine_id(review_id):
            await engine_reviews.check_decider(rt, approver, review_id)
            return True
        found = await graph_store(rt).thread_row(review_id)
        if found is None:
            return False
        row = found.model_dump()
        waiting = pending(await (await resolve(rt, review_id))[1].aget_state(config(review_id)))
        if not waiting:
            return False
        # The checkpoint's value as it is: held_calls and the decider read it unchecked.
        payload = cast(Json, waiting[0]["payload"])
        await check_thread_decider(rt, approver, row, payload, held_calls(payload))
        asked = _asked_step(await helpers_of(rt, waiting[:1]), row, waiting[0])
        if asked is None:
            return False
        require_sight(approver, asked[0])
    except ApiError:
        return False
    return True


# Helper threads by id, each with the step it waits on, None when it waits on none. One that cannot be read now (not
# the caller's, no graph) is left out.
Helpers = dict[str, tuple[Json, Json | None]]


async def helpers_of(rt: Runtime, interrupts: Iterable[Json]) -> Helpers:
    """The helpers the paused steps `interrupts` wait on, and the ones those wait on: their threads in one statement per
    level, however many steps there are."""
    found: Helpers = {}
    asked = {helper for i in interrupts if (helper := nested_thread(i)) is not None}
    while asked:
        rows = await graph_store(rt).threads_named(sorted(asked))
        graphs = (await resolve_rows(rt, rows)).graphs
        asked = set[str]()
        for row in rows:
            graph = graphs[row.id]
            if isinstance(graph, ApiError):
                continue
            waiting = pending(await graph.aget_state(config(row.id)))
            found[row.id] = (row.model_dump(), waiting[0] if waiting else None)
            below = nested_thread(waiting[0]) if waiting else None
            if below is not None and below not in found:
                asked.add(below)
    return found


def counted_step(helpers: Helpers, row: Json, interrupt: Json) -> tuple[str, Json]:
    """The thread and the step whose approvals count for `interrupt`, a pause of the thread `row`: the helper's where
    the turn waits on one (_asked_step), its own when the helper's cannot be read."""
    thread, step = _asked_step(helpers, row, interrupt) or (row, interrupt)
    return str(thread["id"]), step


def _asked_step(helpers: Helpers, row: Json, interrupt: Json) -> tuple[Json, Json] | None:
    """The thread whose own call `interrupt`, a pause of the thread `row`, asks for, and its step: the one a decision
    lands on, a helper's where the turn waits on one. None when that helper cannot be read."""
    while (helper := nested_thread(interrupt)) is not None:
        if helper not in helpers:
            return None
        row, waiting = helpers[helper]
        if waiting is None:
            break
        interrupt = waiting
    return row, interrupt


async def _decided_thread(rt: Runtime, row: Json, recorded: DecisionOut) -> Json:
    """The thread whose own call `recorded`, a decision on the thread `row`, was made for, followed through each helper
    it was carried up from: `_asked_step`'s thread, once the step is decided."""
    decided: DecisionOut | None = recorded
    while decided is not None and (helper := cast(str | None, decided.review.get(HELPER))):
        found = await graph_store(rt).thread_row(helper)
        if found is None:
            raise NotFound("Review")
        row = found.model_dump()
        decided = (await _decisions(rt, [helper])).get(helper)
    return row


def option_call(option: Json, inputs: Json | None, amount: float | None, reason: str | None) -> Json:
    """The call behind a chosen option, with the reviewer's inputs applied and validated against the option's
    declaration (option_inputs.apply_inputs). `amount` fills the one declared input so named, as the console sends it;
    it is refused when the option declares no such input. The decision's own `reason` fills a required input named
    `reason` that has no value yet, since a typed task asks for the reason once and sends it with the decision. An
    optional one, or one the call already holds, is left as the step declared it."""
    given: Json = dict(inputs or {})
    asks = [cast(Json, d) for d in cast(JsonList, option.get("inputs") or []) if cast(Json, d).get("name") == "reason"]
    held = cast(Json, cast(Json, option.get("call") or {}).get("input") or {})
    if reason and any(d.get("required") for d in asks) and is_blank(held.get("reason")):
        given.setdefault("reason", reason)
    if amount is not None:
        raw_declared: JsonList = list(cast(JsonList, option.get("inputs") or []))
        declared_inputs: list[Json] = [dict(cast(Json, d)) for d in raw_declared]
        named = [str(d["name"]) for d in declared_inputs if str(d["name"]).replace("_", "").casefold() == "amount"]
        if not named:
            raise ValidationFailed(f"The {option.get('name')} option takes no amount.")
        given.setdefault(named[0], float(amount))
    return apply_inputs(option, given)


async def _resume(
    rt: Runtime, thread_id: str, recorded: DecisionOut, *, first: Callable[[], Awaitable[None]] | None = None
) -> None:
    """The thread goes on with `recorded`. `first` runs once the thread is held and still waits, so a stop after it
    leaves a lease for the sweeper to find."""
    store, leases = graph_store(rt), rt.leases
    assert leases is not None
    attempt = recorded.attempts + 1
    run_id = f"run_{recorded.decision_id[:24]}_{attempt}"
    resume = dict(cast(Json, recorded.review["resume"]))
    try:
        generation = await leases.acquire(thread_id, run_id)
    except LeaseHeldError as e:
        raise Conflict(
            "A run is active on this thread; the decision is recorded and resumes after it.", code="run_active"
        ) from e
    # Under the lease: resume only while the decided step is the one that waits.
    try:
        row, graph = await resolve(rt, thread_id)
        waiting = pending(await graph.aget_state(config(thread_id)))
        if not waiting or waiting[0]["id"] != recorded.decision_id:
            await leases.release(thread_id, run_id)
            return
        if first is not None:
            await first()
        reviews = ReviewStore(store.engine)
        await reviews.update_decision(thread_id, recorded.decision_id, attempts=attempt, run_id=run_id)
        started = await store.start_run(
            run_id, thread_id, "resume", now_iso(), {"resume": resume}, generation=generation
        )
    except BaseException:
        # A decision carried from a helper has nobody who sends it again: its lease stays for the sweeper (carry_on).
        if first is None:
            await leases.release(thread_id, run_id)
        raise
    if not started:
        await leases.release(thread_id, run_id)
        raise Conflict("That resume is already running.", code="run_active")
    await store.set_thread_status(thread_id, "busy", now_iso(), generation=generation)
    status = "error"
    from . import chat_frames  # noqa: PLC0415 - chat_frames draws cards through this module

    events = execute(rt, row, graph, graph_input=Command(resume=resume), run_id=run_id, kind="resume")
    if chat_frames.is_conversation(row):
        # The reply the decision lets go on is logged as chat frames, so a reader reattached to this run sees it.
        events = chat_frames.resume_frames(rt, thread_id, run_id, events)
    async for e in events:
        if e["event"] == "end":
            status = cast(Json, e["data"])["status"]
    if status in ("done", "interrupted"):
        await reviews.update_decision(thread_id, recorded.decision_id, resumed_at=now_iso())
    if status in ("done", "error"):
        # A helper that failed has ended too: the turn that asked it reads that and answers.
        await _carry_up(rt, thread_id, recorded)


def nested_thread(interrupt: Json) -> str | None:
    """The helper thread a paused turn waits on (the kernel's Interrupt.nested); None for a turn's own call."""
    nested = cast(Json, interrupt.get("payload") or {}).get("nested")
    return str(cast(Json, nested).get("threadId") or "") or None if isinstance(nested, dict) else None


async def _carry_up(rt: Runtime, thread_id: str, recorded: DecisionOut) -> None:
    """The turn that asked a helper agent goes on once the helper has ended after `recorded`, its decision. The asking
    thread gets the decision as it was made, with that thread's own review; what its turn is told is only to go on, so
    its call reads the helper's answer. Safe to repeat: the decision is written once and the turn goes on once."""
    store = graph_store(rt)
    helper = await store.thread_row(thread_id)
    parent_id = helper.meta_object().get("parentThreadId") if helper is not None else None
    if helper is None or not helper.meta_object().get("calledBy") or not parent_id:
        return
    parent_id = str(parent_id)
    row, graph = await resolve(rt, parent_id)
    waiting = pending(await graph.aget_state(config(parent_id)))
    if not waiting or nested_thread(waiting[0]) != thread_id:
        return
    if helper.status == "busy" or pending(await (await resolve(rt, thread_id))[1].aget_state(config(thread_id))):
        return  # the helper works on, or paused again: the asking turn waits for its end
    decision_id = cast(str, waiting[0]["id"])
    earlier = (await _decisions(rt, [parent_id])).get(parent_id)
    if earlier is not None and earlier.decision_id != decision_id:
        earlier = None
    try:
        view: Json = cast(Json, await review_view(rt, row, waiting[0], datetime.now(UTC)))
    except ApiError as e:
        # The helper has answered, so the turn goes on; the list shows the decision in its short form (_of_short).
        log.warning("review_view_skipped", thread=parent_id, error=e.code)
        view = {}
    # Who may decide it is the helper's rule, for a repeat too.
    own: Json = {
        HELPER: thread_id,
        # The name the card drew: the step of the deepest helper.
        HELPER_APPROVAL: _named(recorded),
        DECIDED_STEP: recorded.review.get(DECIDED_STEP) or {},
        # The people who approved the helper's change.
        **{k: recorded.review[k] for k in ("approvals", "approvalsNeeded") if k in recorded.review},
    }
    carried = earlier or recorded.model_copy(
        update={
            "decision_id": decision_id,
            "review": view | {"resume": {"decision": "approved"}} | own,
            "attempts": 0,
        }
    )

    async def copied() -> None:
        if await ReviewStore(store.engine).record_decision(
            parent_id,
            decision_id,
            decision=recorded.decision,
            reason=recorded.reason,
            by=recorded.decided_by,
            review=carried.review,
            step_up_ref=recorded.step_up_ref,
        ):
            await EventLog(store.engine).append(
                thread_id=parent_id,
                team_id=row["team_id"],
                run_id=None,
                type_="decided",
                data={
                    "decision": recorded.decision,
                    "option": None,
                    "decisionId": decision_id,
                    "decidedBy": recorded.decided_by,
                },
            )

    try:
        await _resume(rt, parent_id, carried, first=copied)
    except Conflict as e:
        # Another process carries the same decision, or a run holds the thread: the turn goes on with that run, or
        # stays open to the same decision.
        log.info("carried_decision_waits", thread=parent_id, helper=thread_id, reason=e.code)


async def carry_on(rt: Runtime, thread_id: str) -> str | None:
    """After a run of `thread_id` that another process left was taken over (sweeper.recover): when it was a helper
    agent's, or a turn that waits on one, the asking turn goes on with the helper's recorded decision. Returns the run
    the thread itself went on in, if it did."""
    before = (await _decisions(rt, [thread_id])).get(thread_id)
    _, graph = await resolve(rt, thread_id)
    waiting = pending(await graph.aget_state(config(thread_id)))
    helper = (nested_thread(waiting[0]) if waiting else None) or thread_id
    if (recorded := (await _decisions(rt, [helper])).get(helper)) is not None:
        await _carry_up(rt, helper, recorded)
    own = (await _decisions(rt, [thread_id])).get(thread_id)
    return own.run_id if own is not None and own.run_id != (before.run_id if before else None) else None
