"""Workflow runner reviews in the Reviews facade (hitl_facade), beside v1 thread reviews and publish requests.

A v2 run waiting on a human review step is listed as a `Review` whose id is the run id; deciding it writes a resume
work row (deduplicated per run, node and iteration) that a worker picks up. Nothing here touches graph_threads or a
v1 graph: v1 reviews are listed exactly as before, and with no engine run waiting this adds nothing to the list.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, NotRequired, TypedDict, cast

from ops_access import can
from ops_agents.activities.tools import input_name
from ops_contracts.field_values import required_empty
from ops_engine.definition import ACCOUNT_CONNECTED, Finisher, finished_by
from ops_engine.store import RUN_PREFIX, DefinitionRow, DefinitionStore, RunStore
from ops_policy import input_hash
from ops_service_kit.errors import Conflict, Forbidden, NotFound, ValidationFailed
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import an_object, entries, json_list, json_object
from ops_store.documents import stored
from ops_store.retry import try_again

from ..store.cases import CaseNotFound, CaseStore
from ..store.engine import DatabaseError, EngineTransactions
from ..store.events import EventLog
from ..store.reviews import ReviewStore
from ..store.tenancy import NoTenantError, current_team
from ..task_types import ChoiceParts
from .acting_for import person_of
from .auth import (
    Principal,
    caller_of,
    require_not_own,
    require_reviews_decide,
    require_step_up,
    require_team_account_use,
    review_teams,
    workspace_step_up,
)
from .deps import Runtime
from .engine_resume import (
    REQUEST_REVOKED,
    TOO_LATE,
    TimeLimitPassedError,
    enqueue_resume,
    finishers,
    limit_passed,
    resumed,
    withdraw_resume,
)
from .engine_runs import starters_of
from .legacy_tasks import NOT_READ, legacy_task
from .option_inputs import held_calls, held_steps, is_blank
from .platform_policies import PolicyUnread
from .review_answers import (
    ANSWERS,
    OTHER_VALUES,
    Answer,
    Answers,
    Said,
    agreed,
    answer_hash,
    answers_of,
    changed_inputs,
    changed_records,
    tell,
    typed_inputs,
)
from .review_sla import sla_hours
from .review_text import CallWords, currency_of, describe_call, question, requester, source_file, under_choice
from .task_type_seeds import task_type_store
from .task_view import TaskReads, typed_task
from .team_names import deciding_team
from .tool_access import WritePolicy, policy_of

if TYPE_CHECKING:
    from .agent_registry import ReviewPolicy
    from .hitl_facade import Listed

log = get_logger("ops_agents.api.engine_reviews")


# The stored shapes below are read with `ops_store.documents.stored`, which keeps keys they do not name, so a `waiting`
# document read, changed and written back keeps what it held. Runs waiting now were paused by earlier releases, so
# every key is optional and holds any JSON: a value of another type reads as the views read it (often as nothing)
# instead of refusing the task, which would hide it from the Reviews list.


class ProposedCall(TypedDict, total=False):
    """A write a review step approves (ops_engine compiler.write_call): its operation, its input (the workflow's data)
    and the step key its approval binds to."""

    tool: JsonValue
    input: JsonValue
    step: JsonValue


class ReviewOption(TypedDict, total=False):
    """One choice a review step offers (compiler.review_open): its name and label, and the write it approves with the
    inputs an approver may change."""

    name: JsonValue
    label: JsonValue
    call: JsonValue
    inputs: JsonValue


class ReviewPayload(TypedDict, total=False):
    """What a paused step waits with: a review (compiler.review_open) or a wait for outside work such as a person
    connecting an account (compiler's external wait). `draft`, `params` and `editable.value` are the workflow's own
    data."""

    kind: JsonValue
    node: JsonValue
    review_id: JsonValue
    step_id: JsonValue
    iteration: JsonValue
    title: JsonValue
    draft: JsonValue
    openedAt: JsonValue
    onTimeout: JsonValue
    slaHours: JsonValue
    remindEveryHours: JsonValue
    reviewerRole: JsonValue
    notDecidedBy: JsonValue
    requestedBy: JsonValue
    editable: JsonValue
    call: JsonValue
    taskType: JsonValue
    params: JsonValue
    options: JsonValue
    event: JsonValue
    key: JsonValue
    app: JsonValue
    connectionId: JsonValue
    appId: JsonValue
    teamAccount: JsonValue
    timeoutSeconds: JsonValue
    resume: JsonValue


class Waiting(TypedDict, total=False):
    """A waiting run's `waiting` column (ops_engine worker._waiting): the paused node and pass, the interrupt and the
    step's payload."""

    node: JsonValue
    iteration: JsonValue
    interruptId: JsonValue
    payload: JsonValue


class Decision(TypedDict, total=False):
    """What a decision resumes the step with (its resume work row's `resume`), as `decide` and `run_as_team_account`
    write it and compiler.review_open reads it."""

    decision: JsonValue
    option: JsonValue
    confirmed: JsonValue
    inputs: JsonValue
    reason: JsonValue
    by: JsonValue
    edited: JsonValue
    call: JsonValue
    approval: Approval | JsonValue
    teamAccount: JsonValue
    event: JsonValue


class ResumeRow(TypedDict, total=False):
    """A resume work row's payload (engine_resume.enqueue_resume): the decision, the step's payload it decided, when,
    and the interrupt it answered."""

    resume: JsonValue
    payload: JsonValue
    at: JsonValue
    interruptId: JsonValue


WAITING = stored(Waiting)
PAYLOAD = stored(ReviewPayload)
OPTION = stored(ReviewOption)
CALL = stored(ProposedCall)
DECISION = stored(Decision)
RESUME_ROW = stored(ResumeRow)


class Approval(TypedDict):
    """The recorded approvals a decision rests on; the worker mints the call's token from them."""

    step: str
    tool: str
    inputHash: str
    approvers: list[str]


class ConnectWait(TypedDict):
    """The app a paused step waits for a person to connect."""

    app: str
    connectionId: JsonValue
    appId: JsonValue
    teamAccount: bool


class ConnectView(ConnectWait):
    """A connect wait with the person whose account it waits for."""

    person: str | None


class Deadline(TypedDict):
    sla: str
    onTimeout: str
    dueAt: str | None
    minutes: int | None


class TypedFields(TypedDict):
    customer: str
    amount: float | None
    currency: str | None
    proposal: str


class Citation(TypedDict):
    page: JsonValue
    quote: JsonValue
    # How the value sits on the page, as documents-service records it (a drawn mark, a form field) and the form field's
    # name; absent on a read stored without them.
    kind: NotRequired[str]
    name: NotRequired[str]


class ReadSides(TypedDict):
    """What each reader read and what the judge chose (documents-service's `reads` for this field)."""

    first: JsonValue
    second: JsonValue
    judge: JsonValue
    doubts: list[str]


class ReadRow(TypedDict):
    """One row of a list field: where it was read from and its cells, each scored as a field is."""

    page: JsonValue
    quote: JsonValue
    cells: dict[str, ReadField]


class ReadField(TypedDict):
    """One extracted field of a record as a person checks it: a leaf (a value and its citation), a group (`fields`) or
    a list (`rows`). The keys documents-service marks it with (`status`, `reason`, `source`, `located`, `reads`) are
    there only when it wrote them, so a read stored before them reads as it did."""

    value: JsonValue
    extractedValue: JsonValue
    confidence: float | None
    needsReview: bool
    citation: Citation | None
    boxes: JsonList
    # Where the field sits in the record (`bill_to.name`, `lines[2].amount`), the form documents-service names it by.
    path: str
    status: NotRequired[str]
    reason: NotRequired[str]
    source: NotRequired[str]
    located: NotRequired[str]
    reads: NotRequired[ReadSides]
    fields: NotRequired[dict[str, ReadField]]
    rows: NotRequired[list[ReadRow]]
    bySource: NotRequired[Json]
    conflict: NotRequired[bool]


class ReadRecord(TypedDict):
    values: Json
    fields: dict[str, ReadField]


class SchemaField(TypedDict):
    key: str
    label: str
    type: str
    required: bool
    keyField: bool
    # The fields of a group, or the columns of a list.
    fields: NotRequired[list[SchemaField]]


class ReadReason(TypedDict):
    """Why no model reply answered a read (documents-service's `reason`): the words a person is told, the ending that
    caused it and how many times the model was asked."""

    code: str
    message: str
    cause: str | None
    tries: int | None
    details: JsonValue


class ReadView(TypedDict):
    """An Extract from file result as people read it (read_view)."""

    fileId: str
    fileName: str | None
    # The extraction the read came from, None for a read stored without it.
    extractionId: str | None
    floor: float | None
    schema: list[SchemaField]
    records: list[ReadRecord]
    sources: list[str]
    editable: bool
    corrected: list[Json] | None
    # Set only when no model reply answered: a person types the required fields.
    reason: ReadReason | None


class ReplyCase(TypedDict):
    runId: str
    caseId: str | None
    subject: str | None


class ReplyPreview(TypedDict):
    to: str
    mailbox: str | None
    subject: str
    body: str
    cases: list[ReplyCase]


class OptionView(TypedDict):
    """One option of a review as the console draws it, in reply order."""

    name: str
    label: str
    consequence: str | None
    fields: list[dict[str, str]]
    inputs: JsonList


class EngineRow(TypedDict):
    """A review step as all_rows lists it, in reply order: what a list counts, filters, facets and pages on, and under
    BUILD what expand builds its full review from (the run, its decision or None, its case, "" for none, and the
    moment an open question's wait ends, "" for none)."""

    id: str
    title: str
    workflowId: JsonValue
    agentSlug: JsonValue
    kind: str
    risk: str
    status: str
    slaMinutes: int | None
    dueAt: str | None
    createdAt: JsonValue
    caseId: str | None
    _engine_review: tuple[Json, Json | None, str, str]
    decidedAt: NotRequired[JsonValue]
    assignee: NotRequired[JsonValue]
    caseTitle: NotRequired[str | None]
    canDecide: NotRequired[bool]


class EngineReview(TypedDict):
    """A review step of a run as the console's `Review` (view), in reply order: the keys every view sets, then what
    a typed task, a described call, a read, a reply or a decision add, then who it is assigned to (expand,
    hitl_facade.with_assignee) and whether the caller may decide it (the routes)."""

    origin: Json
    id: str
    title: str
    workflowId: JsonValue
    workflowName: str
    stepName: str | None
    runId: str
    workflowVersion: JsonValue
    agentSlug: JsonValue
    kind: str
    connect: ConnectView | None
    finishedBy: str | None
    risk: str
    confidence: float | None
    actionTool: str
    actionLabel: str | None
    policy: ReviewPolicy
    slaMinutes: int | None
    dueAt: str | None
    approvals: list[str]
    # What each person answered so far, for `as_seen_by`, which leaves it out.
    answersSoFar: NotRequired[list[Answer]]
    approvalsNeeded: int
    status: str
    createdAt: JsonValue
    reasoning: list[str]
    evidence: list[dict[str, str]]
    stepUp: bool
    options: list[OptionView] | None
    optionsError: str | None
    calls: Json | None
    error: JsonValue
    caseId: str | None
    decidingTeam: dict[str, str | None] | None
    customer: str
    amount: float | None
    currency: str | None
    proposal: str
    task: NotRequired[Json]
    consequence: NotRequired[str | None]
    actionFields: NotRequired[list[dict[str, str]]]
    sourceFile: NotRequired[str | None]
    question: NotRequired[str]
    read: NotRequired[ReadView]
    # The read's reason, on the list line too, so a case list can say why a person is asked.
    reason: NotRequired[ReadReason]
    reply: NotRequired[ReplyPreview]
    decidedAt: NotRequired[JsonValue]
    decisionReason: NotRequired[JsonValue]
    option: NotRequired[JsonValue]
    decidedBy: NotRequired[JsonValue]
    resume: NotRequired[Decision]
    stepUpRef: NotRequired[None]
    assignee: NotRequired[JsonValue]
    caseTitle: NotRequired[str | None]
    canDecide: NotRequired[bool]


class Titles(TypedDict):
    """The run's workflow by its display name, each step by its own and the type of each (titles_of); a list adds
    `live`, the version now serving the workflow (None for none), for a review older than typed steps (legacy_tasks)."""

    workflow: str
    steps: dict[str, str]
    types: dict[str, str]
    live: NotRequired[DefinitionRow | None]


# The key of an all_rows row that holds what expand builds its full review from; expand drops it with the row.
BUILD: Final = "_engine_review"

# The default options' decisions, as the console sends them, and the ports they choose.
DEFAULT_DECISIONS = {"approved": "approve", "rejected": "reject", "approve": "approve", "reject": "reject"}


# The event a run waiting for a person's own account of an app waits on (ops_engine compiler.connect_wait; reported by
# tools-service connections/account_events.py when they connect).
CONNECTED = ACCOUNT_CONNECTED
CONNECT_KIND = "connect_account"


def connect_wait(payload: ReviewPayload) -> ConnectWait | None:
    """The app a paused step waits for a person to connect, from its park; None for any other pause."""
    if payload.get("kind") != "external" or payload.get("event") != CONNECTED:
        return None
    return {
        "app": str(payload.get("app") or ""),
        "connectionId": payload.get("connectionId"),
        "appId": payload.get("appId"),
        "teamAccount": bool(payload.get("teamAccount")),
    }


# The event a run waiting at an Ask step waits on (ops_engine compiler.flow_ask), and the kind of task it is.
ASKED = "ask.replied"
QUESTION_KIND = "question"
APPROVAL_KIND = "approval"


def ask_wait(payload: ReviewPayload) -> bool:
    """Whether a paused step is an Ask step waiting for its answer."""
    return payload.get("kind") == "external" and payload.get("event") == ASKED


def kind_of(payload: ReviewPayload) -> str:
    """The kind of task a paused step is: a question, a wait for a person's account, else an approval."""
    if ask_wait(payload):
        return QUESTION_KIND
    return CONNECT_KIND if connect_wait(payload) is not None else APPROVAL_KIND


async def _started_by(rt: Runtime, run: Json) -> str:
    """Who or what began the run's work, as `created_by` holds it: the first run's starter for a run that runs
    started."""
    by = str(run.get("created_by") or "")
    above = await starters_of(_runs(rt), by, cast(str | None, run.get("team_id")))
    return above[-1].created_by if above else by


def _person_in(name: object) -> str:
    """The person a name holds, also when they asked through an agent; any other name as it is."""
    return person_of(name) or str(name)


async def _connect_view(rt: Runtime, run: Json, payload: ReviewPayload) -> ConnectView | None:
    """A connect wait as the task shows it: the app, and the person whose account it waits for (the run's starter)."""
    wait = connect_wait(payload)
    if wait is None:
        return None
    return {
        "app": wait["app"],
        "connectionId": wait["connectionId"],
        "appId": wait["appId"],
        "teamAccount": wait["teamAccount"],
        "person": person_of(await _started_by(rt, run)),
    }


def is_engine_id(review_id: str) -> bool:
    return review_id.startswith(RUN_PREFIX)


def _runs(rt: Runtime) -> RunStore:
    return RunStore(EngineTransactions(rt.db))


async def _visible(rt: Runtime, run_id: str) -> Json:
    """The run behind a review, if the selected team may see it (routers/engine.visible_run); else not found."""
    from .routers.engine import visible_run  # noqa: PLC0415 - the router imports the Reviews facade's neighbours

    try:
        # The Reviews views below still read the run as its stored mapping.
        return (await visible_run(rt, run_id)).model_dump()
    except NotFound as e:
        raise NotFound("Review") from e


def _options(payload: ReviewPayload) -> list[str]:
    # `entries` iterates as `payload.get("options") or []` did, so a number there still fails the decision.
    return [str(o.get("name") if isinstance(o, dict) else o) for o in entries(payload.get("options"))]


def step_id(run: Json, payload: ReviewPayload) -> str:
    """A v2 review's id: its step (run:node:iteration), so two review steps of one run are two reviews. A question's
    pause names no step id, so its id is put together from the pause's node and pass; a question that was waiting or
    answered before questions had ids of their own gets the same one."""
    own = payload.get("step_id")
    if not own and ask_wait(payload) and payload.get("node"):
        return f"{run['id']}:{payload.get('node')}:{payload.get('iteration') or 1}"
    return str(own or run["id"])


def run_of(review_id: str) -> str:
    return review_id.split(":", 1)[0]


def _listed_options(payload: ReviewPayload) -> list[ReviewOption]:
    """The step's declared options, skipping any entry that is not an object."""
    return [OPTION(o) for o in entries(payload.get("options")) if isinstance(o, dict)]


def _stored_calls(payload: ReviewPayload) -> list[Json]:
    """The step's call and each option's, as the payload holds them (the same objects, so a caller can tell which
    option a call is)."""
    found = [payload.get("call"), *(o.get("call") for o in _listed_options(payload))]
    return [c for c in found if isinstance(c, dict)]


def _choice_calls(payload: ReviewPayload) -> Json:
    """The call each choice sends, by its name, None for one that sends none (compiler's review_open): its own, and
    the step's for an Approve that names none."""
    sends: Json = dict.fromkeys(_options(payload))
    sends.update({str(o.get("name")): o.get("call") for o in _listed_options(payload)})
    if "approve" in sends and not sends["approve"]:
        sends["approve"] = payload.get("call")
    return sends


def _own_calls(payload: ReviewPayload, decided: Json | None) -> list[Json]:
    """The calls a review's own line, rows, amount and preview are of: every call a decision may send, and once a
    choice is taken only the one it sent, if any. One that declines keeps those it declined."""
    sends = _choice_calls(payload)
    may = [c for c in sends.values() if isinstance(c, dict)] if sends else _stored_calls(payload)
    option = DECISION((decided or {}).get("resume") or {}).get("option")
    if decided is None or not option:
        return may
    if isinstance(sent := sends.get(str(option)), dict):
        return [sent]
    return [] if _decided_status(decided) == "approved" else may


def _named_choices(payload: ReviewPayload) -> bool:
    """Whether a choice other than Approve sends a call. What each choice sends then stands under its name, and the
    review itself says none of it until a choice is taken."""
    return any(isinstance(c, dict) for name, c in _choice_calls(payload).items() if name != "approve")


def _choice_parts(payload: ReviewPayload, labels: dict[str, str]) -> dict[str, ChoiceParts]:
    """What each choice sets on its task action. A choice with a call of its own takes that call's inputs alone, as its
    decision does (option_inputs.apply_inputs). An input the decision's reason fills (hitl_facade.option_call) is the
    action's reason, so a person gives it once. The step's own label stands on a Reject that sends a call and on an
    Approve that sends none beside a choice that does, where a general type's button would say the opposite."""
    sends = _choice_calls(payload)
    named = _named_choices(payload)
    out: dict[str, ChoiceParts] = {}
    for option in _listed_options(payload):
        name = str(option.get("name"))
        own = option.get("call")
        asks = [an_object(i, "a choice's input") for i in entries(option.get("inputs"))]
        held = json_object(own.get("input")) if isinstance(own, dict) else {}
        reason = [i for i in asks if i.get("name") == "reason" and i.get("required") and is_blank(held.get("reason"))]
        opposite = isinstance(sends.get(name), dict) != (name == "approve")
        out[name] = {
            "label": labels.get(name) if named and opposite else None,
            "inputs": [i for i in asks if i not in reason] if own else None,
            "reason": bool(own and reason),
        }
    return out


def _sent(payload: ReviewPayload, decided: Json | None) -> bool:
    """Whether the decision taken is a choice that sends a call."""
    option = DECISION((decided or {}).get("resume") or {}).get("option")
    return isinstance(_choice_calls(payload).get(str(option)), dict)


def _calls(payload: ReviewPayload) -> list[ProposedCall]:
    return [CALL(c) for c in _stored_calls(payload)]


def _as_proposed(call: object, inputs: Json | None, amount: float | None) -> Json:
    """The step's own call, which Approve sends as it was proposed: an amount or an input for it is refused by name,
    as a choice refuses one it does not declare (hitl_facade.option_call)."""
    from .hitl_facade import option_call  # noqa: PLC0415 - hitl_facade imports this module

    return option_call({"name": "approve", "call": an_object(call, "the step's call")}, inputs, amount, None)


def _number(value: object) -> float | None:
    try:
        return float(cast(Any, value)) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _account_currency(args: Json, accounts: list[Json]) -> str | None:
    """The one currency of the accounts the call names by id or number, whatever the input is called
    (from_account_id, account_number). None when it names none, or one the review did not read."""
    read = {
        str(v): str(a.get("currency") or "")
        for a in accounts
        for k, v in a.items()
        if input_name(k) in ("id", "number", "accountid", "accountnumber")
    }
    named = [str(v) for k, v in args.items() if input_name(k).endswith(("account", "accountid", "accountnumber"))]
    found = {read.get(v, "") for v in named}
    return found.pop() or None if len(found) == 1 else None


def typed_fields(draft: object, calls: list[ProposedCall]) -> TypedFields:
    """What a review row shows from its step's summary and proposed calls, for any workflow: the customer (the summary's
    matched customer, else its record's name), the amount the first call would act on, its currency (the call's own,
    else its account's), and the proposal as one readable line instead of the summary's raw dict."""
    d = json_object(draft)
    customer, record = d.get("customer"), d.get("record")
    found = json_object(customer)
    read = json_object(record)
    name = found.get("name") or (customer if isinstance(customer, str) else None) or read.get("name")
    first: ProposedCall = calls[0] if calls else {}
    args = an_object(first.get("input") or {}, "the call's input")
    amount = _number(args.get("amount"))
    if amount is None:
        amount = _number(read.get("amount"))
    accounts = [json_object(a) for a in entries(d.get("accounts")) if isinstance(a, dict)]
    if tool := first.get("tool"):
        proposal = f"{tool}: " + ", ".join(f"{k} {v}" for k, v in args.items())
    else:
        proposal = draft if isinstance(draft, str) else "" if draft is None else json.dumps(draft, default=str)
    return {
        "customer": str(name or ""),
        "amount": amount,
        "currency": currency_of(args) or _account_currency(args, accounts),
        "proposal": proposal,
    }


def _read_in(draft: object) -> Json | None:
    """The Extract from file result a review's summary holds (a value with its file, field schema and records or
    fields), whatever key the workflow gave it; None when the summary is not an object."""
    for value in json_object(draft).values():
        if is_read(value):
            return json_object(value)
    return None


def _combined_in(draft: object) -> Json | None:
    """A Combine facts result the summary holds (its values, the source each came from, and the fields the sources
    disagree on), whatever key the workflow gave it; None when the summary is not an object."""
    for value in json_object(draft).values():
        if (
            isinstance(value, dict)
            and isinstance(value.get("sources"), dict)
            and isinstance(value.get("conflicts"), list)
            and "values" in value
        ):
            return value
    return None


def _plain(value: JsonValue) -> JsonValue:
    """A source's value as a person reads it: an extracted field's `value`, anything else as it is."""
    if isinstance(value, dict) and "value" in value:
        return value["value"]
    return value


def _by_source(record: ReadRecord, combined: Json) -> list[str]:
    """Marks each field of a one-record read with every source's value and whether they disagree; returns the sources
    in the order they first appear. A field the sources agree on shows the value of the source it was taken from."""
    picked = json_object(combined.get("sources") or {})
    values = combined.get("values") or {}
    disputed: dict[str, list[Json]] = {}
    for c in entries(combined.get("conflicts")):
        if isinstance(c, dict):
            disputed[str(c.get("field"))] = [x for x in entries(c.get("values")) if isinstance(x, dict)]
    names: list[str] = []
    for key, field in record["fields"].items():
        seen = {str(x.get("source")): _plain(x.get("value")) for x in disputed.get(key, [])}
        if not seen and key in picked:
            # Read only here, as `.get` was: values that are not an object fail the read when a field reaches them.
            seen = {str(picked[key]): _plain(an_object(values, "the combined values").get(key))}
        if seen:
            field["bySource"] = seen
            field["conflict"] = key in disputed
            names.extend(n for n in seen if n not in names)
    return names


def _text(held: JsonValue) -> str | None:
    return held if isinstance(held, str) and held else None


def _citation(cited: JsonValue) -> Citation:
    # A citation that is not an object failed `.get` before; it still fails here.
    held = an_object(cited, "a field's citation")
    out: Citation = {"page": held.get("page"), "quote": held.get("quote")}
    if kind := _text(held.get("kind")):
        out["kind"] = kind
    if name := _text(held.get("name")):
        out["name"] = name
    return out


def _sides(held: JsonValue) -> ReadSides | None:
    """A field's `reads` entry when the readers had something to settle: a doubt, or a judge's choice. An entry the
    readers agreed on carries nothing a person needs, and none is made up for a field that has none."""
    if not isinstance(held, dict) or not (held.get("doubts") or held.get("judge") is not None):
        return None
    return {
        "first": held.get("first"),
        "second": held.get("second"),
        "judge": held.get("judge"),
        "doubts": [str(d) for d in entries(held.get("doubts"))],
    }


def _field(scored: JsonValue, path: str, reads: Json) -> ReadField:
    """A field result as people read it. `path` is where it sits in the record and `reads` the read's entries by path
    (documents-service writes both in this form, so a group's or a row's cells are found as the top fields are)."""
    s = json_object(scored)
    cited = s.get("citation") or {}
    out: ReadField = {
        "value": s.get("value"),
        "extractedValue": s.get("extractedValue"),
        "confidence": _number(s.get("confidence")),
        "needsReview": bool(s.get("needsReview")),
        "citation": _citation(cited) if cited else None,
        "boxes": [b for b in entries(s.get("boxes")) if isinstance(b, dict) and _is_box(b)],
        "path": path,
    }
    if status := _text(s.get("status")):
        out["status"] = status
    if reason := _text(s.get("reason")):
        out["reason"] = reason
    if source := _text(s.get("source")):
        out["source"] = source
    if located := _text(s.get("located")):
        out["located"] = located
    if sides := _sides(reads.get(path)):
        out["reads"] = sides
    # A group or a list holds fields or rows where a leaf holds a citation (ops_extract.result._container).
    if "citation" not in s:
        if isinstance(s.get("rows"), list):
            out["rows"] = [_row(r, path, i, reads) for i, r in enumerate(json_list(s.get("rows")))]
        elif isinstance(s.get("fields"), dict):
            out["fields"] = {str(k): _field(v, f"{path}.{k}", reads) for k, v in json_object(s.get("fields")).items()}
    return out


def _row(row: JsonValue, path: str, at: int, reads: Json) -> ReadRow:
    r = json_object(row)
    return {
        "page": r.get("page"),
        "quote": r.get("quote"),
        "cells": {str(k): _field(v, f"{path}[{at}].{k}", reads) for k, v in json_object(r.get("cells")).items()},
    }


def _schema(held: JsonValue) -> list[SchemaField]:
    """The fields a read asks for, with the fields of each group and the columns of each list under it."""
    out: list[SchemaField] = []
    for f in (x for x in entries(held) if isinstance(x, dict)):
        one: SchemaField = {
            "key": str(f.get("key")),
            "label": str(f.get("label") or f.get("key")),
            "type": str(f.get("type") or "text"),
            "required": bool(f.get("required")),
            "keyField": f.get("keyField") is True,
        }
        if isinstance(f.get("fields"), list):
            one["fields"] = _schema(f["fields"])
        out.append(one)
    return out


class TaskWords(TypedDict, total=False):
    """What a typed review's list row takes from its task."""

    title: str
    reasoning: list[str]
    customer: str


def _task_words(task: Json, payload: ReviewPayload) -> TaskWords:
    """A typed review's row words from its task: the header's title and the message as the reason, and whoever the step
    names as having asked, so a list row reads as the task screen does whatever the workflow."""
    data = {str(r["region"]): cast(Json, r.get("data") or {}) for r in cast(list[Json], task["regions"])}
    words: TaskWords = {}
    if title := data.get("header", {}).get("title"):
        words["title"] = str(title)
    if text := data.get("message", {}).get("text"):
        words["reasoning"] = [str(text)]
    if asked := [str(x) for x in entries(payload.get("requestedBy")) if x]:
        words["customer"] = f"Requested by {', '.join(requester(a) for a in asked)}"
    return words


def _own_message(task: Json, held: list[Json], by_task: list[Json]) -> Json:
    """`task` without a message that is a value of a call the task itself does not say: a reply's text stands with the
    choice that sends it."""

    def says(calls: list[Json], text: object) -> bool:
        return any(text in json_object(c.get("input")).values() for c in calls)

    regions = [
        r
        for r in cast(list[Json], task["regions"])
        if r["region"] != "message"
        or not says(held, text := json_object(r.get("data")).get("text"))
        or says(by_task, text)
    ]
    return {**task, "regions": cast(JsonList, regions)}


def _is_box(b: Json) -> bool:
    """A box the console can place: a page and four fractions. Anything else from the read is left out."""
    return isinstance(b.get("page"), int) and all(isinstance(b.get(k), (int, float)) for k in ("x", "y", "w", "h"))


def read_view(read: Json, file_name: str | None, edited: JsonValue) -> ReadView:
    """An Extract from file result as people read it, wherever it is shown (Human Tasks, a run's page): the file, the
    floor, each field's label, and per record each field's value, confidence and page quote, how documents-service
    marked it (status, reason, where it was found, what each reader read), a group's fields and a list's rows, with the
    corrected values a person approved it with (`edited`: the whole records list, or the fields of a one-record read)
    or None. Nothing takes a correction here; the caller says whether its step does (`editable`)."""
    rows: JsonList = []
    if "records" in read:
        rows = list(entries(read.get("records")))
    elif isinstance(fields := read.get("fields"), dict):
        # A one-record read: its fields as one record, with the values the next step reads.
        values: Json = {k: an_object(f, f"field {k}").get("value") for k, f in fields.items()}
        rows = [{"values": values, "fields": fields}]
    # The readers' entries are recorded by path for a one-record read only; a record of several has the same paths.
    reads = json_object(read.get("reads")) if "records" not in read else {}
    records: list[ReadRecord] = []
    for row in rows:
        r = json_object(row)
        scored = an_object(r.get("fields") or {}, "a record's fields")
        records.append(
            {
                # dict() as before: it also takes a list of pairs, and refuses what it refused.
                "values": dict(cast(Json, r.get("values") or {})),
                "fields": {str(k): _field(v, str(k), reads) for k, v in scored.items()},
            }
        )
    return {
        "fileId": str(read["fileId"]),
        "fileName": file_name or None,
        "extractionId": _text(read.get("extractionId")),
        "floor": _number(read.get("floor")),
        "schema": _schema(read.get("schema")),
        "records": records,
        "sources": [],
        "editable": False,
        "corrected": _corrected(read, edited),
        "reason": _reason(read.get("reason")),
    }


def _corrected(read: Json, edited: JsonValue) -> list[Json] | None:
    """The values a person approved `read` with, one set per record, or None when nothing was corrected. A read of
    several records is corrected as the records list its step was editable on; a one-record read is editable on its
    fields (each a scored field), so its one set is each field's `value`."""
    if isinstance(edited, list):
        return [dict(cast(Json, an_object(r, "a corrected record").get("values") or {})) for r in edited]
    if isinstance(edited, dict) and "records" not in read:
        return [{str(k): f.get("value") if isinstance(f, dict) else f for k, f in edited.items()}]
    return None


def _reason(held: JsonValue) -> ReadReason | None:
    """The `reason` a read carries when no model reply answered it; None for a read that was answered."""
    if not isinstance(held, dict):
        return None
    tries = held.get("tries")
    cause = held.get("cause")
    return {
        "code": str(held.get("code") or ""),
        "message": str(held.get("message") or ""),
        "cause": str(cause) if cause else None,
        "tries": tries if isinstance(tries, int) and not isinstance(tries, bool) else None,
        "details": held.get("details"),
    }


def is_read(value: object) -> bool:
    """Whether a value is an Extract from file result: its file, the type's field schema, and records or fields."""
    if not isinstance(value, dict):
        return False
    v = cast(Json, value)
    return "fileId" in v and isinstance(v.get("schema"), list) and ("records" in v or "fields" in v)


def document_read(draft: object, payload: ReviewPayload, resume: Decision | None) -> ReadView | None:
    """A document read as Human Tasks shows it (read_view), with whether the step takes a correction and, for a
    one-record read a Combine facts step weighed, each source's value."""
    read = _read_in(draft)
    if read is None:
        return None
    # Workflows name the file under `document` (the levy flows) or `file` (system extract); either is the file name.
    name = json_object(draft).get("document") or json_object(draft).get("file")
    view = read_view(read, str(name) if isinstance(name, str) and name else None, (resume or {}).get("edited"))
    combined = _combined_in(draft)
    # Several sources side by side only for a one-record read: Combine facts merges one set of fields.
    if combined is not None and len(view["records"]) == 1:
        view["sources"] = _by_source(view["records"][0], combined)
    view["editable"] = isinstance(payload.get("editable"), dict)
    return view


async def reply_preview(rt: Runtime, team: str, draft: object, call: ProposedCall) -> ReplyPreview | None:
    """The reply a review approves (its send_reply call) as it will leave, with the cases the summary's started runs
    are on; a run that has not opened its case yet has none."""
    if call.get("tool") != "send_reply":
        return None
    # `.get` on an input that is not an object failed before; it still fails.
    args = an_object(call.get("input") or {}, "the reply's input")
    summary = json_object(draft)
    started = summary.get("cases")
    listed = entries(started.get("runs")) if isinstance(started, dict) else []
    rows = [r for r in listed if isinstance(r, dict)]
    runs = [r for r in rows if r.get("runId")]
    store = CaseStore(rt.db)
    on_case = await store.cases_of_runs([str(r["runId"]) for r in runs])
    # Each case by its subject, so the reviewer reads who it is about rather than an id; the run's child runs and the
    # cases they opened are in the run's team.
    subjects: dict[str, str] = {}
    for case_id in {c for c in on_case.values() if c}:
        with contextlib.suppress(CaseNotFound):
            subjects[case_id] = (await store.get(case_id, [team])).subject
    return {
        "to": str(args.get("to") or ""),
        "mailbox": str(args["mailbox"]) if args.get("mailbox") else None,
        "subject": str(args.get("subject") or ""),
        "body": str(args.get("body") or ""),
        "cases": [
            {
                "runId": str(r["runId"]),
                "caseId": (c := on_case.get(str(r["runId"]))),
                "subject": subjects.get(c) if c else None,
            }
            for r in runs
        ],
    }


def _read_line(read: ReadView) -> tuple[str, str]:
    """The row's customer and proposal for a document read: who it names and what a person is asked to check."""
    names = [str(r["values"].get("name")) for r in read["records"] if r["values"].get("name")]
    doubtful = sum(1 for r in read["records"] for f in r["fields"].values() if f["needsReview"])
    count = len(read["records"])
    of = f" from {read['fileName']}" if read["fileName"] else ""
    if read["reason"] is not None:
        return ", ".join(names), f"Not read{of}; type the required fields"
    check = f"; {doubtful} field{'s' if doubtful != 1 else ''} to check" if doubtful else ""
    return ", ".join(names), f"Read {count} record{'s' if count != 1 else ''}{of}{check}"


async def titles_of(rt: Runtime, run: Json) -> Titles:
    """The run's workflow by its display name and each step by its own, from the version the run pinned."""
    pinned = await DefinitionStore(EngineTransactions(rt.db)).row(
        str(run["workflow_id"]), cast(int | None, run.get("version"))
    )
    return _titles(run, pinned)


async def titles_by_run(rt: Runtime, runs: list[Json]) -> dict[str, Titles]:
    """titles_of for each run, the versions they pinned read in one query, with the version that now serves each run's
    workflow (`live`, read in one more) for a review older than typed steps (legacy_tasks)."""
    keys = {(str(r["workflow_id"]), int(cast(int, r["version"]))) for r in runs if r.get("version") is not None}
    store = DefinitionStore(EngineTransactions(rt.db))
    pinned = await store.pinned(keys)
    serving = await store.currents({str(r["workflow_id"]) for r in runs})
    out: dict[str, Titles] = {}
    for r in runs:
        titles = _titles(r, pinned.get((str(r["workflow_id"]), int(cast(int, r.get("version") or 0)))))
        titles["live"] = serving.get(str(r["workflow_id"]))
        out[str(r["id"])] = titles
    return out


def _titles(run: Json, row: DefinitionRow | None) -> Titles:
    definition = json_object(row.definition if row else None)
    nodes = [json_object(n) for n in json_list(definition.get("nodes")) if isinstance(n, dict)]
    return {
        "workflow": (row.name if row else "") or str(run["workflow_id"]),
        "steps": {str(n.get("id")): str(n.get("name") or n.get("id")) for n in nodes},
        "types": {str(n.get("id")): str(n.get("type")) for n in nodes},
    }


ON_TIMEOUT = {"expire": "Expires: takes the timeout path", "wait": "Stays open, shows overdue"}


def review_deadline(payload: ReviewPayload, workspace_hours: float, now: datetime) -> Deadline:
    """The step's deadline as the row and sheet show it: its own slaHours, else the workspace's review deadline,
    counted from when it opened. A step paused before deadlines were recorded has no openedAt and no countdown, nor
    has one whose hours end past the last calendar date."""
    own = payload.get("slaHours")
    # float() as before: a number or a numeric string, and it refuses anything else.
    hours = float(cast(Any, own)) if own is not None else workspace_hours
    sla = _hours_words(hours) + ("" if own is not None else " (workspace)")
    opened = payload.get("openedAt")
    out: Deadline = {
        "sla": sla,
        "onTimeout": ON_TIMEOUT.get(str(payload.get("onTimeout") or "wait"), ON_TIMEOUT["wait"]),
        "dueAt": None,
        "minutes": None,
    }
    if isinstance(opened, str) and opened:
        try:
            due = datetime.fromisoformat(opened.replace("Z", "+00:00")) + timedelta(hours=hours)
        except OverflowError:
            return out
        out["dueAt"] = due.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        out["minutes"] = math.floor((due - now).total_seconds() / 60)
    return out


# The point from which `:g` writes an exponent.
HOURS_WRITTEN_OUT = 1_000_000


def _hours_words(hours: float) -> str:
    """Hours as the task's policy names them: a million up in words, below 0.0001 as an exponent."""
    if hours >= HOURS_WRITTEN_OUT:
        return f"over {HOURS_WRITTEN_OUT:,}h"
    # Six digits round the last half hour below the point up to it, which `:g` writes as 1e+06.
    return f"{min(hours, HOURS_WRITTEN_OUT - 1):g}h"


def _limit_words(seconds: float) -> str:
    """A step's time limit as the task's policy names it: hours from one hour up, else minutes."""
    return _hours_words(seconds / 3600) if seconds >= 3600 else f"{seconds / 60:g}m"


def question_deadline(payload: ReviewPayload, due: str | None, now: datetime) -> Deadline:
    """A question's deadline: the step's own time limit, never the workspace's review deadline, since at `due` (the
    moment its stored wait ends, RunStore.waits_due) the run stops waiting and takes its timed-out path. `due` is
    None once the question is closed, or when its wait is stored without a limit."""
    held = payload.get("timeoutSeconds")
    seconds = float(held) if isinstance(held, int | float) else 0.0
    out: Deadline = {
        "sla": _limit_words(seconds) if seconds else "No time limit",
        "onTimeout": ON_TIMEOUT["expire" if seconds else "wait"],
        "dueAt": due,
        "minutes": None,
    }
    if due is not None:
        left = datetime.fromisoformat(due.replace("Z", "+00:00")) - now
        out["minutes"] = math.floor(left.total_seconds() / 60)
    return out


async def questions_due(rt: Runtime, steps: Iterable[tuple[Json, ReviewPayload]]) -> dict[str, str]:
    """When each open question among these waiting steps is due, by task id: one read of the stored time limits, asked
    only for the runs that wait at a question."""
    asked = [str(run["id"]) for run, payload in steps if ask_wait(payload)]
    return await _runs(rt).waits_due(asked)


def as_decided(payload: ReviewPayload, resume: Decision) -> ReviewPayload:
    """The paused step's payload with the call its decision sent in place of the one proposed, so a decided review reads
    what was done: an approver who changed an input (a hold's amount) sees that value, as the bank was told.
    A new payload; the stored one is left as it is."""
    sent = resume.get("call")
    if not isinstance(sent, dict):
        return payload
    out = payload.copy()
    chosen = resume.get("option")
    if not chosen and isinstance(payload.get("call"), dict):
        out["call"] = sent
        return out
    out["options"] = [
        o | {"call": sent} if isinstance(o, dict) and o.get("name") == chosen else o
        for o in entries(payload.get("options"))
    ]
    return out


async def view(
    rt: Runtime,
    run: Json,
    decided: Json | None = None,
    *,
    case_id: str | None = None,
    titles: Titles | None = None,
    reads: TaskReads | None = None,
    approvals: Answers | None = None,
    due: dict[str, str] | None = None,
) -> EngineReview:
    """A review step of a run as a console `Review`: risk and step-up from the operations its options would call,
    as v1's review_view reads them. `case_id` is the case the run is on and `titles` the workflow's and its
    steps' names (titles_of), each looked up when not given; `reads` what a list of typed tasks reads once
    (TaskReads), `approvals` what was answered on its runs' reviews (answers_of) and `due` its open questions' deadlines
    (questions_due)."""
    if case_id is None:
        case_id = (await CaseStore(rt.db).cases_of_runs([str(run["id"])])).get(str(run["id"]))
    if titles is None:
        titles = await titles_of(rt, run)
    payload = _payload(run, decided)
    options = _options(payload)
    held = _stored_calls(payload)
    policies = [await policy_of(rt, str(c.get("tool"))) for c in held if c.get("tool")]
    own = _own_calls(payload, decided)
    calls = [CALL(c) for c in own]
    # The calls the review's own lines may say: none while each choice has its own to show.
    apart = _named_choices(payload) and not _sent(payload, decided)
    plain = [] if apart else own
    two = any(p.approvers > 1 for p in policies)
    step_up = any(p.step_up for p in policies)
    draft = payload.get("draft")
    call: ProposedCall = calls[0] if calls else {}
    asked = ask_wait(payload)
    if asked:
        if due is None:
            due = await questions_due(rt, [(run, payload)]) if decided is None else {}
        open_due = due.get(step_id(run, payload)) if decided is None else None
        deadline: Deadline = question_deadline(payload, open_due, datetime.now(UTC))
    else:
        deadline = review_deadline(payload, await sla_hours(rt), datetime.now(UTC))
    connect = await _connect_view(rt, run, payload)
    step_type = titles["types"].get(str(payload.get("node")))
    elsewhere = _elsewhere(finished_by(json_object(payload), step_type)) if decided is None else None
    if connect is not None:
        # A run waiting for a person to connect has no deadline: the time limit never fails a human wait.
        deadline = deadline.copy()
        deadline["minutes"] = None
        deadline["dueAt"] = None
    typed = typed_fields(draft, calls)
    moves = [(m["amount"], m["currency"]) for m in (typed_fields(draft, [c]) for c in calls)]
    if apart and calls:
        # Each choice says what it does; an amount stands for the review only when every one of several moves it.
        typed["proposal"] = ""
        if len(moves) == 1 or len(set(moves)) > 1:
            typed["amount"] = typed["currency"] = None

    async def describe(c: Json) -> CallWords:
        """A call in words: its input named amount is money, in its own currency or its account's."""
        said_of = typed_fields(draft, [CALL(c)])
        money_key = "amount" if said_of["amount"] is not None else None
        return await describe_call(rt, c, currency=said_of["currency"], money_key=money_key)

    described = [await describe(c) for c in held]
    declared = _listed_options(payload)
    labels = {str(o.get("name")): str(o.get("label") or str(o.get("name")).capitalize()) for o in declared}
    # By the stored call object: an option's call is the one of `held` it is.
    said = {id(c): d for c, d in zip(held, described, strict=True)}
    told = [said[id(c)] for c in plain]
    inputs_of = {str(o.get("name")): list(entries(o.get("inputs"))) for o in declared}
    sends = _choice_calls(payload)

    def option_view(name: str) -> OptionView:
        d = said.get(id(sends.get(name)))
        return {
            "name": name,
            "label": labels.get(name, name.capitalize()),
            "consequence": under_choice(name, d) if d else None,
            "fields": d["fields"] if d else [],
            # The inputs an approver may change (the hold's amount); without them the console draws no field for it.
            "inputs": inputs_of.get(name, []),
        }

    choices = [option_view(o) for o in options]
    # What a typed task's buttons say when the step does not word them: each choice's own call.
    does = {o["name"]: o["consequence"] for o in choices if o["consequence"]}
    says = {"approve": "The workflow continues.", **does} if _named_choices(payload) else {}
    parts = _choice_parts(payload, labels)
    # The call the task itself says: none when choices have names to say theirs under, taken or not.
    by_task = [] if says else plain
    if decided is not None:
        # The approvals of the call that was sent, whatever anyone else answered before.
        answers: list[Answer] = []
        sent = json_object(json_object(decided.get("resume")).get("approval"))
        approved_by = [str(who) for who in entries(sent.get("approvers"))]
    else:
        if approvals is None:
            approvals = await answers_of(rt.db, [str(run["id"])])
        answers = approvals.get((str(run["id"]), step_id(run, payload)), [])
        approved_by = agreed(answers)
    out: EngineReview = {
        "origin": {"kind": "workflow"},
        "id": step_id(run, payload),
        "title": str(payload.get("title") or f"Review {run['workflow_id']}"),
        "workflowId": run["workflow_id"],
        "workflowName": titles["workflow"],
        # The paused step's own name and its run, so the sheet names "Mailed document · Check the read" and links it.
        "stepName": titles["steps"].get(str(payload.get("node"))),
        "runId": str(run["id"]),
        "workflowVersion": run.get("version"),
        "agentSlug": run["workflow_id"],
        "kind": kind_of(payload),
        "connect": connect,
        "finishedBy": elsewhere,
        "risk": _risk(policies),
        # No model scores a v2 review step: no confidence, not a confidence of zero.
        "confidence": None,
        "actionTool": str(call.get("tool") or ""),
        # What approving runs in words; a step that sends no call is named by the step itself.
        "actionLabel": told[0]["label"] if told else titles["steps"].get(str(payload.get("node"))),
        "policy": {
            "id": f"{run['workflow_id']}:{payload.get('node', 'review')}",
            "name": "Human review",
            "condition": "Every paused step",
            "reviewers": "Reviewers",
            "sla": deadline["sla"],
            "onTimeout": deadline["onTimeout"],
            "fourEyes": two,
        },
        # Minutes left before the deadline, negative once past it; null once decided.
        "slaMinutes": deadline["minutes"] if decided is None else None,
        "dueAt": deadline["dueAt"],
        "approvals": approved_by,
        "approvalsNeeded": max((p.approvers for p in policies), default=1),
        "status": "pending",
        "createdAt": run["updated_at"],
        "reasoning": [],
        "evidence": [
            {
                "kind": "tool",
                "label": d["label"],
                "detail": "; ".join(f"{f['label']} {f['value']}" for f in d["fields"]),
            }
            for d in told
        ],
        "stepUp": step_up,
        "options": choices or None,
        "optionsError": None,
        "calls": None,
        "error": None,
        "caseId": case_id or None,
        "decidingTeam": await deciding_team(rt, cast(str | None, run.get("team_id"))),
        "customer": typed["customer"],
        "amount": typed["amount"],
        "currency": typed["currency"],
        "proposal": typed["proposal"],
    }
    if answers:
        out[ANSWERS] = answers
    holds = by_task if held else None
    if task := await typed_task(rt, json_object(payload), describe, run, reads, holds=holds, words=says, choices=parts):
        out["task"] = task = _own_message(task, held, by_task)
        # Each of these keys is already in `out`, so setting them one by one keeps the reply's key order.
        words = _task_words(task, payload)
        if "title" in words:
            out["title"] = words["title"]
        if "reasoning" in words:
            out["reasoning"] = words["reasoning"]
        if "customer" in words:
            out["customer"] = words["customer"]
        # A typed task's actions say what each choice does; listed under Details they read as things already done.
        out["evidence"] = []
    if told:
        out["proposal"] = told[0]["sentence"]
        # What approving the step's own call does and sends, for a step without options.
        out["consequence"] = told[0]["consequence"]
        out["actionFields"] = told[0]["fields"]
    out["sourceFile"] = source_file(draft, run.get("input"))
    # Asked once the system sheet has named the step ("Let Dispute email use Core banking?").
    out["question"] = question(
        options=[labels.get(o, o.capitalize()) for o in options],
        first=told[0] if told else None,
        customer=typed["customer"],
        title=out["title"],
    )
    if asked:
        # A question's task asks the step's own prompt, word for word.
        out["question"] = out["title"]
    decision = DECISION((decided or {}).get("resume") or {})
    read = document_read(draft, payload, decision)
    if read is not None:
        out["customer"], out["proposal"] = _read_line(read)
        out["read"] = read
        if read["reason"] is not None:
            out["reason"] = read["reason"]
    if calls and (reply := await reply_preview(rt, str(run["team_id"]), draft, calls[0])) is not None:
        if not apart:
            out["reply"] = reply
        elif reply["cases"]:
            # Each choice shows its own reply; the cases are the step's, whichever is sent.
            out["reply"] = {"to": "", "mailbox": None, "subject": "", "body": "", "cases": reply["cases"]}
    if decided is not None:
        resume = decision
        out["status"] = _decided_status(decided)
        out["decidedAt"] = decided.get("at")
        out["decisionReason"] = resume.get("reason")
        out["option"] = resume.get("option")
        out["decidedBy"] = resume.get("by")
        out["resume"] = resume
        out["stepUpRef"] = None
    # A review older than typed steps draws through a task type too, from the words built above.
    if "task" not in out and (
        legacy := await legacy_task(
            rt,
            run,
            json_object(payload),
            out,
            describe,
            holds=by_task,
            words=says,
            choices=parts,
            live=titles.get("live", NOT_READ),
            reads=reads,
        )
    ):
        out["task"] = legacy
    return out


async def _decisions(rt: Runtime, run_id: str) -> list[Json]:
    """The run's resume rows' payloads (ResumeRow), oldest first."""
    return [w["payload"] for w in await _runs(rt).work(run_id) if w["kind"] == "resume"]


async def _decision_of(rt: Runtime, run: Json, review_id: str) -> Json | None:
    """The latest decision of the step a review id names, or of the run when the id is the run's own; None when that
    step has none, as one that timed out: another step's decision is no answer to it."""
    for d in reversed(await _decisions(rt, str(run["id"]))):
        if review_id in (run["id"], step_id(run, PAYLOAD(RESUME_ROW(d).get("payload") or {}))):
            return d
    return None


def _payload(run: Json, decided: Json | ResumeRow | None) -> ReviewPayload:
    """The step's payload as its review reads it: the decided call in place of the proposed one once decided."""
    waiting = WAITING(run.get("waiting") or {})
    payload = PAYLOAD((decided or {}).get("payload") or waiting.get("payload") or {})
    if decided is not None:
        payload = as_decided(payload, DECISION(decided.get("resume") or {}))
    return payload


def _risk(policies: list[WritePolicy]) -> str:
    """A step whose call needs two approvers is high risk, any other write medium, a read low."""
    if any(p.approvers > 1 for p in policies):
        return "high"
    return "medium" if any(p.access == "write" for p in policies) else "low"


async def team_runs(rt: Runtime) -> list[Json]:
    """The team's runs a task list reads, newest first: the newest 200, for the decided tasks they hold, and the
    newest `review_list_rows_per_source` runs waiting for a person, so an open task leaves the list only past that
    many waiting runs (logged as `review_source_capped`)."""
    store = _runs(rt)
    cap = rt.settings.review_list_rows_per_source
    recent = await store.list(team_id=current_team())
    waiting = await store.list(team_id=current_team(), status="waiting", limit=cap)
    if len(waiting) >= cap:
        log.warning("review_source_capped", source="waiting_runs", cap=cap)
    seen = {r.id for r in recent}
    rows = recent + [r for r in waiting if r.id not in seen]
    # The Reviews views read each run as its stored mapping.
    return [r.model_dump() for r in sorted(rows, key=lambda r: r.created_at, reverse=True)]


@dataclass(frozen=True)
class RowReads:
    """What `all_rows` reads from this service's own tables: the runs, the case each is on, and the review steps they
    hold, so a route can ask tools-service about `tools` with nothing open before `build_rows`."""

    on_case: dict[str, str]
    steps: list[tuple[Json, Json | None]]
    payloads: list[ReviewPayload]

    @property
    def tools(self) -> list[str]:
        return sorted({str(c.get("tool")) for p in self.payloads for c in _calls(p) if c.get("tool")})


def tools_of(steps: list[tuple[Json, Json | None]]) -> list[str]:
    """The tools the calls of these review steps (a run and its decision, None for the one it waits on) name."""
    return sorted({str(c.get("tool")) for run, d in steps for c in _calls(_payload(run, d)) if c.get("tool")})


async def ask_policies(rt: Runtime, tools: list[str]) -> None:
    """Each tool's write policy from tools-service, all at once."""
    await asyncio.gather(*(policy_of(rt, t) for t in tools))


async def read_rows(rt: Runtime) -> RowReads | None:
    """The local reads of `all_rows`; None when the database is not yet migrated to the runner's tables."""
    try:
        runs = await team_runs(rt)
    except DatabaseError as e:  # A database not yet migrated to the runner's tables lists v1 reviews alone.
        if try_again(e):
            raise
        log.warning("engine_reviews_unavailable", error=type(e).__name__)
        return None
    on_case = await CaseStore(rt.db).cases_of_runs([str(r["id"]) for r in runs])
    decisions = await _runs(rt).resumes([str(r["id"]) for r in runs])
    steps: list[tuple[Json, Json | None]] = []
    for run in runs:
        steps += [(run, d) for d in decisions.get(str(run["id"]), [])]
        if run["status"] == "waiting" and run.get("waiting"):
            steps.append((run, None))
    return RowReads(on_case, steps, [_payload(run, d) for run, d in steps])


async def all_rows(rt: Runtime) -> list[EngineRow]:
    """Each review step of the selected team's runs (the one a run waits on as pending, and every decided one) as a
    row holding what the list counts, filters, facets and pages on: id, status, title, risk, workflow, deadline, case
    and when it opened and was decided. No typed task, wording or reply preview is read; `expand` builds the full
    review for the rows a page shows, so a count reads no more than its rows."""
    return await build_rows(rt, await read_rows(rt))


async def build_rows(rt: Runtime, reads: RowReads | None) -> list[EngineRow]:
    """`all_rows` from its local reads. Every tool the steps call is asked at once; within one_read_per_tool each is
    then asked once for the request, so a caller that asked first (`prefetch_policies`) makes this call none."""
    if reads is None:
        return []
    on_case, steps, payloads = reads.on_case, reads.steps, reads.payloads
    await ask_policies(rt, reads.tools)
    hours = await sla_hours(rt)
    now = datetime.now(UTC)
    due = await questions_due(rt, [(run, p) for (run, decided), p in zip(steps, payloads, strict=True) if not decided])
    out: list[EngineRow] = []
    for (run, decided), payload in zip(steps, payloads, strict=True):
        policies = [await policy_of(rt, str(c.get("tool"))) for c in _calls(payload) if c.get("tool")]
        # A wait for a person to connect their account has no deadline.
        timed = decided is None and connect_wait(payload) is None
        if ask_wait(payload):
            deadline = question_deadline(payload, due.get(step_id(run, payload)) if timed else None, now)
        else:
            deadline = review_deadline(payload, hours, now)
        row: EngineRow = {
            "id": step_id(run, payload),
            "title": str(payload.get("title") or f"Review {run['workflow_id']}"),
            "workflowId": run["workflow_id"],
            "agentSlug": run["workflow_id"],
            "kind": kind_of(payload),
            "risk": _risk(policies),
            "status": "pending" if decided is None else _decided_status(decided),
            "slaMinutes": deadline["minutes"] if timed else None,
            # The deadline a list grouped by case orders on; the place reads the same from its own rows.
            "dueAt": deadline["dueAt"] if timed else None,
            "createdAt": run["updated_at"],
            # "" says "looked up, on no case", so expand does not ask again per row.
            "caseId": on_case.get(str(run["id"])) or None,
            BUILD: (run, decided, on_case.get(str(run["id"]), ""), due.get(step_id(run, payload), "")),
        }
        if decided is not None:
            row["decidedAt"] = decided.get("at")
        out.append(row)
    return out


async def expand(rt: Runtime, rows: list[Listed]) -> list[Listed]:
    """Each row all_rows made, as its full review (who it is assigned to kept); every other row as it is. What the
    rows' typed tasks and titles read is read once for all of them."""
    light = [cast(EngineRow, r) for r in rows if BUILD in r]
    if not light:
        return rows
    runs = list({str(r[BUILD][0]["id"]): r[BUILD][0] for r in light}.values())
    named = await titles_by_run(rt, runs)
    payloads = [_payload(r[BUILD][0], r[BUILD][1]) for r in light]
    reads = TaskReads(rt, runs, [str(p.get("step_id")) for p in payloads if p.get("step_id")])
    approvals = await answers_of(rt.db, [str(run["id"]) for run in runs])
    # The ends of the open questions' waits, as all_rows read them: not read again.
    due = {r["id"]: r[BUILD][3] for r in light if r[BUILD][3]}
    built: dict[int, EngineReview] = {}
    for r in light:
        run, decided, case_id, _ = r[BUILD]
        full = await view(
            rt, run, decided, case_id=case_id, titles=named[str(run["id"])], reads=reads, approvals=approvals, due=due
        )
        if "assignee" in r:
            full["assignee"] = r["assignee"]
        built[id(r)] = full
    return [built.get(id(r), r) for r in rows]


async def all_places(rt: Runtime) -> list[dict[str, Any]]:
    """all_views' reviews by id and status alone, in its order: a task's place in its queue (hitl_facade.queue_place)
    reads no task type, policy or wording."""
    try:
        runs = await team_runs(rt)
    except DatabaseError as e:
        if try_again(e):
            raise
        log.warning("engine_reviews_unavailable", error=type(e).__name__)
        return []
    decisions = await _runs(rt).resumes([str(r["id"]) for r in runs])
    # The case and the deadline a list grouped by case orders on: one query and one setting, no review built.
    on_case = await CaseStore(rt.db).cases_of_runs([str(r["id"]) for r in runs])
    hours = await sla_hours(rt)
    now = datetime.now(UTC)
    paused = {
        str(run["id"]): PAYLOAD(WAITING(run["waiting"]).get("payload") or {})
        for run in runs
        if run["status"] == "waiting" and run.get("waiting")
    }
    asked_due = await questions_due(rt, [(run, paused[str(run["id"])]) for run in runs if str(run["id"]) in paused])
    out: list[dict[str, Any]] = []
    for run in runs:
        case_id = on_case.get(str(run["id"])) or None
        for d in decisions.get(str(run["id"]), []):
            payload = PAYLOAD(d.get("payload") or {})
            out.append({"id": step_id(run, payload), "status": _decided_status(d), "caseId": case_id, "dueAt": None})
        waiting = paused.get(str(run["id"]))
        if waiting is not None:
            task_id = step_id(run, waiting)
            due = asked_due.get(task_id) if ask_wait(waiting) else review_deadline(waiting, hours, now)["dueAt"]
            out.append({"id": task_id, "status": "pending", "caseId": case_id, "dueAt": due})
    return out


def _decided_status(decided: Json | ResumeRow) -> str:
    resume = DECISION(decided.get("resume") or {})
    approved = resume.get("decision") in ("approved", "approve") and resume.get("option") != "reject"
    return "approved" if approved else "rejected"


async def get(rt: Runtime, review_id: str) -> EngineReview:
    """A review by its step id; a run id names the step the run waits on, else its latest decision."""
    run = await _visible(rt, run_of(review_id))
    waiting = WAITING(run.get("waiting") or {})
    if (
        run["status"] == "waiting"
        and waiting
        and review_id in (run["id"], step_id(run, PAYLOAD(waiting.get("payload") or {})))
    ):
        return await view(rt, run)
    if decided := await _decision_of(rt, run, review_id):
        return await view(rt, run, decided)
    raise NotFound("Review")


async def _check_decider(
    rt: Runtime, approver: Principal, run: Json, calls: list[Json], paused: ReviewPayload | None = None
) -> None:
    """Who may decide a run's review: a reviewer or admin of the run's team, whatever the writes it decides (`calls`)
    are, and not who started the run or whom the step names in requestedBy unless they hold Approvals decide in the
    run's team. Who started it is the person behind it: by hand, through an agent, or through the runs above it.
    Anyone the step names in notDecidedBy is refused whatever their roles, such as whoever saved the version it
    approves."""
    del calls
    # `paused`: the step a decision was recorded on, once the run no longer waits on it.
    if paused is None:
        paused = PAYLOAD(WAITING(run.get("waiting") or {}).get("payload") or {})
    # `entries` iterates as `or []` did: a number in either list still fails the check rather than passing it.
    barred = {_person_in(x).lower() for x in entries(paused.get("notDecidedBy"))}
    if approver.email.lower() in barred:
        raise Forbidden("You are named as not deciding this review; another reviewer must.", code="not_decided_by")
    require_reviews_decide(review_teams(approver), str(run["team_id"]), "this review")
    if role := paused.get("reviewerRole"):
        team = str(run["team_id"])
        can(caller_of(approver), "reviews", "decide", team=team, from_any_team=True, role=str(role), what="this review")
    # Who started the run, and whoever the step names as having asked (an event's requester), under the same policy.
    asked = [await _started_by(rt, run), *entries(paused.get("requestedBy"))]
    require_not_own(approver, [_person_in(x) for x in asked], team=str(run["team_id"]), what="this run's review")


async def check_decider(rt: Runtime, approver: Principal, review_id: str) -> None:
    """The decision route's checks on a waiting run's review, without deciding it (canDecide)."""
    run = await _visible(rt, run_of(review_id))
    waiting = WAITING(run.get("waiting") or {})
    if not waiting:
        raise Conflict("This run is not waiting for a decision.", code="run_not_waiting")
    paused = PAYLOAD(waiting.get("payload") or {})
    by = await _finishers(rt, run, paused)
    if Finisher.ACCOUNT not in by:  # a sign-in task is assigned as a decision is, though nobody decides it
        _require_decidable(by)
    await _check_decider(rt, approver, run, held_calls(json_object(paused)))


# Why Reviews refuses a decision on a step it does not decide, by who finishes it.
FINISHED_ELSEWHERE = {
    Finisher.ACCOUNT: (
        "This run waits for an account: it goes on once its person connects theirs, or runs with the team login."
    ),
    Finisher.LINK: (
        "This step waits for an outside system, which answers it through its link. Whoever started the run reads the "
        "link in the run's details, with the API or `opsai runs show <run-id> --json`; when no person started it, "
        "whoever may edit the workflow does."
    ),
    Finisher.SERVICE: "This step waits for work that is still going: it goes on by itself when that work ends.",
    Finisher.TIME: "This step waits for its time to pass: it goes on by itself then.",
    Finisher.RUNS: "This step waits for the runs it started: it goes on by itself when they end.",
}


async def _finishers(rt: Runtime, run: Json, paused: ReviewPayload) -> frozenset[Finisher]:
    """Who may finish this paused step of `run` (ops_engine finished_by)."""
    store = DefinitionStore(EngineTransactions(rt.db))
    version = cast(int | None, run.get("version"))
    return await finishers(store, str(run["workflow_id"]), version, str(paused.get("node")), json_object(paused))


def _elsewhere(by: frozenset[Finisher]) -> str | None:
    """Who finishes a step Reviews does not decide, as a sentence; None for one it decides."""
    return None if Finisher.DECISION in by else FINISHED_ELSEWHERE[min(by)]


def _require_decidable(by: frozenset[Finisher]) -> None:
    """Refuses a decision on a step that waits for anything but one, naming who finishes it."""
    if (why := _elsewhere(by)) is not None:
        raise Conflict(why, code="connect_wait" if Finisher.ACCOUNT in by else "not_decided_in_reviews")


class Nothing:
    """No correction was sent."""


NOTHING = Nothing()


def _record_values(row: JsonValue) -> Json | None:
    """The values of one record (`{"values": {...}}`), or None when it is not one."""
    if not isinstance(row, dict):
        return None
    values = row.get("values")
    return values if isinstance(values, dict) else None


def _record_keys(row: JsonValue) -> set[str] | None:
    """The field names of one record (`{"values": {...}}`), or None when it is not one."""
    values = _record_values(row)
    return {str(k) for k in values} if values is not None else None


def _typed_onto(fields: Json, typed: Json) -> Json:
    """`fields` (a one-record read's fields, each a scored field) with each typed value in the field it names; a field
    nothing was typed in stays as read, so the next step reads `fields.<key>.value` as it does without a correction."""
    out = dict(fields)
    for key, value in typed.items():
        was = fields.get(key)
        out[key] = {**was, "value": value} if isinstance(was, dict) else {"value": value}
    return out


def correction(paused: ReviewPayload, inputs: Json | None) -> tuple[JsonValue | Nothing, Json | None]:
    """A reviewer's correction (`inputs.edited`) of the step's editable value, checked against it, and the inputs left
    for the option's call. A list of records keeps each record's `values` to the keys the read has; a dict keeps its own
    keys. A one-record read is editable on its fields (a dict) but shown to the console as one record, so the console's
    list of that one record is put back on the fields: the next step receives what it receives without a correction,
    with the typed values in. NOTHING when no correction was sent."""
    rest = dict(inputs or {})
    if "edited" not in rest:
        return NOTHING, inputs
    edited = rest.pop("edited")
    editable = paused.get("editable")
    if not isinstance(editable, dict):
        raise ValidationFailed("This review has nothing to correct.")
    was = editable.get("value")
    if isinstance(was, list):
        allowed: set[str] = set()
        for row in was:
            allowed |= _record_keys(row) or set()
        if not isinstance(edited, list):
            raise ValidationFailed("A correction lists the records, each with its values.")
        found: set[str] = set()
        for row in edited:
            keys = _record_keys(row)
            if keys is None:
                raise ValidationFailed("A correction lists the records, each with its values.")
            found |= keys
        unknown = sorted(found - allowed)
    elif isinstance(was, dict):
        shown = _read_in(paused.get("draft"))
        if isinstance(edited, list) and shown is not None and "records" not in shown:
            typed = _record_values(edited[0]) if len(edited) == 1 else None
            if typed is None:
                raise ValidationFailed("This read has one record; a correction lists that record's values.")
            unknown = sorted({str(k) for k in typed} - {str(k) for k in was})
            edited = _typed_onto(was, typed)
        elif isinstance(edited, dict):
            unknown = sorted({str(k) for k in edited} - {str(k) for k in was})
        else:
            raise ValidationFailed("A correction has the same fields as what was read.")
    else:
        raise ValidationFailed("This review's value cannot be corrected.")
    if unknown:
        raise ValidationFailed(f"A correction names fields the read does not have: {', '.join(unknown)}.")
    return edited, rest or None


QUESTION_ANSWERED = "This question already has its answer, and the run went on with it."


def _hash_of(paused: ReviewPayload, resume: Decision) -> str:
    return answer_hash(cast(Json, resume), json_object(paused.get("editable")).get("value"))


def _require_same(by: frozenset[Finisher], paused: ReviewPayload, was: Decision, now: Decision) -> None:
    """Refuses an answer to a decided step that is not the one it was decided with, so nobody is told their values were
    used when they were not. A question's answer is its reason; a review's reason explains its decision and does not
    change it."""
    same = was.get("decision") == now.get("decision") and was.get("option") == now.get("option")
    if Finisher.LINK in by:
        if not same or was.get("reason") != now.get("reason"):
            raise Conflict(QUESTION_ANSWERED, code="already_decided")
    elif not same:
        raise Conflict(
            f"This review was already decided: {was.get('option') or was.get('decision')}.", code="already_decided"
        )
    elif _hash_of(paused, was) != _hash_of(paused, now):
        raise Conflict(OTHER_VALUES, code="already_decided")


def _refuse_revoked(run: Json) -> None:
    if run.get("status") == "cancelled" and run.get("outcome") == REQUEST_REVOKED:
        raise Conflict(
            "This request was revoked, so there is nothing left to decide. No access was granted.",
            code=REQUEST_REVOKED,
        )


async def decide(
    rt: Runtime,
    approver: Principal,
    run_id: str,
    *,
    decision: str,
    reason: str | None,
    step_up_token: str | None = None,
    inputs: Json | None = None,
    amount: float | None = None,
) -> EngineReview:
    """Records the decision as the run's resume work row; a repeat of the same decision returns the review, a
    different one is refused. The person who started the run decides its review only while they hold Approvals decide
    in the run's team. 409 `run_not_waiting` once the step's time limit has passed, whether or not a worker has come
    to it.

    A decision that approves a write (an option's call, or Approve on a step that `approves` a tool node) follows the
    v1 levy rule (hitl_facade.decide): the reviewer's inputs are validated against the option's declaration, the
    operation's approving team and step-up are checked, and once its policy's number of people have approved, one
    token is minted bound to that call's thread, step, operation and input hash. The tool node sends exactly that
    call with that token; without it the gateway refuses the write."""
    runs = _runs(rt)
    review_id, run_id = run_id, run_of(run_id)
    run = await _visible(rt, run_id)
    _refuse_revoked(run)
    waiting: Waiting = WAITING(run.get("waiting") or {})
    if waiting and review_id not in (run_id, step_id(run, PAYLOAD(waiting.get("payload") or {}))):
        waiting = {}  # an earlier review step of this run: answered from its decision below
    if not waiting:
        if earlier := await _decision_of(rt, run, review_id):
            # A repeat is answered only to someone who may decide the step it was recorded on, before it says what was
            # decided.
            decided = PAYLOAD(RESUME_ROW(earlier).get("payload") or {})
            await _check_decider(rt, approver, run, held_calls(json_object(decided)), decided)
            by = await _finishers(rt, run, decided)
            if _elsewhere(by) is not None:
                raise Conflict("This run is not waiting for a decision.", code="run_not_waiting")
            was = DECISION(RESUME_ROW(earlier).get("resume") or {})
            now: Decision = {"decision": decision, "reason": reason}
            if decision in (was.get("decision"), was.get("option")):
                # A choice taken may be repeated by what it came to (approved) too.
                taken = str(was.get("option") or decision)
                try:
                    now = await _answer(
                        rt, run, decided, taken, by=approver.email, reason=reason, inputs=inputs, amount=amount
                    )
                except ValidationFailed as e:
                    raise Conflict(OTHER_VALUES, code="already_decided") from e
            _require_same(by, decided, was, now)
            return await view(rt, run, earlier)
        raise Conflict("This run is not waiting for a decision.", code="run_not_waiting")
    paused = PAYLOAD(waiting.get("payload") or {})
    by = await _finishers(rt, run, paused)
    _require_decidable(by)
    resume = await _answer(rt, run, paused, decision, by=approver.email, reason=reason, inputs=inputs, amount=amount)
    call = json_object(resume.get("call")) or None
    # An approval is checked against the call it sends; a rejection against every write the step holds.
    await _check_decider(rt, approver, run, [call] if call is not None else held_calls(json_object(paused)))
    review_id = step_id(run, paused)
    if call is not None:
        if await limit_passed(rt.db, run_id, json_object(waiting)):
            raise Conflict(TOO_LATE, code="run_not_waiting")
        # Every review step records when it opened. For one that did not, the run's last change stands in: its round
        # starts with no approvals, keeps those given since, and starts over if the run is recorded as waiting again.
        opened = str(paused.get("openedAt") or run["updated_at"])
        approval = await _approve_call(rt, approver, run, paused, resume, step_up_token=step_up_token, opened=opened)
        if approval is None:
            waiting_on_more = await view(rt, run)
            waiting_on_more["status"] = "in_review"
            return waiting_on_more
        # A reference to the recorded approvals, never the token: the worker mints the token from them when it calls
        # the gateway, so no token is stored in the queue, the journal or a run's detail.
        resume["approval"] = approval
    try:
        row, created = await enqueue_resume(rt.db, run_id, dict(waiting), dict(resume))
    except TimeLimitPassedError as e:
        if call is not None:
            await ReviewStore(rt.db).withdraw(run_id, review_id, str(call["step"]), approver.email)
        _refuse_revoked(await _visible(rt, run_id))
        raise Conflict(TOO_LATE, code="run_not_waiting") from e
    except BaseException:
        # Nothing was queued, so the review takes another answer again, unless someone's was queued meanwhile.
        if call is not None and await _decision_of(rt, run, review_id) is None:
            await ReviewStore(rt.db).reopen(run_id, review_id)
            await _tell(rt, approver, run, paused, resume, unsent=True)
        raise
    if created:
        await runs.update(run_id, status="queued", waiting=None)
    # A revoke that landed since the run was read, whoever queued the decision: a cancelled run is never written
    # again, so nothing follows, and a row already taken back holds no decision to answer with.
    after = await _visible(rt, run_id)
    if after.get("outcome") == REQUEST_REVOKED:
        if created:
            await withdraw_resume(rt.db, str(row["dedupe_key"]))
        if call is not None:
            await ReviewStore(rt.db).withdraw(run_id, review_id, str(call["step"]), approver.email)
    _refuse_revoked(after)
    if not created:
        _require_same(by, paused, DECISION(RESUME_ROW(row["payload"]).get("resume") or {}), resume)
        return await view(rt, run, row["payload"])
    await EventLog(rt.db).append(
        thread_id=run_id,
        team_id=cast(str, run["team_id"]),
        run_id=run_id,
        type_="decided",
        # enqueue_resume's key read `node` already, so it is there.
        node=str(waiting.get("node")),
        data={"decision": resume.get("decision"), "option": resume.get("option"), "decidedBy": approver.email},
    )
    cases = CaseStore(rt.db)
    case_id = (await cases.cases_of_runs([run_id])).get(run_id)
    if case_id is not None:
        # The decision is on the case's timeline too: the case reads as the issue's whole history.
        detail = {"decision": resume.get("decision"), "option": resume.get("option"), "reason": reason}
        await cases.add_event(case_id, "decision", ref=review_id, detail=detail, by=approver.email)
    return await view(rt, run, row["payload"], case_id=case_id or "")


async def _answer(
    rt: Runtime,
    run: Json,
    paused: ReviewPayload,
    decision: str,
    *,
    by: str,
    reason: str | None,
    inputs: Json | None,
    amount: float | None,
) -> Decision:
    """What the person `by` answers to the step `paused`, checked against what the step takes, as its resume holds
    it: the choice, the call it sends with their values, their corrections and the values typed for the workflow."""
    edited, inputs = correction(paused, inputs)
    options = _options(paused)
    call: Json | None = None
    # The key fields a person confirmed are about the read, never a value for the call.
    given = {k: v for k, v in (inputs or {}).items() if k != "confirmed"}
    # Beside a step's own call, a typed action's inputs are checked against the action below.
    typed_in = {} if paused.get("taskType") else given
    as_proposed = False
    if options:
        if decision not in options:
            raise ValidationFailed(f"This review is decided with one of: {', '.join(options)}.")
        # The reject option rejects, as Reject does on a step without options; every other option approves its call.
        resume: Decision = {"decision": "rejected" if decision == "reject" else "approved", "option": decision}
        chosen = next((o for o in _listed_options(paused) if o.get("name") == decision), None)
        if chosen is not None and chosen.get("call"):
            from .hitl_facade import option_call  # noqa: PLC0415 - hitl_facade imports this module

            asks = {str(i.get("name")) for i in entries(chosen.get("inputs")) if isinstance(i, dict)}
            call = option_call(json_object(chosen), inputs if "confirmed" in asks else given, amount, reason)
        elif proposed := _choice_calls(paused).get(decision):
            call, as_proposed = _as_proposed(proposed, typed_in, amount), True
    else:
        if decision not in DEFAULT_DECISIONS:
            raise ValidationFailed("This review is approved or rejected.")
        resume = {"decision": "approved" if DEFAULT_DECISIONS[decision] == "approve" else "rejected"}
        if resume.get("decision") == "approved" and (proposed := paused.get("call")):
            call, as_proposed = _as_proposed(proposed, typed_in, amount), True
    await _check_required_fields(rt, run, paused, edited, resume)
    if paused.get("taskType"):
        rest = dict(inputs or {})
        confirmed = rest.pop("confirmed", None)
        action = await _typed_action(rt, run, paused, str(resume.get("option") or DEFAULT_DECISIONS[decision]))
        if action.get("requires"):
            _check_requirement(str(action["requires"]), paused, confirmed, edited)
            resume["confirmed"] = confirmed
        if rest and (call is None or as_proposed):
            # A typed action's own inputs (a Reject's assignee) travel to the workflow with the decision.
            resume["inputs"] = _action_inputs(action, rest)
    resume["reason"] = reason
    resume["by"] = by
    if not isinstance(edited, Nothing) and resume.get("decision") == "approved":
        resume["edited"] = edited
    if call is not None:
        resume["call"] = call
    return resume


async def _approve_call(
    rt: Runtime,
    approver: Principal,
    run: Json,
    paused: ReviewPayload,
    resume: Decision,
    *,
    step_up_token: str | None,
    opened: str,
) -> Approval | None:
    """Records `approver`'s answer `resume`, which sends a call, in the run's team and returns the approval reference
    ({step, inputHash, approvers}) once as many distinct people as the call's policy names have given this same answer
    since the review `opened`; None while more are needed, with the answer logged for whoever comes next."""
    # Indexed as before: a call missing its tool, input or step fails here rather than approving.
    call = json_object(resume.get("call"))
    tool = str(call["tool"])
    policy = await policy_of(rt, tool)  # its approving team was checked with the decider (_check_decider)
    if policy.step_up or workspace_step_up(approver):
        require_step_up(rt, approver.email, step_up_token)
    digest = input_hash(call["input"])
    run_id, team_id, review = str(run["id"]), str(run["team_id"]), step_id(run, paused)
    found = await ReviewStore(rt.db).approve(
        run_id,
        str(call["step"]),
        approver.email,
        digest,
        needed=policy.approvers,
        team_id=team_id,
        asked_at=opened,
        review=review,
        answer=_hash_of(paused, resume),
        others=held_steps(json_object(paused)),
    )
    if found is None:
        raise Forbidden("You already approved this; a second, different person has to approve it.")
    if len(found) < policy.approvers:
        await _tell(rt, approver, run, paused, resume)
        return None
    return {"step": str(call["step"]), "tool": tool, "inputHash": digest, "approvers": found}


async def _tell(
    rt: Runtime, approver: Principal, run: Json, paused: ReviewPayload, resume: Decision, *, unsent: bool = False
) -> None:
    """Logs `approver`'s answer `resume` to the step `paused`, for whoever reads the review next."""
    await tell(
        rt.db,
        thread_id=str(run["id"]),
        team_id=str(run["team_id"]),
        run_id=str(run["id"]),
        review=step_id(run, paused),
        by=approver.email,
        answer=_hash_of(paused, resume),
        said=_said(paused, resume),
        unsent=unsent,
    )


def _said(paused: ReviewPayload, resume: Decision) -> Said:
    """An answer in words: the choice's label, each value of its call or of the read the person changed, and why."""
    option = resume.get("option")
    label = next((o.get("label") for o in _listed_options(paused) if o.get("name") == option), None)
    proposed = _choice_calls(paused).get(str(option)) if option else paused.get("call")
    changes = changed_inputs(proposed, resume.get("call")) + typed_inputs(json_object(resume.get("inputs")))
    if "edited" in resume:
        read = document_read(paused.get("draft"), paused, None)
        labels = {f["key"]: f["label"] for f in read["schema"]} if read is not None else {}
        was = _values_of(json_object(paused.get("editable")).get("value"))
        changes += changed_records(was, _values_of(resume.get("edited")), labels)
    return {
        "option": str(label or str(option).capitalize()) if option else None,
        "changes": changes,
        "reason": cast(str | None, resume.get("reason")),
    }


def _values_of(editable: JsonValue) -> list[Json]:
    """The values of each record of a step's editable value: a list of records, or one record's scored fields."""
    if isinstance(editable, list):
        return [_record_values(row) or {} for row in editable]
    fields = json_object(editable).items()
    return [{k: v.get("value") if isinstance(v, dict) and "value" in v else v for k, v in fields}]


async def _typed_action(rt: Runtime, run: Json, paused: ReviewPayload, port: str) -> Json:
    """The task type's action that leads to `port`, from the type version the step names in the run's team; empty when
    it has none."""
    ref = an_object(paused.get("taskType"), "the step's taskType")
    types = await task_type_store(rt, str(run["team_id"]))
    _, record = await types.published(str(ref["id"]), cast(int | None, ref.get("version")))
    # Each action is read as an object up to the one that matches, as `.get` on each did.
    actions = (an_object(a, "a task type's action") for a in entries(record.get("actions")))
    none: Json = {}
    return next((a for a in actions if a.get("port") == port), none)


# An action input naming a person (a task type's `format: person`), and the shape that names one.
PERSON = "person"


def _is_email(text: str) -> bool:
    """One "@", a local part and a dotted domain with no whitespace. Plain splits, not a regex, so a long
    hostile string costs linear time."""
    local, at, domain = text.partition("@")
    if not at or "@" in domain or not local or any(c.isspace() for c in text):
        return False
    labels = domain.split(".")
    return len(labels) >= 2 and all(labels)


def _action_inputs(action: Json, inputs: Json) -> Json:
    """The inputs `action` declares, checked: one it does not declare, or a required one left out, is refused naming
    it, so a misspelt assignee never silently leaves the task with the team."""
    declared: dict[str, Json] = {}
    for raw in entries(action.get("inputs")):
        i = an_object(raw, "an action's input")
        declared[str(i["name"])] = i
    if unknown := sorted(set(inputs) - set(declared)):
        raise ValidationFailed(f"This action takes no {', '.join(unknown)}.")
    if missing := sorted(n for n, i in declared.items() if i.get("required") and inputs.get(n) in (None, "")):
        raise ValidationFailed(f"This action needs {', '.join(missing)}.")
    # A person is named by email, as assignments are; empty leaves the task with the team's queue.
    if named := sorted(
        n
        for n, i in declared.items()
        if i.get("format") == PERSON and inputs.get(n) not in (None, "") and not _is_email(str(inputs[n]))
    ):
        raise ValidationFailed(f"{', '.join(named)} names a person by email.")
    return dict(inputs)


def _key_fields_left(paused: ReviewPayload, confirmed: JsonValue) -> int:
    """How many key fields of the step's read are not in `confirmed` (record index to field keys), counted as the
    console's keyFieldsLeft counts them; 0 when the read marks none or there is no read."""
    read = document_read(paused.get("draft"), paused, None)
    if read is None:
        return 0
    # Keyed by the record's index as a string ("0"), or as a number by a caller that built the mapping itself.
    given = cast("dict[object, JsonValue]", confirmed) if isinstance(confirmed, dict) else {}
    keys = [f["key"] for f in read["schema"] if f["keyField"]]
    left = 0
    for i in range(len(read["records"])):
        seen = given.get(str(i), given.get(i))
        done = {str(k) for k in seen} if isinstance(seen, list) else set[str]()
        left += sum(k not in done for k in keys)
    return left


def _key_fields_confirmed(paused: ReviewPayload, confirmed: JsonValue, _edited: JsonValue | Nothing) -> None:
    if left := _key_fields_left(paused, confirmed):
        what = "1 key field" if left == 1 else f"{left} key fields"
        raise ValidationFailed(f"Confirm {what} before approving.", code="key_fields_unconfirmed")


def _required_fields_filled(paused: ReviewPayload, _confirmed: JsonValue, edited: JsonValue | Nothing) -> None:
    """Every required field has a value in what the next step receives, whether or not the read needed a person."""
    _refuse_empty_required(paused, edited)


# What a task type's action can wait for (its `requires`), checked on the decision as the console blocks the button,
# so a call that skips the console cannot approve values nobody checked. The third argument is the reviewer's
# correction (`edited`), which replaces the read's values for the next step.
REQUIREMENTS: dict[str, Callable[[ReviewPayload, JsonValue, JsonValue | Nothing], None]] = {
    "key_fields_confirmed": _key_fields_confirmed,
    "required_fields_filled": _required_fields_filled,
}


def _check_requirement(name: str, paused: ReviewPayload, confirmed: JsonValue, edited: JsonValue | Nothing) -> None:
    check = REQUIREMENTS.get(name)
    if check is None:
        # A type naming a rule this service cannot check is refused rather than approved unchecked.
        raise ValidationFailed(
            f"This action waits for {name}, which cannot be checked here.", code="unknown_requirement"
        )
    check(paused, confirmed, edited)


def _refuse_empty_required(paused: ReviewPayload, edited: JsonValue | Nothing) -> None:
    """Refuses (400, code `required_fields_empty`, `details.fields`) while a required field of the read has no value in
    what the next step receives: the reviewer's `edited` records when sent, else the read as paused. 400 and not 409,
    because the console reads every 409 on a decision as "decided elsewhere". A review with no read has nothing to
    check."""
    read = document_read(paused.get("draft"), paused, None if isinstance(edited, Nothing) else {"edited": edited})
    if read is None:
        return
    # A read whose values were corrected is judged on those, one set per record; an uncorrected one on its own.
    received = read["corrected"] if read["corrected"] is not None else [r["values"] for r in read["records"]]
    left: set[str] = set()
    for values in received:
        left.update(required_empty(read["schema"], values))
    named = [f for f in read["schema"] if f["key"] in left]
    if named:
        raise ValidationFailed(
            f"Fill the required fields before approving: {', '.join(f['label'] for f in named)}.",
            code="required_fields_empty",
            details={"fields": [f["key"] for f in named]},
        )


CONFIRM_NEEDS_REQUIRED = "confirmNeedsRequired"


async def _required_for_every_read(rt: Runtime, team: str) -> bool:
    """Whether `team` chose that every read waits for its required fields (confirmNeedsRequired = every), read live as
    documents-service reads it at Confirm: the team's choice, else the account's (`*`). A team that chose nothing, no
    platform, no tenant yet or a policy that cannot be read keeps the default, a read no model reply answered."""
    if rt.policies is None:
        return False
    try:
        held = json_object(await rt.policies.value(CONFIRM_NEEDS_REQUIRED))
    except (NoTenantError, PolicyUnread):
        return False
    return (held.get(team) if team in held else held.get("*")) == "every"


async def _check_required_fields(
    rt: Runtime, run: Json, paused: ReviewPayload, edited: JsonValue | Nothing, resume: Decision
) -> None:
    """Approve of a read waits for its required fields to have values: always when no model reply answered the read,
    and for any read when the team chose so. Mark exception, Reject and every other option are not held."""
    if resume.get("decision") != "approved" or resume.get("option") not in (None, "approve"):
        return
    read = document_read(paused.get("draft"), paused, None)
    if read is None:
        return
    if read["reason"] is None and not await _required_for_every_read(rt, str(run["team_id"])):
        return
    _refuse_empty_required(paused, edited)


async def run_as_team_account(rt: Runtime, me: Principal, review_id: str) -> EngineReview:
    """Run as the team account: the step waiting for a person's own account goes on with the app's team
    account in its place, for someone the roles grid lets use it, on an app that has one. The run is queued; the view
    of the task is returned as it now stands. 409 `run_not_waiting` once the step's time limit has passed."""
    run = await _visible(rt, run_of(review_id))
    waiting = WAITING(run.get("waiting") or {})
    paused = PAYLOAD(waiting.get("payload") or {})
    wait = connect_wait(paused) if Finisher.ACCOUNT in await _finishers(rt, run, paused) else None
    if not waiting or wait is None or review_id not in (str(run["id"]), step_id(run, paused)):
        raise Conflict("This run is not waiting for an account.", code="run_not_waiting")
    app = wait["app"] or "This app"
    require_team_account_use(me, team_id=str(run["team_id"]), what=f"{app}'s team login")
    if not wait["teamAccount"]:
        raise Conflict(
            f"{app} has no team login to run as; its person signs in with their own.", code="no_team_account"
        )
    resume: Decision = {"teamAccount": {"by": me.email}}
    run_id, team_id, pause = str(run["id"]), str(run["team_id"]), json_object(dict(waiting))
    try:
        await resumed(rt.db, run_id, team_id, pause, dict(resume), source="team_account")
    except TimeLimitPassedError as e:
        raise Conflict(TOO_LATE, code="run_not_waiting") from e
    return await view(rt, await _visible(rt, str(run["id"])))
