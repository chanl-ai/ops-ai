"""The v2 compiler: a definition becomes a LangGraph StateGraph, and every node runs inside one wrapper.

State is one channel per node instance (`node:<id>`) holding a small envelope `{port, stepId, iteration, out}`, plus
`input`, the run's payload. An out port is a conditional edge reading the envelope's port; a port with no connection
ends the branch (only End has none once a definition passes its checks).

The wrapper (docs/architecture/workflow-runner.md section 4): before a node runs it reads the journal for its run,
node and iteration. A recorded `ok` row (or a `pinned` one, in a test run) returns that output and runs nothing. A
dangling write (its row still `running` after a crash) is reconciled by its key with the tool gateway and never sent
again: found means done, absent means the error port. Otherwise the wrapper writes an attempt row, runs the executor
under a per-attempt timeout and finishes the row, retrying by the type's effects class.

The run id, lease generation and mode come from the LangGraph config's `configurable`, under the same keys the v1 runs
use (`thread_id`, `lease_generation`, `run_id`), so the checkpointer's fence and the gateway's see them.
"""

from __future__ import annotations

import asyncio
import json
import math
import operator
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from typing import Any, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph._internal._constants import CONFIG_KEY_SCRATCHPAD  # pyright: ignore[reportMissingTypeStubs]
from langgraph.config import get_config
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.types import interrupt

from ops_checkpointer import LeaseSupersededError
from ops_contracts import readings as readings_contract
from ops_contracts.errors import CODES, code_of
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import ENDINGS
from ops_store.database import connection_lost
from ops_store.retry import try_again

from . import ai_steps
from .definition import FALLBACK, MAPPING_PREFIX, TEXT_PATH, NodeInstance, WorkflowDefinition
from .journal import Journal, StepRow, StepStatus, first_try, never_sent, sent_and_unanswered
from .journal import error_of as _error_of
from .node_types import CASE_PRIORITIES, DEFAULT_MAX_ITEMS, RETRY_BY_EFFECTS, NodeType, Retry, TypeRegistry
from .ports import (
    AS_TEAM_ACCOUNT,
    STEP_ACCOUNTS,
    AgentRequest,
    AgentResult,
    CaseNotFoundError,
    CaseTypeNotFoundError,
    DocumentsPort,
    DocumentsRefusedError,
    EnginePorts,
    OutsideAnswerError,
    RunPort,
    RunRefusedError,
    StartedRun,
    ToolResult,
    is_outside,
)

log = get_logger("ops_engine.compiler")

CHANNEL = "node:"
INPUT = "input"
DEFAULT_OPTIONS = {"approved": "approve", "rejected": "reject"}


# The wait between attempts; tests replace it to record the backoff instead of sleeping through it.
sleep = asyncio.sleep
# The clock a step's total duration is read by; tests replace it to move time on without waiting.
monotonic = time.monotonic

# The run config's count of the passes the worker still gives a run after this one; absent, there is no later pass.
PASSES_LEFT = "passes_left"


def channel(node_id: str) -> str:
    return f"{CHANNEL}{node_id}"


class WriteInDoubtError(OutsideAnswerError):
    """A write's gateway call is still running, so whether it happened is not known yet. Never a reason to send it
    again; the run is tried again later."""


class StepError(ValueError):
    """A step's refusal that carries a sentence for people (`plain`) beside its technical text (`str()`). `code` is
    its code in the one error model (ops_contracts.errors.CODES); a step's own refusal is an input it cannot run."""

    def __init__(self, plain: str, detail: str, *, code: str = "input_invalid") -> None:
        super().__init__(detail)
        self.plain = plain
        self.code = code


class NodeFailedError(RuntimeError):
    """A node used every attempt its effects class allows and its type has no error port to route the failure to.
    `str()` is the plain message the run shows people; `detail` is the technical text, also kept on the step's row."""

    def __init__(
        self,
        plain: str,
        detail: str,
        *,
        code: str = "internal_error",
        step: str | None = None,
        step_name: str | None = None,
        attempt: int | None = None,
        of: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(plain)
        self.plain = plain
        self.detail = detail
        self.code, self.step, self.step_name, self.attempt, self.of = code, step, step_name, attempt, of
        self.retry_after = retry_after


# What a run says when a write's result is uncertain: it fails, and nothing sends the write again.
UNCERTAIN = "the write may have run; check before retrying"


class WriteUncertainError(NodeFailedError):
    """A write that may have happened: the system timed out or answered 5xx after it was sent, the gateway lost the
    call, or it was still running at the step's deadline. The run fails at once, never retried by a pass."""

    def __init__(
        self,
        plain: str,
        detail: str,
        *,
        step: str | None = None,
        step_name: str | None = None,
        attempt: int | None = None,
    ) -> None:
        super().__init__(plain, detail, code="write_uncertain", step=step, step_name=step_name, attempt=attempt)


class WriteNeedsPersonError(WriteUncertainError):
    """An uncertain write whose gateway died and whose class cannot settle it (`unsafe`, or a read that cannot
    tell): the run pauses as Stuck for a person to decide, instead of failing."""


def technical(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


def failure_code(e: BaseException) -> str:
    """The error model's code for an exception a step raised: a deadline is `step_too_long`, a step's own refusal its
    code, a service error its code when the model knows it, an error that crossed a port (an app, tool or model call)
    the app or tool failing, a dropped connection (a service's or the database's) or a database that let another save go
    first an outage, and anything else the engine's own fault."""
    if isinstance(e, TimeoutError):
        return "step_too_long"
    if isinstance(e, StepError):
        return e.code
    code = getattr(e, "code", None)
    if isinstance(code, str) and code.lower() in CODES:
        return code.lower()
    if is_outside(e):
        return "tool_failed"
    # A connection refused or reset (the gateway or the database restarting) is an outage a later try rides out.
    return "unavailable" if isinstance(e, OSError) or connection_lost(e) or try_again(e) else "internal_error"


# The failures that say a service, the model gateway or the database was away, and nothing about the step's work.
OUTAGES = frozenset(
    {"unavailable", "model_unavailable", "guardrail_unavailable", "provider_unreachable", "provider_timeout"}
)


def retry_after_of(e: BaseException) -> float | None:
    """The wait a provider asked for (a 429's Retry-After), when the exception carries one."""
    value = getattr(e, "retry_after_s", None) or getattr(e, "retry_after", None)
    return float(value) if isinstance(value, int | float) and value > 0 else None


def plain_failure(step: str, e: BaseException, attempts: int) -> str:
    """What people read when a step fails for good: the step's own sentence when it wrote one, else which step failed.
    The exception's text stays on the step's row, never in this message."""
    if isinstance(e, StepError):
        return e.plain
    tried = f" after {attempts} attempts" if attempts > 1 else ""
    return f"{step} failed{tried}, so the run stopped. The step shows the technical detail."


@dataclass(frozen=True)
class Outcome:
    port: str
    out: Any = None


@dataclass
class Answers:
    """`known` is how many answers the pass started with (`_decided()`), and `used` the pauses it has moved past."""

    known: int = 0
    used: set[int] = dataclass_field(default_factory=set[int])
    # How a tool step's wait for a sign-in ended, for a later try whose call is refused the same way.
    signed_in: Json | None = None


@dataclass(frozen=True)
class NodeCall:
    run_id: str
    node: NodeInstance
    type: NodeType
    iteration: int
    attempt: int
    key: str
    params: Json
    generation: int | None
    ports: EnginePorts
    run_input: Any
    # The run so far as mappings read it ({input, nodes}), and the definition, for a step that names another node.
    scope: Mapping[str, JsonValue]
    definition: WorkflowDefinition | None = None
    # When the step's first attempt began, the same for every later attempt and for the pass after a wait.
    started_at: str | None = None
    # What this pass has read of its step's answers, shared by all its tries.
    answers: Answers = dataclass_field(default_factory=Answers)


Executor = Callable[[NodeCall], Awaitable[Outcome]]


def lookup(path: str, scope: Mapping[str, Any]) -> Any:
    """`$.input.a.b` or `$.nodes.<id>.out.c` read from the run; a missing step reads as None."""
    here: Any = scope
    for part in path[len(MAPPING_PREFIX) :].split("."):
        if isinstance(here, Mapping):
            here = cast(Mapping[str, JsonValue], here).get(part)
        elif isinstance(here, list) and part.isdigit() and int(part) < len(cast(list[Any], here)):
            here = cast(list[Any], here)[int(part)]
        else:
            return None
    return here


def _text(value: Any) -> str:
    """A value filled into text, which people read (a Human Task's title, a case's subject or note). A decimal number
    gets thousands separators and, when it has at most two places, both of them (2140.55 is "2,140.55", 1240.0 is
    "1,240.00"); integers and strings are left as they are, so years, counts and ids never gain commas. A whole-value
    path keeps its type and never comes here."""
    if value is None:
        return ""
    if isinstance(value, float) and math.isfinite(value):
        return f"{value:,.2f}" if round(value, 2) == value else f"{value:,}"
    return str(value)


def resolve(value: Any, scope: Mapping[str, Any]) -> Any:
    """A whole-value path reads the value with its type; paths in braces inside a text are filled in as text."""
    if isinstance(value, str) and value.startswith(MAPPING_PREFIX):
        # `$.a ?? $.b`: the first path that reads something, so a step after an optional one reads either.
        for path in value.split(FALLBACK):
            found = lookup(path.strip(), scope)
            if found is not None:
                return found
        return None
    if isinstance(value, str) and "{$." in value:
        return TEXT_PATH.sub(lambda m: _text(lookup(m.group(1), scope)), value)
    if isinstance(value, dict):
        return {k: resolve(v, scope) for k, v in cast(Json, value).items()}
    if isinstance(value, list):
        return [resolve(v, scope) for v in cast(list[Any], value)]
    return value


def scope_of(state: Mapping[str, JsonValue]) -> Json:
    nodes: Json = {k[len(CHANNEL) :]: v for k, v in state.items() if k.startswith(CHANNEL) and v is not None}
    return {"input": state.get(INPUT), "nodes": nodes}


# ── executors ──


async def trigger_payload(call: NodeCall) -> Outcome:
    return Outcome("payload", call.run_input)


async def data_set(call: NodeCall) -> Outcome:
    return Outcome("out", dict(cast(Json, call.params.get("values") or {})))


async def data_transform(call: NodeCall) -> Outcome:
    """One path expression over the run; a missing path takes the error port.

    The expression is read from the node as written. Resolve would already have
    turned a found path into the value, so a missing path and a found one would
    look the same.
    """
    expr = str(call.node.parameters.get("expression") or call.params.get("expression") or "")
    name = str(call.params.get("as") or call.node.parameters.get("as") or "value")
    if not expr.startswith(MAPPING_PREFIX):
        return Outcome("error", {"error": f"{expr!r} is not a path", "code": "bad_path"})
    found = lookup(expr, call.scope)
    if found is None:
        return Outcome("error", {"error": f"{expr} read nothing", "code": "bad_path"})
    return Outcome("out", {name: found})


async def data_filter(call: NodeCall) -> Outcome:
    """Keep or drop items by field predicates. Not a second If: one list in, counts out."""
    items = call.params.get("items")
    if not isinstance(items, list):
        return Outcome("error", {"error": "Filter read no list.", "code": "not_a_list"})
    conditions = cast(list[Mapping[str, JsonValue]], call.params.get("conditions") or [])
    combine = call.params.get("combine") or "all"
    kept: list[Any] = []
    dropped: list[Any] = []
    for item in cast(list[Any], items):
        results: list[bool] = []
        for raw in conditions:
            cond: Json = dict(raw)
            left: Any = cond.get("left")
            if isinstance(item, Mapping) and isinstance(left, str) and not left.startswith(MAPPING_PREFIX):
                cond = {**cond, "left": cast(Mapping[str, JsonValue], item).get(left)}
            results.append(_holds(cond))
        ok = any(results) if combine == "any" else bool(results) and all(results)
        (kept if ok else dropped).append(item)
    out = {"kept": kept, "dropped": dropped, "keptCount": len(kept), "droppedCount": len(dropped)}
    return Outcome("kept" if kept else "dropped", out)


async def data_compute(call: NodeCall) -> Outcome:
    """Calculate: the formulas as the definition holds them, never resolved, so no value from the run can become
    code; the run's data reaches them only as the resolved values, by name."""
    if call.ports.expressions is None:
        raise RuntimeError("no expressions port: this worker cannot evaluate formulas")
    formulas = {str(k): str(v) for k, v in dict(call.node.parameters.get("expressions") or {}).items()}
    out, why = await call.ports.expressions.evaluate(formulas, dict(cast(Json, call.params.get("values") or {})))
    if out is None:
        return Outcome("error", {"error": why, "code": "formula_failed"})
    return Outcome("out", out)


_COMPARE: dict[str, Callable[[Any, Any], bool]] = {
    "eq": operator.eq,
    "ne": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


def _holds(condition: Mapping[str, JsonValue]) -> bool:
    left, op, right = condition.get("left"), str(condition.get("op")), condition.get("right")
    if op == "exists":
        return left is not None
    if op == "empty":
        return left in (None, "", [], {})
    if op == "contains":
        return isinstance(left, str | list | dict) and right in cast(Any, left)
    try:
        return bool(_COMPARE[op](left, right))
    except TypeError:
        return False  # a comparison across types (None > 100) is false, not a failed run


def _absent(path: str, scope: Mapping[str, JsonValue]) -> bool:
    """Whether `path` names a key its parent lacks: a field the run's input or a step that ran never had. A value
    present as null is not absent, and neither is anything under a step that did not run (a branch not taken), which
    a rule after a merge may read."""
    parts = path[len(MAPPING_PREFIX) :].split(".")
    if parts[0] == "nodes" and (
        len(parts) < 2 or parts[1] not in cast(Mapping[str, JsonValue], scope.get("nodes") or {})
    ):
        return False
    here: Any = scope
    for part in parts:
        if isinstance(here, Mapping):
            if part not in here:
                return True
            here = cast(Mapping[str, JsonValue], here)[part]
        elif isinstance(here, list) and part.isdigit():
            if int(part) >= len(cast(list[Any], here)):
                return True
            here = cast(list[Any], here)[int(part)]
        else:
            return here is not None
    return False


def _refuse_missing_reads(call: NodeCall, raw: JsonValue) -> None:
    """A rule that reads a field the run does not have fails the step. Taken as false, a missing value sent the run
    the other way, past an approval, and the run still ended green. Exists and Is empty are the rules that ask; a
    value present as null still compares as before (`_holds`)."""
    for cond in cast(list[Mapping[str, JsonValue]], raw if isinstance(raw, list) else []):
        if str(cond.get("op")) in ("exists", "empty"):
            continue
        for side in ("left", "right"):
            path = cond.get(side)
            if isinstance(path, str) and path.startswith(MAPPING_PREFIX) and _absent(path, call.scope):
                name = call.node.name or call.node.id
                raise StepError(
                    f"{name} could not decide: it reads {path}, which this run does not have.",
                    f"{call.node.id}: {side} {path} read nothing",
                )


async def flow_if(call: NodeCall) -> Outcome:
    _refuse_missing_reads(call, call.node.parameters.get("conditions"))
    conditions = cast(list[Mapping[str, JsonValue]], call.params.get("conditions") or [])
    results = [_holds(c) for c in conditions]
    passed = any(results) if call.params.get("combine") == "any" else all(results)
    return Outcome("true" if passed else "false", {"result": passed})


async def flow_switch(call: NodeCall) -> Outcome:
    """The first way out whose rules hold, in the order the builder listed them; otherwise when none does. Otherwise
    carries every rule it tried, with the value each read, so a run shows why no case matched."""
    for raw in cast(list[Mapping[str, JsonValue]], call.node.parameters.get("cases") or []):
        _refuse_missing_reads(call, raw.get("conditions"))
    cases = cast(list[Mapping[str, JsonValue]], call.params.get("cases") or [])
    for case in cases:
        results = [_holds(c) for c in cast(list[Mapping[str, JsonValue]], case.get("conditions") or [])]
        if results and (any(results) if case.get("combine") == "any" else all(results)):
            return Outcome(str(case["name"]), {"case": str(case["name"])})
    tried = [
        {"case": str(case.get("name")), **{k: c.get(k) for k in ("left", "op", "right")}}
        for case in cases
        for c in cast(list[Mapping[str, JsonValue]], case.get("conditions") or [])
    ]
    return Outcome("otherwise", {"case": "otherwise", "tried": tried})


_NUMBER = re.compile(r"^[-+]?(\d{1,3}(,\d{3})+|\d+)?(\.\d+)?$")


NUMERIC = ("number", "money", "rate")


def _fact(value: Any, numeric: bool) -> Any:
    """A value as Combine compares it: an extracted field's `value`; a number as a number; text without case or
    spacing; anything else as its JSON. Text reads as a number (1,200.00 is 1200) only in a `numeric` field: digits in
    a case number or an account id are text, and their leading zeros count."""
    if isinstance(value, Mapping) and "value" in value:
        value = cast(Mapping[str, JsonValue], value)["value"]
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if numeric and text and _NUMBER.match(text) and any(ch.isdigit() for ch in text):
            return float(text.replace(",", ""))
        return _plain_text(text)
    return json.dumps(value, sort_keys=True, default=str)


def _numeric(declared: Any, values: list[Any]) -> bool:
    """A field is a number when the builder typed it number, money or rate, or, untyped, when a read value is one."""
    if declared:
        return declared in NUMERIC
    return any(isinstance(v, Mapping) and cast(Mapping[str, JsonValue], v).get("type") in NUMERIC for v in values)


def _blank(value: Any) -> bool:
    if isinstance(value, Mapping) and "value" in value:
        value = cast(Mapping[str, JsonValue], value)["value"]
    return value is None or (isinstance(value, str) and not value.strip()) or value in ([], {})


async def data_combine(call: NodeCall) -> Outcome:
    """Each field from its first-ranked source that has it, which source that was, and every field the sources give
    different values for, with each source's value. An empty value is no value, so it never disagrees."""
    sources: list[tuple[str, Mapping[str, JsonValue]]] = []
    for raw in cast(list[Mapping[str, JsonValue]], call.params.get("sources") or []):
        found = raw.get("values")
        sources.append((str(raw["name"]), cast(Mapping[str, JsonValue], found) if isinstance(found, Mapping) else {}))
    by_name = dict(sources)
    order = [name for name, _ in sources]
    listed = cast(list[Mapping[str, JsonValue]], call.params.get("fields") or [])
    ranked: dict[str, list[str]] = {}
    for f in listed:
        ranks = [str(n) for n in cast(list[Any], f.get("from") or []) if str(n) in by_name]
        if ranks:
            ranked[str(f["field"])] = ranks
    typed = {str(f["field"]): f.get("type") for f in listed}
    names = list(dict.fromkeys([*ranked, *(field for _, values in sources for field in values)]))
    values: Json = {}
    picked: dict[str, str] = {}
    conflicts: list[Json] = []
    for field in names:
        present = [
            (n, by_name[n].get(field)) for n in (ranked.get(field) or order) if not _blank(by_name[n].get(field))
        ]
        if not present:
            continue
        values[field], picked[field] = present[0][1], present[0][0]
        numeric = _numeric(typed.get(field), [v for _, v in present])
        if len({json.dumps(_fact(v, numeric), default=str) for _, v in present}) > 1:
            conflicts.append({"field": field, "values": [{"source": n, "value": v} for n, v in present]})
    out = {"values": values, "sources": picked, "conflicts": conflicts, "hasConflicts": bool(conflicts)}
    return Outcome("disagree" if conflicts and call.params.get("onDisagreement") == "port" else "out", out)


def _plain_text(value: Any) -> str:
    return "" if value is None else " ".join(str(value).split()).casefold()


def _field(row: Any, name: str) -> Any:
    here: Any = row
    for part in name.split("."):
        here = cast(Mapping[str, JsonValue], here).get(part) if isinstance(here, Mapping) else None
    return here


def _rule_holds(rule: Mapping[str, JsonValue], item: Any, candidate: Any) -> bool:
    left = _plain_text(_field(item, str(rule["left"])))
    right = _plain_text(_field(candidate, str(rule["right"])))
    if not left or not right:
        return False  # an empty value never matches: a blank address is not "in" every address
    if rule.get("op") == "overlaps":
        return min(len(left), len(right)) >= int(cast(float | str, rule.get("minLength") or 1)) and (
            left in right or right in left
        )
    return left == right


async def data_match(call: NodeCall) -> Outcome:
    raw = call.params.get("candidates")
    listed: list[Any] = cast(list[Any], raw) if isinstance(raw, list) else [raw] if isinstance(raw, Mapping) else []
    rows: list[Mapping[str, JsonValue]] = [cast(Mapping[str, JsonValue], r) for r in listed if isinstance(r, Mapping)]
    item = call.params.get("item")
    every = cast(list[Mapping[str, JsonValue]], call.params.get("all") or [])
    some = cast(list[Mapping[str, JsonValue]], call.params.get("any") or [])
    matches = [
        r
        for r in rows
        if all(_rule_holds(x, item, r) for x in every) and (not some or any(_rule_holds(x, item, r) for x in some))
    ]
    return Outcome(
        "matched" if matches else "none",
        {"match": matches[0] if matches else None, "matches": matches, "candidates": rows},
    )


def next_iteration(scope: Mapping[str, JsonValue], node_id: str) -> int:
    env = cast(Mapping[str, JsonValue], cast(Mapping[str, JsonValue], scope.get("nodes") or {}).get(node_id) or {})
    return int(cast(float | str, env.get("iteration") or 0)) + 1


def write_call(call: NodeCall, node_id: str) -> Json:
    """The call tool node `node_id` will make, as a review approves it: its operation, its input resolved against the
    run so far, and the key its first attempt sends (a write gets one attempt). The approval token a decision mints is
    bound to exactly this thread, step, operation and input."""
    target = call.definition.node(node_id) if call.definition else None
    if target is None:
        raise ValueError(f"{call.node.id} approves {node_id}, which is not a node of this workflow")
    params = cast(Json, resolve(target.parameters, call.scope))
    arguments = dict(cast(Json, params.get("input") or {}))
    if missing := sorted(k for k, v in arguments.items() if v is None):
        # Approving a call with a value read as nothing would bind the token to it; refuse instead.
        plain = (
            f"{call.node.name or call.node.id} could not open: {target.name or node_id} has no "
            f"{', '.join(missing)} to use from this run."
        )
        raise StepError(plain, f"{node_id}'s input {', '.join(missing)} is empty when {call.node.id} opens")
    step = f"{call.run_id}:{node_id}:{next_iteration(call.scope, node_id)}:1"
    return {"tool": str(params.get("operation")), "input": arguments, "step": step}


# The gateway's codes for a system that did not answer in time: no connection in time, or no answer once connected.
TIMEOUT_CODES = frozenset({"UPSTREAM_TIMEOUT", "CONNECT_TIMEOUT"})


def _error_code(output: Any) -> str | None:
    """The gateway's failure code in a tool's output (`{"error": {"code": ...}}`), or None."""
    if not isinstance(output, dict):
        return None
    error: Any = cast(Json, output).get("error")
    return str(cast(Json, error).get("code")) if isinstance(error, dict) else None


# The gateway's refusal for a call acting for a person who has not connected their own account (tools-service
# auth._not_linked); its details name the event their connecting reports, absent when nobody acts behind the call.
NOT_LINKED = "CONNECTION_NOT_LINKED"
# The gateway's refusal for a call on a team account whose sign-in ended (tools-service auth._team_account_stopped);
# its details name the event an admin's new sign-in reports.
SIGN_IN_ENDED = "AUTH_FAILED"


def connect_wait(output: Any) -> Json | None:
    """The event and key to wait on when `output` is a refusal a person answers by signing in: their own account not
    connected yet, or a team account whose sign-in ended. None otherwise, and for any refusal naming no event."""
    if _error_code(output) not in (NOT_LINKED, SIGN_IN_ENDED):
        return None
    details: Any = cast(Json, cast(Json, output)["error"]).get("details")
    if not isinstance(details, dict):
        return None
    d = cast(Json, details)
    event: Any = d.get("connectedEvent")
    if not isinstance(event, dict) or not cast(Json, event).get("key"):
        return None
    named = cast(Json, event)
    return {
        "name": str(named.get("name")),
        "key": str(named["key"]),
        "app": d.get("connection"),
        "connectionId": d.get("connectionId"),
        # The account's app, under which the person's Connect my account opens it.
        "appId": d.get("appId"),
        "teamAccount": bool(d.get("teamAccount")),
        # When the gateway refused: only a sign-in after it wakes the wait.
        "after": named.get("after"),
        # The team account itself needs signing in again, by an admin, rather than a person's own account.
        "again": d.get("account") == "team",
    }


def step_accounts(value: object) -> dict[str, str]:
    """A tool step's `accounts` setting, app id to account name, keeping only named entries."""
    if not isinstance(value, Mapping):
        return {}
    given = cast(Mapping[object, object], value)
    return {str(k): v.strip() for k, v in given.items() if isinstance(v, str) and v.strip()}


async def _approved_again(call: NodeCall, reviewer: str, held: Json, approval: Json) -> Json | None:
    """The decision that stands in for the review step's when `call` is a second try and the approval is too old to
    send on (the port's `approval_lapsed`): the step itself then waits as a review of the same call, decided by whom
    the review step (`reviewer`) lets decide. None when the approval given still stands."""
    woke = _resumed(0, call.answers.known)
    if isinstance(woke, dict) and "decision" in woke:
        _use_up(call, 0)
        return cast(Json, woke)
    lapsed = getattr(call.ports.tools, "approval_lapsed", None)
    if woke is not None or call.attempt == 1 or lapsed is None or not await lapsed(call.run_id, held, approval):
        return None
    asker = call.definition.node(reviewer) if call.definition is not None else None
    # Numbered by the try, so each new ask takes an answer of its own.
    payload = _step_review(call, call.attempt, f"Approve {held.get('tool')} again for {call.node.name or call.node.id}")
    payload |= _who_decides(cast(Json, resolve(asker.parameters, call.scope)) if asker is not None else {})
    payload |= {"draft": "The approval is too old to act on, and the change has not gone out yet.", "call": held}
    payload["review_id"] = await call.ports.reviews.open(call.run_id, call.node.id, call.iteration, payload)
    decided: Any = interrupt(payload)
    return cast(Json, decided) if isinstance(decided, dict) else {"decision": decided}


async def gateway_call(call: NodeCall) -> Outcome:
    token = call.params.get("approvalToken")
    arguments = dict(cast(Json, call.params.get("input") or {}))
    if reviewer := call.params.get("approvedBy"):
        # A reviewed write: the call the decision approved, with the token minted for it. With no approval (a
        # rejection, or no decision) it is sent without a token and the gateway refuses it.
        env = cast(
            Mapping[str, JsonValue],
            cast(Mapping[str, JsonValue], call.scope.get("nodes") or {}).get(str(reviewer)) or {},
        )
        out = cast(Mapping[str, JsonValue], env.get("out") or {})
        approved = cast(Mapping[str, JsonValue], out.get("call") or {})
        if approved.get("tool") == call.params.get("operation") and first_try(str(approved.get("step"))) == first_try(
            call.key
        ):
            arguments = dict(cast(Mapping[str, JsonValue], approved.get("input") or {}))
            # Minted here from the recorded approvals and sent at once; never written to state or the journal. Bound
            # to the key this attempt sends, so a write sent again under the next attempt's key keeps its approval.
            approval = cast(Mapping[str, JsonValue] | None, out.get("approval"))
            bound = {**approved, "step": call.key}
            if approval and (again := await _approved_again(call, str(reviewer), bound, dict(approval))) is not None:
                if again.get("decision") != "approved":
                    why = str(again.get("reason") or "The change was not approved again.")
                    return Outcome("refused", {"reason": why, "by": again.get("by")})
                approval = cast(Mapping[str, JsonValue] | None, again.get("approval"))
            token = await call.ports.tools.mint(call.run_id, bound, dict(approval)) if approval else None
        else:
            token = None

    # The step's account per app (app id to name), as the builder set it; sent only when set, so a port that predates
    # it keeps working.
    accounts = step_accounts(call.params.get("accounts"))

    async def send() -> ToolResult:
        named = STEP_ACCOUNTS.set(accounts or None)
        try:
            return await call.ports.tools.call(
                str(call.params["operation"]), arguments, call.key, call.generation, str(token) if token else None
            )
        finally:
            STEP_ACCOUNTS.reset(named)

    result = await send()
    if (wait := connect_wait(result.output)) is not None:
        # The call acts for a person who has not connected their own account of the app: the run waits,
        # with no time limit, until their connecting reports the event the gateway named, then sends the same call
        # again under its key. On the resumed pass the first send already succeeds, so this is reached again only
        # when the call is still refused after they connected, and then the step fails with the gateway's reason.
        app = str(wait.get("app") or "the app")
        call.answers.signed_in = woke = call.answers.signed_in or park_external(
            call,
            event=str(wait["name"]),
            key=str(wait["key"]),
            title=f"Sign in to {app} again to continue" if wait.get("again") else f"Sign in to {app} to continue",
            timeout_seconds=0,
            app=app,
            connectionId=wait.get("connectionId"),
            appId=wait.get("appId"),
            teamAccount=wait.get("teamAccount"),
            after=wait.get("after"),
        )
        if woke.get("teamAccount"):
            # Run as the team account (decided in Human Tasks by someone who may use it): sent acting for nobody.
            held = AS_TEAM_ACCOUNT.set(True)
            try:
                result = await send()
            finally:
                AS_TEAM_ACCOUNT.reset(held)
        else:
            result = await send()
    if result.ok:
        return Outcome("ok", result.output)
    if result.pending:
        # The gateway is still running a call under this key: not an answer, so the step's reconcile decides.
        raise WriteInDoubtError(f"{call.key} is already running at the gateway")
    if result.not_sent:
        # The gateway refused the key as abandoned: never ran under it. The step's reconcile confirms and re-sends.
        raise WriteInDoubtError(f"{call.key} was abandoned at the gateway: {result.reason}")
    if result.refused:
        return Outcome("refused", {"reason": result.reason})
    if call.params.get("onTimeout") == "port" and _error_code(result.output) in TIMEOUT_CODES:
        # The system did not answer in time: the step's own port, for a workflow that handles it apart.
        return Outcome("timeout", {"error": result.output, "reason": result.reason})
    return Outcome("error", {"error": result.output, "reason": result.reason})


def _who_decides(params: Mapping[str, JsonValue]) -> Json:
    """The limits a review step's settings (resolved) put on who may decide it, as its payload carries them."""
    out: Json = {}
    for key in ("notDecidedBy", "requestedBy"):
        if key in params:
            given = params.get(key)
            named = cast(list[Any], given) if isinstance(given, list) else [given]
            out[key] = [*sorted({str(x).strip().lower() for x in named if x})]
    if role := params.get("reviewerRole"):
        out["reviewerRole"] = str(role)
    return out


async def review_open(call: NodeCall) -> Outcome:
    options = call.type.output_ports(call.params)
    step_id = f"{call.run_id}:{call.node.id}:{call.iteration}"
    payload: Json = {
        "kind": "review",
        "node": call.node.id,
        "review_id": step_id,
        "step_id": step_id,
        "iteration": call.iteration,
        "title": call.params.get("title") or call.node.name or call.node.id,
        "draft": call.params.get("summary"),
        # The deadline's facts; the host applies the workspace's default when slaHours is unset and expires the step.
        "openedAt": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "onTimeout": call.params.get("onTimeout") or "wait",
    }
    if call.params.get("slaHours") is not None:
        payload["slaHours"] = float(cast(float | str, call.params["slaHours"]))
    if call.params.get("remindEveryHours"):
        payload["remindEveryHours"] = float(cast(float | str, call.params["remindEveryHours"]))
    payload |= _who_decides(call.params)
    editable = "editable" in call.node.parameters
    if editable:
        payload["editable"] = {"path": call.node.parameters["editable"], "value": call.params.get("editable")}
    if approves := call.params.get("approves"):
        payload["call"] = write_call(call, str(approves))
    if ref := call.params.get("taskType"):
        if not isinstance(ref, dict) or not cast(Json, ref).get("id"):
            raise ValueError(f"{call.node.id}: taskType read {ref!r}, not {{id, version}}")
        typed = cast(Json, ref)
        version = cast(int | None, typed.get("version"))
        if call.ports.task_types is not None:
            version = await call.ports.task_types.pin(str(typed["id"]), version)
        payload["taskType"] = {"id": str(typed["id"]), "version": version}
        payload["params"] = dict(cast(Json, call.params.get("params") or {}))
    if "options" in call.params:
        listed: JsonList = []
        for raw in cast(list[Any], call.params["options"]):
            o = dict(cast(Json, raw)) if isinstance(raw, dict) else {"name": str(raw)}
            declared: Json = {"name": o["name"], "label": o.get("label") or str(o["name"]).capitalize()}
            if isinstance(o.get("call"), dict) and cast(Json, o["call"]).get("node"):
                declared["call"] = write_call(call, str(cast(Json, o["call"])["node"]))
                declared["inputs"] = list(cast(list[Any], o.get("inputs") or []))
            listed.append(declared)
        payload["options"] = listed
    # Every review pauses for a person's click, the run's starter included: who may click is the decision route's
    # check (engine_reviews._check_decider), never decided here.
    payload["review_id"] = await call.ports.reviews.open(call.run_id, call.node.id, call.iteration, payload)
    decision: Any = interrupt(payload)
    chosen = dict(cast(Json, decision)) if isinstance(decision, dict) else {"decision": decision}
    port = str(chosen.get("option") or DEFAULT_OPTIONS.get(str(chosen.get("decision")), chosen.get("decision")))
    if port not in options:
        raise ValueError(f"{call.node.id} was decided {port!r}; its options are {', '.join(options)}")
    out = {
        "decision": port,
        "reason": chosen.get("reason"),
        "by": chosen.get("by"),
        # The recorded approvals this decision rests on (step, input hash, approvers); the token is minted from them
        # only at the call.
        "approval": chosen.get("approval"),
        # The write this decision approved, as the reviewer's inputs completed it; the tool node sends exactly this.
        "call": chosen.get("call") or (payload.get("call") if port == "approve" else None),
    }
    if editable:
        # engine_reviews checked a correction's shape against the value before resuming.
        out["edited"] = chosen["edited"] if "edited" in chosen else call.params.get("editable")
    if isinstance(chosen.get("inputs"), dict):
        # A typed action's own inputs, checked against the type: a Reject's assignee routes the next step.
        out["inputs"] = chosen["inputs"]
    return Outcome(port, out)


async def kernel_turn(call: NodeCall) -> Outcome:
    if call.ports.agents is None:
        raise RuntimeError("no agent port: this worker runs no agent turns (no model configured)")
    prompt = str(call.params.get("prompt") or "").strip()
    data = json.dumps(call.params.get("input") or {}, ensure_ascii=False, sort_keys=True)
    request = AgentRequest(
        agent_id=str(call.params["agent"]),
        message=f"{prompt}\n\nInput:\n{data}" if prompt else data,
        # Not the attempt: a retried turn repeats its tool keys, so the gateway answers a write once.
        turn_id=f"{call.run_id}:{call.node.id}:{call.iteration}",
        output_schema=cast(Json | None, call.params.get("outputSchema")),
        model_alias=cast(str | None, call.params.get("model")) or None,
        max_tool_calls=cast(int | None, call.params.get("maxToolCalls")),
        started_at=call.started_at,
    )
    carried: Json | None = None
    approved: list[Json] = []
    # Writes sent before a pause, as the latest decision carries them back from its review (engine_resume).
    ran: tuple[Json, ...] = ()
    # Each pause is one review, decided in order: a pass after a decision runs no turn for the pauses already decided
    # and runs the turn once more with every decision so far, so a write is approved once and sent once.
    for pause in range(MAX_STEP_REVIEWS):
        woke = _resumed(pause, call.answers.known)
        if woke is None:
            result = await call.ports.agents.turn(
                replace(request, carried_plan=carried, approved_calls=tuple(approved), ran_calls=ran)
            )
            if result.code == PLAN_REVIEW:
                woke = await _plan_review(call, result, pause)
            elif result.code == WRITE_REVIEW:
                woke = await _write_review(call, result, pause)
            else:
                return _agent_outcome(request, result)
        else:
            _use_up(call, pause)
        decided = cast(Json, woke) if isinstance(woke, dict) else {"decision": woke}
        plan = "plan" in decided
        if decided.get("decision") != "approved":
            # Rejected: the step's error port with the reviewer's reason; the agent is not asked again.
            why = str(decided.get("reason") or ("The plan was rejected." if plan else "The write was rejected."))
            code = "plan_rejected" if plan else "write_rejected"
            return Outcome("error", {"error": why, "code": code, "by": decided.get("by")})
        ran = tuple(cast(list[Json], decided.get(SENT) or [])) or ran
        if plan:
            # The same turn again with the plan kept, so the agent goes on with it instead of planning again.
            carried = cast(Json | None, decided.get("plan"))
        else:
            approved.append({"call": decided.get("call"), "approval": decided.get("approval")})
    return Outcome("error", {"error": f"The step stopped for approval {MAX_STEP_REVIEWS} times.", "code": "reviews"})


# How many reviews one agent step may stop for: the turn's tool-call cap bounds its writes, this bounds a write the
# gateway holds again after each approval.
MAX_STEP_REVIEWS = 20


def _resumed(pause: int, known: int | None = None) -> Any:
    """The decision of the step's `pause`-th review on a pass after it was decided; None when it is still to be asked.
    Read without using it up. `known` is how many decisions the pass started with (`_decided()`): the newest decision
    answers only the pause after them, and LangGraph still shows it as new once interrupt() has used it."""
    try:
        pad = get_config().get("configurable", {}).get(CONFIG_KEY_SCRATCHPAD)
    except RuntimeError:  # outside a graph run
        return None
    if pad is None:
        return None
    if pause < len(pad.resume):
        return pad.resume[pause]
    return pad.get_null_resume(False) if pause == (len(pad.resume) if known is None else known) else None


def _use_up(call: NodeCall, pause: int) -> None:
    """Moves past the step's `pause`-th pause, whose answer `_resumed` read. Once in a pass: LangGraph counts the calls
    of one pass, so a second try that moved past it again would pause on nothing."""
    if pause not in call.answers.used:
        call.answers.used.add(pause)
        interrupt(None)


def _decided() -> int:
    """How many of the step's reviews were decided before this pass."""
    try:
        pad = get_config().get("configurable", {}).get(CONFIG_KEY_SCRATCHPAD)
    except RuntimeError:
        return 0
    return len(pad.resume) if pad is not None else 0


# AgentResult.code for a turn stopped at a plan a person reviews first: the step waits in Human Tasks.
PLAN_REVIEW = "plan_review"


SENT = "ran"  # a review's payload key: the writes its agent step sent before the pause, with what each system answered


LINK = "resume"  # a parked step's payload key: the URL and token that answer it


def shown[T](payload: T) -> T:
    """A wait's payload as anything outside the run reads it (its events, its view, a decision's row): without the
    writes sent before the review, which only the step's rerun reads, from the run's own wait, and without the link,
    which the run's detail adds back for whoever may answer it."""
    if not isinstance(payload, dict):
        return payload
    return cast(T, {k: v for k, v in cast(Json, payload).items() if k not in (SENT, LINK)})


async def _plan_review(call: NodeCall, result: AgentResult, pause: int = 0) -> Any:
    """Pauses the run with the agent's plan as a review in Human Tasks, as a human step does; returns the decision.
    The payload holds the plan only (title and steps, as the kernel cleaned them): the worker hands it back with the
    decision, so the run stores no model transcript."""
    payload = _step_review(call, pause, f"Approve the plan for {call.node.name or call.node.id}")
    payload |= {"draft": plan_text(result.plan or {}), "plan": result.plan, SENT: list(result.ran)}
    payload["review_id"] = await call.ports.reviews.open(call.run_id, call.node.id, call.iteration, payload)
    return interrupt(payload)


# AgentResult.code for a turn stopped at a write a person approves first: the step waits in Human Tasks.
WRITE_REVIEW = "write_review"


async def _write_review(call: NodeCall, result: AgentResult, pause: int) -> Any:
    """Pauses the run with the write the agent's turn stopped at, as an approval step holds its call: the decision
    records the approvals of that exact input, and the turn runs again with them. The payload holds the call and the
    agent's text so far, never its messages."""
    held = dict(result.call or {})
    payload = _step_review(call, pause, f"Approve {held.get('tool')} for {call.node.name or call.node.id}")
    payload |= {"draft": result.text or "", "call": held, SENT: list(result.ran)}
    payload["review_id"] = await call.ports.reviews.open(call.run_id, call.node.id, call.iteration, payload)
    return interrupt(payload)


def _step_review(call: NodeCall, pause: int, title: str) -> Json:
    """An agent step's review: its first keeps the step's id; each later one in the same pass is its own review."""
    step_id = f"{call.run_id}:{call.node.id}:{call.iteration}"
    review = step_id if pause == 0 else f"{step_id}:{pause}"
    payload: Json = {
        "kind": "review",
        "node": call.node.id,
        "review_id": review,
        "step_id": review,
        "iteration": call.iteration,
        "title": title,
        "openedAt": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "onTimeout": "wait",
    }
    if pause:
        payload["pause"] = pause
    return payload


def plan_text(plan: Json) -> str:
    """The plan as the review shows it: its title, then one numbered line per step."""
    steps = [str(cast(Json, s).get("title") or "") for s in cast(list[Any], plan.get("steps") or [])]
    return "\n".join([str(plan.get("title") or "Plan"), *(f"{i}. {t}" for i, t in enumerate(steps, 1))])


def _agent_outcome(request: AgentRequest, result: AgentResult) -> Outcome:
    # A failure names the model that answered, as the AI steps' do (ai_steps.run); an answer stays the answer alone.
    used: Json = {"model": result.model} if result.model is not None else {}
    if result.ok and request.output_schema is not None and result.output is None:
        # The step asked for structured output and got none: its error port, whatever the port called the turn.
        why = result.text or "The agent gave no answer matching the step's output schema."
        return Outcome("error", {"error": why, "code": "no_output", **used})
    if result.ok:
        return Outcome("ok", result.output if request.output_schema is not None else {"text": result.text})
    return Outcome("error", {"error": result.error, "code": result.code, **used})


async def ai_prompt(call: NodeCall) -> Outcome:
    """Classify, Summarise, Extract from text and Draft: one model call with the step's own instructions and
    the answer schema its job builds from the settings (ai_steps.JOBS), no saved agent and no tools. An answer outside
    the schema takes the error port at once; a model that cannot be reached is raised, so the wrapper retries it."""
    if call.ports.prompts is None:
        raise RuntimeError("no prompt port: this worker runs no AI steps (no model configured)")
    types = call.ports.document_types

    async def lookup(type_id: str, version: int | None) -> list[Json]:
        assert types is not None
        return await types.fields(call.run_id, type_id, version)

    params = await ai_steps.resolve_fields(call.params, lookup if types is not None else None)
    port, out = await ai_steps.run(
        call.type.id,
        params,
        call.ports.prompts,
        turn_id=f"{call.run_id}:{call.node.id}:{call.iteration}",
        run_id=call.run_id,
    )
    return Outcome(port, out)


# How long Extract from file waits for a background read by default: 20 minutes.
EXTRACT_WAIT_SECONDS = 1200.0

# The failures of a read that the document, the request, the model's reply, the alias or the model decided, so running
# the step again fails the same way (or asks the model again, which documents-service has already done for a reply that
# ended early) and the step leaves by its error port with the code. The reply endings come from the one list
# documents-service ends a read on.
EXTRACT_STANDS_DOWN = (
    "schema_error",
    "check_rejected",
    "page_out_of_range",
    *sorted(ENDINGS),
    "alias_not_found",
    "unknown_model_alias",
    "model_not_found",
)


async def ai_extract(call: NodeCall) -> Outcome:
    """Extract from file: documents-service's extraction API reads the file and scores every
    field; the step maps its answer onto the ports. A failure documents-service may get past on a retry (the floor or
    the model out of reach) is raised, so the wrapper retries it under the same key."""
    if call.ports.documents is None:
        raise RuntimeError("no documents port: this worker cannot run Extract from file")
    pages = _pages_of(call)
    if isinstance(pages, Outcome):
        return pages
    file_id = str(call.params.get("file") or "")
    below = call.params.get("reviewBelow")
    request: Json = {
        "fields": list(cast(list[Any], call.params.get("fields") or [])),
        "many": bool(call.params.get("many")),
        # OCR where a page has no text layer, as chat and knowledge read a file, unless the step turns it off.
        "ocr": call.params.get("ocr") is not False,
        "reviewBelow": float(below) if isinstance(below, int | float) else None,
    }
    # A documentType whose id resolved to nothing (a read request that named no type) is no type at all.
    doc_type = cast(Json | None, call.params.get("documentType"))
    if doc_type is not None and not doc_type.get("id"):
        doc_type = None
    if call.params.get("detect") and not doc_type and not call.params.get("fields"):
        # documents-service classifies the file over the team's types and reads it with the kind found.
        request = {"detect": True, "ocr": request["ocr"], "reviewBelow": request["reviewBelow"]}
    elif doc_type:
        # The type's version holds the fields and `many`; the version was pinned when the workflow was saved.
        request = {
            "documentTypeId": doc_type["id"],
            "version": doc_type.get("version"),
            "ocr": request["ocr"],
            "reviewBelow": request["reviewBelow"],
        }
    # A full-text or proposed read names no fields, type or Detect: the read itself says what comes back. A read
    # that resolved to nothing (a read request that asked for none) is today's read.
    read = call.params.get("read")
    if read == "text":
        return await _full_text(call, call.ports.documents, file_id, pages)
    if read == "propose":
        request = {"read": read, "ocr": request["ocr"], "reviewBelow": request["reviewBelow"]}
        request |= {k: call.params[k] for k in ("hint", "proposePages") if call.params.get(k) not in (None, "")}
    if pages:
        # After every branch above, each of which builds its own request.
        request["pages"] = [*pages]
    for limit in ("maxPages", "maxTokens"):
        if isinstance(call.params.get(limit), int):
            request[limit] = call.params[limit]
    key = f"{call.run_id}:{call.node.id}:{call.iteration}"
    try:
        answer = await call.ports.documents.extract(call.run_id, file_id, request, key=key)
    except DocumentsRefusedError as e:
        # A request documents-service refused for good (a page the file does not have, a file that is not the team's):
        # a second try gets the same answer.
        return Outcome("error", {"error": str(e), "code": e.code})
    status = answer.get("status")
    if status in ("queued", "running"):
        # A long file is read in the background: the step parks until documents-service reports the read
        # finished. The step then runs again, and its request under the same key reads the finished extraction.
        eid = str(answer.get("id") or "")
        seconds = float(cast(float | str, call.params.get("waitSeconds") or EXTRACT_WAIT_SECONDS))
        title = call.node.name or "Extract from file"
        park_external(call, event="extraction.finished", key=eid, title=title, timeout_seconds=seconds)
        # Back here only when the time limit (or a callback) woke a read still under way.
        waited = {"waitedFor": "extraction.finished", "key": eid, "seconds": seconds, "extractionId": eid}
        if call.params.get("onTimeout") == "port":
            return Outcome("timeout", waited)
        return Outcome(
            "error", {"error": f"The read did not finish in {seconds:g} seconds", "code": "extraction_timeout"}
        )
    if status == "failed":
        error = cast(Json, answer.get("error") or {})
        # The workflow's error port handles what a retry cannot change.
        if error.get("code") in EXTRACT_STANDS_DOWN:
            return Outcome(
                "error", {"error": error.get("message"), "code": error.get("code"), "details": error.get("details")}
            )
        raise OutsideAnswerError(f"the extraction failed ({error.get('code')}): {error.get('message')}")
    # The extraction's id stays on the output: the run page links the read to it, and its model call is logged under it.
    out = {k: v for k, v in answer.items() if k not in ("id", "status", "outcome", "corrections")} | {
        "extractionId": answer.get("id")
    }
    if status == "unreadable":
        return Outcome("unreadable", out)
    if status == "done" and answer.get("outcome") == "unknown":
        # No kind of the team's fits, or the model is unsure: review, with no fields, so a person decides what the
        # file is; `classification` on the output says why.
        return Outcome("review", out)
    if status != "done" or answer.get("outcome") not in ("ok", "review"):
        # A state this step does not know is raised, never turned into a port it does not have.
        raise OutsideAnswerError(f"documents-service answered status {status!r} with outcome {answer.get('outcome')!r}")
    return Outcome(str(answer["outcome"]), out)


def _pages_of(call: NodeCall) -> list[int] | Outcome | None:
    """The page numbers a step was told to read, sorted and distinct; None when it names none. A step that names
    pages which came to nothing (a path the run does not have, an empty list) is the error Outcome: reading the whole
    file for it would give every document of a packet the whole packet."""
    if "pages" not in call.params and "pages" not in call.node.parameters:
        return None
    raw = call.params.get("pages")
    name = call.node.name or "Extract from file"
    if raw in (None, []):
        return Outcome("error", {"error": f"{name} was told to read pages, but none came through.", "code": "no_pages"})
    if not isinstance(raw, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in raw):
        return Outcome("error", {"error": f"{name} reads pages by number, from 1.", "code": "invalid_pages"})
    return sorted(set(cast(list[int], raw)))


def woken_with() -> Any:
    """What woke a parked step, on the pass that runs it again; None on a pass that never parked. The value interrupt()
    will return, read without using it up, so a step can choose what to ask before it reaches its park again."""
    return _resumed(0)


async def _full_text(call: NodeCall, documents: DocumentsPort, file_id: str, only: list[int] | None = None) -> Outcome:
    """Full text: the file's one shared reading (every caller of the same file and OCR choice gets it, and no model is
    asked), trimmed as documents-service trims a read (ops_contracts.readings.within), each page with its text and
    tables. A reading still under way parks the step on reading.finished; the pass after its end reads it as it is.
    `only` keeps just those page numbers, before the page and size limits count."""
    ocr = "off" if call.params.get("ocr") is False else "auto"
    reading = await documents.reading(call.run_id, file_id, ocr=ocr, ask=False)
    status = reading.get("status")
    if status == "none" or (status == "failed" and woken_with() is None):
        # Never asked, or a reading that failed before this step: asking reads the file (again). A step woken by the
        # reading failing reads it as it is, since asking again would read it once more.
        reading = await documents.reading(call.run_id, file_id, ocr=ocr, ask=True)
        status = reading.get("status")
    if status in ("queued", "reading"):
        settings = cast(Json, reading.get("settings") or {})
        key = readings_contract.event_key(
            readings_contract.FINISHED,
            digest=str(reading.get("digest")),
            reader_version=str(reading.get("readerVersion")),
            settings_key=f"{settings.get('ocr')}:{settings.get('language')}",
            file_id=str(reading.get("fileId") or file_id),
        )
        seconds = float(cast(float | str, call.params.get("waitSeconds") or EXTRACT_WAIT_SECONDS))
        title = call.node.name or "Extract from file"
        # The worker reads the reading once more after the wait is written (`reading` on the wait), so one that ended
        # between the ask and the park wakes the step at once.
        recheck = {"reading": {"fileId": file_id, "ocr": ocr}}
        park_external(call, event=readings_contract.FINISHED, key=key, title=title, timeout_seconds=seconds, **recheck)
        # Back here only when the time limit (or a callback) woke a reading still under way.
        waited = {"waitedFor": readings_contract.FINISHED, "key": key, "seconds": seconds, "fileId": file_id}
        if call.params.get("onTimeout") == "port":
            return Outcome("timeout", waited)
        return Outcome(
            "error", {"error": f"The read did not finish in {seconds:g} seconds", "code": "extraction_timeout"}
        )
    if status == "failed":
        error = cast(Json, reading.get("error") or {})
        return Outcome(
            "error", {"error": error.get("message") or "The file could not be read", "code": error.get("code")}
        )
    if status != "done":
        raise OutsideAnswerError(f"documents-service answered a reading with status {status!r}")
    pages = {
        int(cast(int, p.get("number") or 0)): p
        for p in cast(list[Json], reading.get("pages") or [])
        if only is None or p.get("number") in only
    }
    max_pages, max_tokens = call.params.get("maxPages"), call.params.get("maxTokens")
    numbers, said = readings_contract.within(
        [(n, str(p.get("text") or "")) for n, p in pages.items()],
        max_pages if isinstance(max_pages, int) else None,
        max_tokens if isinstance(max_tokens, int) else None,
    )
    keep = [pages[n] for n in numbers]
    # Only what a later step reads: a page's words and boxes stay in documents-service, out of the run's state.
    out_pages: list[JsonValue] = [
        {
            "number": p.get("number"),
            "text": str(p.get("text") or ""),
            "tables": [
                {
                    "cells": [
                        {k: c.get(k) for k in ("row", "col", "text")} for c in cast(list[Json], b.get("cells") or [])
                    ]
                }
                for b in cast(list[Json], p.get("blocks") or [])
                if b.get("kind") == "table"
            ],
        }
        for p in keep
    ]
    text = "\n\n".join(str(p.get("text")) for p in keep if p.get("text"))
    return Outcome("ok", cast(Json, {"fileId": file_id, "text": text, "pages": out_pages, **said}))


def _split_id_of(woken: Any) -> str | None:
    """The split a service event woke the step for, from split.finished's payload; None for any other wake."""
    event = cast(Json, woken).get("event") if isinstance(woken, dict) else None
    found = cast(Json, event).get("splitId") if isinstance(event, dict) else None
    return found if isinstance(found, str) and found else None


async def ai_split(call: NodeCall) -> Outcome:
    """Split a file: documents-service cuts the file into the documents it holds, each with one of the team's types
    (or none), its page numbers and a confidence, and the step lists them for a loop to start one child per document.
    A split under way parks the step on split.finished, keyed by the split's id, and holds no worker.

    A pass that no event woke asks (the same file is the same split, a failed one is queued again, so a re-run or a new
    run is how a failed split is tried again). A pass the split's own event woke reads the split by id and never asks:
    asking a failed split requeues it, and the step would wait for the split it had just seen end."""
    documents = call.ports.documents
    if documents is None:
        raise RuntimeError("no documents port: this worker cannot run Split a file")
    file_id = str(call.params.get("file") or "")
    seconds = float(cast(float | str, call.params.get("waitSeconds") or EXTRACT_WAIT_SECONDS))
    woken = woken_with()
    if isinstance(woken, dict) and cast(Json, woken).get("timeout"):
        return _split_timed_out(seconds)
    try:
        if ended := _split_id_of(woken):
            split = await documents.split_state(call.run_id, ended)
        else:
            # One line per ask: two asks under one run id are a pass that ran again, two under different run ids are a
            # worker that took another run's row.
            log.info("split_asked", run=call.run_id, node=call.node.id, iteration=call.iteration)
            split = await documents.split(call.run_id, file_id, key=f"{call.run_id}:{call.node.id}:{call.iteration}")
    except DocumentsRefusedError as e:
        # The team has no document types, or the file is not the team's: a second try gets the same answer.
        return Outcome("error", {"error": str(e), "code": e.code})
    status = split.get("status")
    if status in ("queued", "running"):
        if woken is not None:
            # Woken, yet the split is under way again: another run asked it again after it failed. This step's wait is
            # over, and parking a second time on one wake would leave the pass with two values to tell apart.
            return Outcome(
                "error",
                {"error": "The split was reported finished, but it is under way again.", "code": "split_unfinished"},
            )
        split_id = str(split.get("id") or "")
        # The worker reads the split once more after the wait is written (`split` on the wait), so one that ended
        # between the ask and the park wakes the step at once.
        park_external(
            call,
            event=SPLIT_FINISHED,
            key=split_id,
            title=call.node.name or "Split a file",
            timeout_seconds=seconds,
            split={"splitId": split_id},
        )
        # Back here only when a wake that is neither the time limit nor the split's event reached the park.
        return _split_timed_out(seconds)
    if status == "failed":
        error = cast(Json, split.get("error") or {})
        return Outcome(
            "error",
            {
                "error": error.get("message") or "The file could not be split",
                "code": error.get("code") or "split_failed",
            },
        )
    if status != "done":
        raise OutsideAnswerError(f"documents-service answered a split with status {status!r}")
    found = [cast(Json, s) for s in cast(list[Any], split.get("segments") or [])]
    listed: list[JsonValue] = [
        {
            "id": s.get("id"),
            "typeId": s.get("typeId"),
            "pages": list(cast(list[int], s.get("pages") or [])),
            "confidence": s.get("confidence"),
        }
        for s in found
    ]
    out: Json = {
        "splitId": split.get("id"),
        "fileId": split.get("fileId") or file_id,
        "count": len(listed),
        "documents": listed,
    }
    # Every document is listed either way, so the loop starts a child for each; a person looks at the ones the split is
    # unsure of (low confidence) or could not name a type for, such as a cover sheet, and at a file with none found.
    unsure = not found or any(s.get("typeId") is None or s.get("confidence") == "low" for s in found)
    return Outcome("review" if unsure else "ok", out)


# The service event that ends a split, keyed by the split's id.
SPLIT_FINISHED = "split.finished"


def _split_timed_out(seconds: float) -> Outcome:
    return Outcome("error", {"error": f"The split did not finish in {seconds:g} seconds", "code": "split_timeout"})


def read_on_file(read: Json, *, checked: bool, type_name: Any) -> Json | None:
    """What a file records of a read: its type and version, template or model, the fields waiting for a person
    and the extraction; None for a read naming no document type or extraction, never data made up for the file. A
    Detect read that found none of the team's types is recorded with no type, as not recognised."""
    doc_type = cast(Json, read.get("documentType") or {})
    classification = cast(Json, read.get("classification") or {})
    unrecognised = not doc_type.get("id") and bool(classification)
    if (not doc_type.get("id") and not unrecognised) or not read.get("extractionId"):
        return None
    data: Json = {
        "typeId": None if unrecognised else str(doc_type["id"]),
        "version": None if unrecognised else int(cast(float | str, doc_type.get("version") or 1)),
        "path": str(read.get("path") or "model"),
        # After a person checked the fields none wait; otherwise those under the threshold (records, for several).
        "fieldsToCheck": 0 if checked else len(cast(list[Any], read.get("needsReview") or [])),
        "extractionId": str(read["extractionId"]),
        "readAt": datetime.now(UTC).isoformat(),
    }
    # The type a person chose names itself; otherwise the read's type, or the kind a Detect read found.
    if not unrecognised and (name := type_name or doc_type.get("name") or classification.get("name")):
        data["typeName"] = str(name)
    if template := read.get("templateId"):
        # A read from a layout template names it, so the files list can say which form a file was read as.
        data["templateId"] = str(template)
    return data


async def files_set_data(call: NodeCall) -> Outcome:
    """Save data on file: what an Extract from file step read, recorded on the file through files-service as the
    run's team, so the files list shows and filters it. A Detect read that found none of the team's types is saved with
    no type, as not recognised; any other read naming no document type or extraction is an error, never data
    made up for the file."""
    if call.ports.file_data is None:
        raise RuntimeError("no file data port: this worker cannot run Save data on file")
    read = cast(Json, call.params.get("read") or {})
    data = read_on_file(read, checked=bool(call.params.get("checked")), type_name=call.params.get("typeName"))
    if data is None:
        return Outcome("error", {"error": "The read names no document type or extraction.", "code": "no_read"})
    saved = await call.ports.file_data.set_data(call.run_id, str(call.params.get("file") or ""), data)
    return Outcome("ok", {"data": saved.get("data", data)})


def typed_values(read: Json, edited: Any) -> list[Json]:
    """What a person typed over a read, as documents-service takes it: [{field, record?, value}] for each value that
    differs from what was read. `edited` is a Human Task's correction: the records list, or the fields of a one-record
    read; anything else (nobody typed) is nothing typed."""
    many = "records" in read
    if many:
        was: list[Json] = [cast(Json, cast(Json, r).get("values") or {}) for r in cast(list[Any], read["records"])]
    else:
        fields = cast(Json, read.get("fields") or {})
        was = [{k: cast(Json, f).get("value") if isinstance(f, dict) else f for k, f in fields.items()}]
    if isinstance(edited, dict) and not many:
        typed_fields = cast(Json, edited)
        rows: list[Json] = [
            {k: cast(Json, f).get("value") if isinstance(f, dict) else f for k, f in typed_fields.items()}
        ]
    elif isinstance(edited, list):
        rows = [
            cast(Json, cast(Json, r).get("values") or {}) if isinstance(r, dict) else {}
            for r in cast(list[Any], edited)
        ]
    else:
        return []
    typed: list[Json] = []
    for i, values in enumerate(rows):
        before = was[i] if i < len(was) else {}
        for key, value in values.items():
            if key in before and value != before[key]:
                typed.append({"field": key, "value": value, **({"record": i} if many else {})})
    return typed


async def documents_correct(call: NodeCall) -> Outcome:
    """Save typed values: what a person typed in a Human Task over an Extract from file read, saved on its extraction
    through documents-service as the run's team and shown there as corrections by the person who decided the task, with
    the read checked. Nothing typed saves nothing; a refusal a retry cannot change takes the error port."""
    if call.ports.documents is None:
        raise RuntimeError("no documents port: this worker cannot run Save typed values")
    read = cast(Json, call.params.get("read") or {})
    typed = typed_values(read, call.params.get("edited"))
    if not typed:
        return Outcome("ok", {"saved": 0})
    extraction = str(read.get("extractionId") or "")
    by = str(call.params.get("by") or "")
    if not extraction or not by:
        return Outcome("error", {"error": "The read names no extraction or nobody typed it.", "code": "no_read"})
    try:
        await call.ports.documents.correct(call.run_id, extraction, typed, entered_by=by)
    except DocumentsRefusedError as e:
        return Outcome("error", {"error": str(e), "code": e.code})
    return Outcome("ok", {"saved": len(typed), "extractionId": extraction})


async def documents_purge(call: NodeCall) -> Outcome:
    """Purge what was read from a file: the extractions and samples documents-service holds for a deleted file,
    as the run's team. Repeating it removes nothing more."""
    if call.ports.documents is None:
        raise RuntimeError("no documents port: this worker cannot purge what was read from a file")
    return Outcome("ok", await call.ports.documents.purge(call.run_id, str(call.params.get("file") or "")))


# An id as a value (`fil_0f3a9c21`, `wfrun_edc46ea9518e`): never a child's label.
_ID_VALUE = re.compile(r"^[a-z]+_[A-Za-z0-9]{8,}$")


def _first_text(value: Any) -> str | None:
    """The first text in a value that is not an id, depth first in its own order."""
    if isinstance(value, str):
        return value.strip() or None if not _ID_VALUE.match(value) else None
    if isinstance(value, Mapping):
        for v in cast(Mapping[str, JsonValue], value).values():
            if (found := _first_text(v)) is not None:
                return found
    if isinstance(value, list):
        for v in cast(list[Any], value):
            if (found := _first_text(v)) is not None:
                return found
    return None


def child_label(template: Any, scope: Mapping[str, JsonValue], item: Any, looping: bool) -> str | None:
    """What a started child is about, for the run page: the step's `label` read for this item, else the item's
    first text that is not an id; None for a step that starts one child with no label."""
    if isinstance(template, str) and template.strip():
        text = str(resolve(template, scope)).strip()
        if text:
            return text
    return _first_text(item) if looping else None


async def workflow_start(call: NodeCall) -> Outcome:
    """Start workflow: one child, or one per item of `forEach`, each keyed by this run, step, iteration and item so a
    retried or re-run step finds its children instead of starting more. A refusal stops at the item it refused, with
    the children already started listed, and they stay started. The key names no attempt, so a Redrive of the parent
    finds the same failed child and reads its failure again: a failed child is redriven on its own run."""
    if call.ports.runs is None:
        raise RuntimeError("no run port: this worker cannot start workflows")
    workflow = str(call.params["workflow"])
    raw_input = cast(Json, call.node.parameters.get("input") or {})
    looping = call.node.parameters.get("forEach") not in (None, "")
    items: list[Any] = [None]
    if looping:
        listed = call.params.get("forEach")
        if not isinstance(listed, list):
            what = type(listed).__name__ if listed is not None else "nothing"
            return Outcome("error", {"error": f"For each read {what}, not a list.", "code": "not_a_list"})
        limit = int(cast(float | str, call.params.get("maxItems") or DEFAULT_MAX_ITEMS))
        if len(cast(list[Any], listed)) > limit:
            message = f"For each read {len(cast(list[Any], listed))} items; this step starts at most {limit}."
            return Outcome("error", {"error": message, "code": "too_many_items"})
        items = cast(list[Any], listed)
    prefix = f"{call.run_id}:{call.node.id}:{call.iteration}:"
    labels = [
        child_label(call.node.parameters.get("label"), {**call.scope, "item": item, "index": i}, item, looping)
        for i, item in enumerate(items)
    ]

    async def start(index: int, item: Any) -> StartedRun:
        scope = {**call.scope, "item": item, "index": index} if looping else call.scope
        child_input = cast(Json, resolve(raw_input, scope))
        return await cast(RunPort, call.ports.runs).start(call.run_id, workflow, child_input, f"{prefix}{index}")

    if not call.params.get("wait"):
        started: JsonList = []
        for index, item in enumerate(items):
            try:
                child = await start(index, item)
            except RunRefusedError as e:
                return Outcome("error", {"error": str(e), "code": e.code, "runs": started})
            entry: Json = {"index": index, "runId": child.run_id, "created": child.created}
            started.append(entry | ({"label": labels[index]} if labels[index] else {}))
        return Outcome("started", {"workflowId": workflow, "count": len(started), "runs": started})
    return await _wait_for_children(call, workflow, items, start, prefix, labels=labels)


ENDED = ("succeeded", "failed", "cancelled")
# A child's output kept in the parent's step output; a larger one is named by its run id instead.
CHILD_OUTPUT_MAX_BYTES = 64 * 1024


def _collected(workflow: str, children: list[Json], total: int, labels: list[str | None] | None = None) -> Json:
    """The children that ended, in item order, with a count by outcome; an output over the size cap is left out."""
    rows: JsonList = []
    counts: dict[str, int] = {}
    for c in children:
        if c["status"] not in ENDED:
            continue
        output = c.get("output")
        big = len(json.dumps(output, default=str)) > CHILD_OUTPUT_MAX_BYTES
        outcome = str(c.get("outcome") or c["status"])
        row = {"index": c["index"], "runId": c["runId"], "outcome": outcome, "output": None if big else output}
        index: Any = c["index"]
        label = labels[int(index)] if labels and 0 <= int(index) < len(labels) else None
        rows.append(row | ({"label": label} if label else {}))
        counts[outcome] = counts.get(outcome, 0) + 1
    return {"workflowId": workflow, "count": total, "children": rows, "counts": {**counts}}


def park_external(call: NodeCall, *, event: str, key: str, title: str, timeout_seconds: float, **shown: Any) -> Json:
    """Parks the step on work another service finishes: the pass ends and no worker is held. The run is woken
    by whichever comes first: the service event `event` carrying correlation key `key`, a signed callback to the
    step's resume URL, or the time limit (none when 0). Returns how it was woken: `{"event": payload}`,
    `{"callback": body}` or `{"timeout": True}`; the step runs again in the same attempt and reads it. `shown`: what
    the run page says about the wait, beside its title."""
    resumed = interrupt(
        {
            **shown,
            "kind": "external",
            "node": call.node.id,
            "iteration": call.iteration,
            "event": event,
            "key": key,
            "title": title,
            "timeoutSeconds": timeout_seconds,
            "wakeAfterSeconds": timeout_seconds,
        }
    )
    return cast(Json, resumed) if isinstance(resumed, dict) else {}


async def _wait_for_children(
    call: NodeCall,
    workflow: str,
    items: list[Any],
    start: Callable[[int, Any], Awaitable[StartedRun]],
    prefix: str,
    *,
    labels: list[str | None],
) -> Outcome:
    """Run workflow with Wait for them: start up to `batchSize` children, pause, and on each resume (a child
    ended, or the step's timeout fell due) read them all in one call, start more, and go on by `done` once every child
    has ended, or by `timeout` with the rest named. A refused start still takes the error port."""
    runs = cast(RunPort, call.ports.runs)
    batch = int(cast(float | str, call.params.get("batchSize") or len(items) or 1))
    hours = call.params.get("timeoutHours")
    resumed: Any = None

    async def with_outputs() -> list[Json]:
        # States are read on every wake, outputs once, when the step goes on.
        return await runs.children(call.run_id, prefix, outputs=True)

    while True:
        children = await runs.children(call.run_id, prefix)
        begun = {int(cast("str | int | float", c["index"])) for c in children}
        unfinished = sum(1 for c in children if c["status"] not in ENDED)
        for index, item in enumerate(items):
            if unfinished >= batch:
                break
            if index in begun:
                continue
            try:
                await start(index, item)
            except RunRefusedError as e:
                so_far = _collected(workflow, await with_outputs(), len(items), labels)["children"]
                return Outcome("error", {"error": str(e), "code": e.code, "runs": so_far})
            begun.add(index)
            unfinished += 1
        if len(begun) == len(items) and unfinished == 0:
            return Outcome("done", _collected(workflow, await with_outputs(), len(items), labels))
        if isinstance(resumed, dict) and cast(Json, resumed).get("timeout"):
            out = _collected(workflow, await with_outputs(), len(items), labels)
            ended = {cast(int, c["index"]) for c in cast(list[Json], out["children"])}
            waiting = [c["runId"] for c in children if c["index"] not in ended]
            return Outcome("timeout", out | {"waiting": waiting, "notStarted": len(items) - len(begun)})
        resumed = interrupt(
            {
                "kind": "children",
                "node": call.node.id,
                "iteration": call.iteration,
                "workflowId": workflow,
                "total": len(items),
                "timeoutHours": hours,
                "wakeAfterSeconds": float(cast(float | str, hours)) * 3600 if hours else None,
            }
        )


CASE_FIELDS = ("subject", "priority", "customerId", "customerName", "assignee", "caseType", "fields")


async def case_open(call: NodeCall) -> Outcome:
    """Open case: keyed by this run, step and iteration, so a retried or re-run step finds its case."""
    if call.ports.cases is None:
        raise RuntimeError("no case port: this worker cannot open cases")
    fields = {k: call.params[k] for k in CASE_FIELDS if call.params.get(k) not in (None, "")}
    if not str(fields.get("subject") or "").strip():
        return Outcome("error", {"error": "Open case needs a subject.", "code": "subject_required"})
    if fields.get("priority", "normal") not in CASE_PRIORITIES:
        why = f"Open case read priority {fields.get('priority')!r}; it must be one of {', '.join(CASE_PRIORITIES)}."
        return Outcome("error", {"error": why, "code": "priority_invalid"})
    try:
        opened = await call.ports.cases.open(call.run_id, fields, f"{call.run_id}:{call.node.id}:{call.iteration}")
    except CaseTypeNotFoundError:
        why = f"Open case names case type {fields.get('caseType')!r}, which has no published version."
        return Outcome("error", {"error": why, "code": "case_type_unknown"})
    return Outcome("opened", {"caseId": opened.case_id, "created": opened.created})


async def case_add(call: NodeCall) -> Outcome:
    """Add to case: the run joins a case of its own team; any other case is the error port."""
    if call.ports.cases is None:
        raise RuntimeError("no case port: this worker cannot add to cases")
    case_id = str(call.params.get("caseId") or "")
    if not case_id:
        return Outcome("error", {"error": "Add to case read no case id.", "code": "case_required"})
    note = call.params.get("note")
    fields = call.params.get("fields")
    status = call.params.get("status")
    try:
        await call.ports.cases.add(
            call.run_id,
            case_id,
            str(note) if note else None,
            cast(Json, fields) if fields else None,
            status=str(status) if status else None,
            key=f"{call.run_id}:{call.node.id}:{call.iteration}",
        )
    except CaseNotFoundError:
        return Outcome("error", {"error": f"No case {case_id} in this run's team.", "code": "case_not_found"})
    return Outcome("added", {"caseId": case_id})


async def flow_end(call: NodeCall) -> Outcome:
    out = {"outcome": str(call.params.get("outcome") or "done"), "output": call.params.get("output")}
    if call.params.get("result") == "failed":
        out |= {"result": "failed", "name": call.node.name or call.node.id}
    return Outcome("", out)


async def flow_join(call: NodeCall) -> Outcome:
    """Join: each step connected to it, by id, with its output when it left by the connected port, or None
    when it took another port or never ran. The compiler adds a Join deferred, so this runs once, after every branch
    that can still arrive."""
    nodes = cast(Json, call.scope.get("nodes") or {})
    branches: Json = {}
    for c in call.definition.connections if call.definition else []:
        if c.target.node != call.node.id:
            continue
        env = cast(Json | None, nodes.get(c.source.node))
        took = env is not None and env.get("port") == c.source.port
        if took or c.source.node not in branches:
            branches[c.source.node] = cast(Json, env).get("out") if took else None
    return Outcome("out", branches)


def _instant(value: Any) -> datetime | None:
    """An ISO date or date and time as an aware datetime: a date alone is midnight, no offset is UTC. None when the
    value is not one."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        at = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


async def flow_wait(call: NodeCall) -> Outcome:
    """Wait: pauses until its time has passed, then goes on by `out`. The pause is an interrupt the worker
    wakes with delayed work keyed by step and iteration, so no worker is held and a restart loses nothing. On resume the
    step runs again: a date now past goes on without pausing, a duration takes the resume its first pause asked for."""
    if call.params.get("mode") == "until":
        raw = call.params.get("until")
        due = _instant(raw)
        if due is None:
            return Outcome("error", {"error": f"{raw!r} is not a date", "code": "not_a_date", "value": raw})
        out: Json = {"until": due.isoformat().replace("+00:00", "Z")}
        seconds = (due - datetime.now(UTC)).total_seconds()
    else:
        seconds = float(cast(float | str, call.params.get("seconds") or 0))
        out = {"seconds": seconds}
    if seconds > 0:
        interrupt(
            {"kind": "wait", "node": call.node.id, "iteration": call.iteration, "wakeAfterSeconds": seconds} | out
        )
    return Outcome("out", out)


async def flow_wait_for(call: NodeCall) -> Outcome:
    """Wait for: parks until a callback, the event with its key, or the time limit; goes on by `ok` with the
    callback's body or the event's payload, or by `timeout` with what it waited for."""
    event = str(call.params.get("event") or "")
    key = str(call.params.get("key") or "") if event else ""
    seconds = float(cast(float | str, call.params.get("timeoutSeconds") or 86400))
    woke = park_external(call, event=event, key=key, title=call.node.name or call.node.id, timeout_seconds=seconds)
    if woke.get("timeout"):
        return Outcome("timeout", {"waitedFor": event or "a callback", "key": key, "seconds": seconds})
    answer = woke.get("callback") if "callback" in woke else woke.get("event")
    return Outcome("ok", cast(Json, answer) if isinstance(answer, dict) else {"value": answer})


async def ai_knowledge(call: NodeCall) -> Outcome:
    """Retrieve from the same knowledge port the cite-handbook agent uses."""
    if call.ports.knowledge is None:
        return Outcome("notFound", {"passages": [], "error": "no knowledge port", "code": "unavailable"})
    query = str(call.params.get("query") or "")
    kb_ids = [str(x) for x in cast(list[Any], call.params.get("kbIds") or [])]
    try:
        # The bases' own retrieval settings decide how many passages return; a step's `limit` only caps them.
        found = await call.ports.knowledge.search(query, kb_ids)
    except Exception as e:  # the port names why it cannot answer; the step leaves by notFound
        return Outcome("notFound", {"passages": [], "error": str(e), "code": "unavailable"})
    if call.params.get("limit"):
        found = found[: int(cast(float | str, call.params["limit"]))]
    passages = [
        {
            "documentId": p.document_id,
            "title": p.title,
            "section": p.section,
            "text": p.text,
            "kbId": p.kb_id,
        }
        for p in found
    ]
    if not passages:
        return Outcome("notFound", {"passages": [], "error": "no passage", "code": "not_found"})
    return Outcome("found", {"passages": passages})


async def action_send(call: NodeCall) -> Outcome:
    """Reply on the channel that started the run, through send_reply."""
    payload: Mapping[str, JsonValue] = {}
    raw_input: object = call.run_input
    if isinstance(raw_input, Mapping):
        payload = cast(Mapping[str, JsonValue], raw_input)
    to = str(call.params.get("to") or payload.get("from") or payload.get("sender") or "")
    subject = str(call.params.get("subject") or f"Re: {payload.get('subject') or ''}")
    body = str(call.params.get("body") or "")
    if not to:
        return Outcome("error", {"error": "Send read no recipient.", "code": "no_recipient"})
    arguments: Json = {"to": to, "subject": subject, "body": body}
    # Sent without an approval, whoever started the run: the gateway applies the team's approval rules (send_reply's
    # declared wait holds while the workspace keeps makers' asks on) and its send check. A reply they hold is refused,
    # so the step leaves by its error way out; a reply that needs a person's yes is a send_reply tool step after a
    # review step.
    result = await call.ports.tools.call("send_reply", arguments, call.key, call.generation, None)
    if result.ok:
        out: Json = {}
        raw_output: object = result.output
        if isinstance(raw_output, dict):
            out = dict(cast(Json, raw_output))
        out.setdefault("status", "sent")
        return Outcome("sent", out)
    return Outcome("error", {"error": str(result.reason or result.output), "code": "send_failed"})


async def flow_repeat(call: NodeCall) -> Outcome:
    """Bounded until: leave by done when the predicate holds, exhausted at the cap, else again."""
    cap = int(cast(float | str, call.params.get("max") or 8))
    conditions = cast(list[Mapping[str, JsonValue]], call.params.get("conditions") or [])
    results = [_holds(c) for c in conditions]
    done = any(results) if call.params.get("combine") == "any" else bool(results) and all(results)
    count = call.iteration
    if done:
        return Outcome("done", {"count": count})
    if count >= cap:
        return Outcome("exhausted", {"count": count})
    return Outcome("again", {"count": count})


async def flow_ask(call: NodeCall) -> Outcome:
    """Interrupt for a reply on a conversation key; a zero deadline times out without pausing."""
    raw = call.params.get("timeoutSeconds")
    seconds = float(cast(float | str, raw)) if raw is not None else 86400.0
    key = str(call.params.get("key") or call.run_id)
    prompt = str(call.params.get("prompt") or call.node.name or call.node.id)
    if seconds <= 0:
        return Outcome("timedOut", {"reason": "deadline", "key": key})
    woke = park_external(call, event="ask.replied", key=key, title=prompt, timeout_seconds=seconds)
    if woke.get("timeout"):
        return Outcome("timedOut", {"reason": "deadline", "key": key})
    answer = woke.get("event") if "event" in woke else woke.get("callback", woke)
    return Outcome("replied", cast(Json, answer) if isinstance(answer, dict) else {"value": answer})


EXECUTORS: dict[str, Executor] = {
    "flow.wait_for": flow_wait_for,
    "trigger.payload": trigger_payload,
    "data.set": data_set,
    "data.transform": data_transform,
    "data.filter": data_filter,
    "data.compute": data_compute,
    "flow.if": flow_if,
    "flow.switch": flow_switch,
    "flow.join": flow_join,
    "flow.wait": flow_wait,
    "flow.repeat": flow_repeat,
    "flow.ask": flow_ask,
    "data.combine": data_combine,
    "data.match": data_match,
    "ai.knowledge": ai_knowledge,
    "action.send": action_send,
    "gateway.call": gateway_call,
    "review.open": review_open,
    "kernel.turn": kernel_turn,
    "ai.extract": ai_extract,
    "ai.split": ai_split,
    "ai.prompt": ai_prompt,
    "files.setData": files_set_data,
    "documents.purge": documents_purge,
    "documents.correct": documents_correct,
    "workflow.start": workflow_start,
    "case.open": case_open,
    "case.add": case_add,
    "flow.end": flow_end,
}


# ── the wrapper ──


def _envelope(row: StepRow) -> Json:
    return {
        "port": row.port or "",
        "stepId": f"{row.run_id}:{row.node_id}:{row.iteration}",
        "iteration": row.iteration,
        "out": row.output,
    }


@dataclass
class Wrapper:
    node: NodeInstance
    type: NodeType
    ports: EnginePorts
    journal: Journal
    definition: WorkflowDefinition | None = None

    async def deadline(self, params: Mapping[str, JsonValue]) -> float:
        """The attempt's limit: the step's own `timeoutSeconds`, else the type's default, raised to how long the
        gateway may take over the operation when that is longer (a code operation's run limit)."""
        own = self.node.parameters.get("timeoutSeconds")
        if own:
            return float(own)
        limit = float(self.type.timeout_seconds)
        ask = getattr(self.ports.tools, "deadline", None)
        if self.type.executor == "gateway.call" and ask is not None:
            longest = await ask(str(params.get("operation")))
            if longest:
                limit = max(limit, float(longest))
        return limit

    async def effects(self, params: Mapping[str, JsonValue]) -> str:
        if self.type.executor == "gateway.call":
            access = await self.ports.tools.access(str(params.get("operation")))
            return "read" if access == "read" else "write"  # unknown counts as a write: one attempt, reconciled
        return self.type.effects

    async def __call__(self, state: Json, config: RunnableConfig) -> Json:
        cfg: Json = dict(config.get("configurable") or {})
        run_id = str(cfg["run_id"])
        generation = cast(int | None, cfg.get("lease_generation"))
        test_mode = cfg.get("engine_mode") == "test"
        nid = self.node.id
        prev = cast(Json | None, state.get(channel(nid)))
        iteration = int(cast(float | str, prev["iteration"])) + 1 if prev else 1
        # Rows read back are written by this worker from here on, under its own generation.
        rows = [replace(r, generation=generation) for r in await self.journal.steps(run_id, nid, iteration)]
        if not self.ports.faults.ignore_recorded:
            done = next((r for r in rows if recorded(r) or (r.status == "pinned" and test_mode)), None)
            if done is not None:
                return {channel(nid): _envelope(done)}
        params = cast(Json, resolve(self.node.parameters, scope_of(state)))
        last = rows[-1] if rows else None
        # Every attempt is given the first one's start: a retried agent step must build the same prompt, so the
        # write it repeats under the same key carries the same input and the gateway answers it once.
        step_began = rows[0].started_at if rows else None

        def row(attempt: int, effects: str, status: Any = "running") -> StepRow:
            key = f"{run_id}:{nid}:{iteration}:{attempt}"
            return StepRow(
                run_id,
                nid,
                iteration,
                attempt,
                status,
                effects,
                key,
                input=redacted(params),
                generation=generation,
                node_type=self.type.id,
            )

        answers = Answers(_decided())

        def call(r: StepRow) -> NodeCall:
            return NodeCall(
                run_id,
                self.node,
                self.type,
                iteration,
                r.attempt,
                r.key,
                params,
                generation,
                self.ports,
                state.get(INPUT),
                scope_of(state),
                self.definition,
                step_began,
                answers,
            )

        executor = EXECUTORS[self.type.executor]
        if self.type.effects == "human":
            # A review raises an interrupt and is re-run on resume: its waiting row is the same attempt.
            r = (
                last
                if last is not None and last.status == "waiting"
                else row((last.attempt if last else 0) + 1, "human")
            )
            if r is not last:
                await self.journal.begin(replace(r, status="waiting"))
            try:
                outcome = await executor(call(r))
            except GraphInterrupt:
                raise
            except Exception as e:
                # A review that cannot open (its approved write reads nothing) is a failed step, kept on its row.
                detail = technical(e)
                await self.journal.finish(r, status="error", port=None, output=None, error=detail)
                await self.ports.hooks.after_step(run_id, nid, "error")
                raise NodeFailedError(
                    plain_failure(self.node.name or nid, e, 1),
                    detail,
                    code=failure_code(e),
                    step=nid,
                    step_name=self.node.name,
                    attempt=r.attempt,
                    of=1,
                ) from e
            return await self.record(r, outcome)

        # A step woken from its pause goes on in the attempt that paused.
        woken = last if last is not None and last.status == "waiting" else None
        effects = woken.effects if woken is not None else await self.effects(params)
        # The dangling attempt's own effects decide, not the operation's class now: a write reclassified as a read
        # after a crash is still a write that may have happened.
        # An idempotent write is keyed by its step, so it is retried like a read instead.
        reconciled = effects == "write" and not self.type.idempotent
        policy = self.type.retry_policy() if effects == self.type.effects else RETRY_BY_EFFECTS[cast(Any, effects)]
        # A write's attempts count against its budget by number; the attempts a Redrive set aside are history, so the
        # count starts after the last of them.
        set_aside = max((r.attempt for r in rows if r.status == "redriven"), default=0)
        if (
            last is not None
            and last.status in ("running", "error")
            and last.effects == "write"
            and not self.type.idempotent
        ):
            # A write that may have reached the gateway (its process died mid-call, or the call raised) is never sent
            # again: its own key decides what happened.
            settled = await self.reconcile(
                last,
                deadline_s=await self.deadline(params),
                may_resend=last.attempt - set_aside < policy.attempts,
                params=params,
            )
            if settled is not None:
                return settled
            # The gateway never ran it under that key and has blocked the key: the loop sends it as the next attempt.
        if last is not None and last.status == "running":
            await self.journal.finish(last, status="abandoned", port=None, output=None, error="its process died")
        attempt = woken.attempt if woken is not None else (last.attempt if last else 0) + 1
        first = attempt
        # The step's total duration counts from its earliest attempt this run knows of, a previous pass's included (a
        # process that died mid-attempt). An attempt a Redrive set aside, or a failed one the previous pass ended on
        # (a write a Redrive left dangling, a step that failed with no port), closed that pass, so this one starts the
        # duration over.
        counted = last is not None and last.status not in ("redriven", "error", "waiting")
        began = monotonic() - _since(last.started_at if counted and last is not None else None)

        def next_wait(n: int, retry_after: float | None = None) -> float | None:
            """The wait before attempt `n` of this pass, or None when it would end past the step's total duration."""
            wait = policy.wait(n, retry_after)
            return None if monotonic() - began + wait >= policy.total_seconds else wait

        if woken is not None:
            # A step that paused (Run workflow waiting for its children) resumes in the same attempt: its
            # writes are keyed by step and item, so running it again starts nothing twice.
            try:
                outcome = await executor(call(woken))
            except GraphInterrupt:
                raise
            except Exception as e:
                # A failure raised here ends the step on its row, as a review that cannot open does, so the run shows
                # which step failed and why; one that can pass is tried again by the next pass.
                detail = technical(e)
                await self.journal.finish(woken, status="error", port=None, output=None, error=detail)
                await self.ports.hooks.after_step(run_id, nid, "error")
                raise NodeFailedError(
                    plain_failure(self.node.name or nid, e, 1),
                    detail,
                    code=failure_code(e),
                    step=nid,
                    step_name=self.node.name,
                    attempt=woken.attempt,
                    of=1,
                ) from e
            tried = woken.attempt - set_aside if reconciled else 1
            settled = await self.settled(
                woken, outcome, reconciled=reconciled, tried=tried, policy=policy, wait=next_wait
            )
            if settled is not None:
                return settled
            attempt += 1
        timeout = await self.deadline(params)
        while True:
            r = row(attempt, effects)
            # `r` keeps no start: `reconcile` reads one as a write left by an earlier pass, past its deadline.
            begun = await self.journal.begin(r)
            step_began = step_began or begun.started_at
            left = max(1.0, policy.total_seconds - (monotonic() - began))
            try:
                outcome = await asyncio.wait_for(executor(call(r)), min(timeout, left))
            except GraphInterrupt:
                # Paused, not dead: the attempt is marked waiting so a resume continues it.
                await self.journal.finish(r, status="waiting", port=None, output=None, error=None)
                raise
            except LeaseSupersededError:
                # A newer owner has the run: this pass stops here, and the owner reconciles the row.
                raise
            except Exception as e:
                message = technical(e)
                if reconciled:
                    # A timeout or a 5xx says nothing about whether the write happened; the gateway's record does.
                    settled = await self.reconcile(
                        r,
                        cause=message,
                        deadline_s=timeout,
                        may_resend=attempt - set_aside < policy.attempts,
                        params=params,
                    )
                    if settled is not None:
                        return settled
                    # Never received, its key now blocked: sent again under the next attempt's key.
                    attempt += 1
                    await sleep(policy.wait(attempt))
                    continue
                # Only a kind a second try can pass is tried again (CODES); bad input or a refusal fails at once.
                wait = (
                    next_wait(attempt - first + 2, retry_after_of(e))
                    if code_of(failure_code(e)).retryable and attempt - first + 1 < policy.attempts
                    else None
                )
                if wait is not None:
                    await self.journal.finish(r, status="error", port=None, output=None, error=message)
                    await self.ports.hooks.after_step(run_id, nid, "error")
                    attempt += 1
                    await sleep(wait)
                    continue
                # An outage is no answer: the run tries the step again in a later pass while it has one, and only then
                # goes down the step's error path.
                waits_out = failure_code(e) in OUTAGES and bool(cfg.get(PASSES_LEFT))
                if not waits_out and "error" in self.type.output_ports(self.node.parameters):
                    return await self.record(r, Outcome("error", {"error": message}), error=message)
                await self.journal.finish(r, status="error", port=None, output=None, error=message)
                await self.ports.hooks.after_step(run_id, nid, "error")
                tried = attempt - first + 1
                detail = f"{nid} failed after {tried} attempts: {message}"
                raise NodeFailedError(
                    plain_failure(self.node.name or nid, e, tried),
                    detail,
                    code=failure_code(e),
                    step=nid,
                    step_name=self.node.name,
                    attempt=tried,
                    of=policy.attempts,
                    retry_after=retry_after_of(e),
                ) from e
            tried = attempt - set_aside if reconciled else attempt - first + 1
            settled = await self.settled(r, outcome, reconciled=reconciled, tried=tried, policy=policy, wait=next_wait)
            if settled is not None:
                return settled
            attempt += 1

    async def settled(
        self,
        r: StepRow,
        outcome: Outcome,
        *,
        reconciled: bool,
        tried: int,
        policy: Retry,
        wait: Callable[[int], float | None],
    ) -> Json | None:
        """The step's end by what one attempt came back with, whether it was a fresh try or one woken from a pause: a
        write the system may have acted on raises WriteUncertainError. None when the attempt is closed and its wait is
        over, so the next one is sent."""
        error = _error_of(outcome.out) if outcome.port == "error" else None
        outage = never_sent(error) or (not reconciled and sent_and_unanswered(error))
        uncertain = reconciled and sent_and_unanswered(error)
        pause = wait(tried + 1) if outage and tried < policy.attempts else None
        if not uncertain and pause is None:
            return await self.record(r, outcome)
        message = technical_error(outcome.out)
        await self.journal.finish(r, status="error", port=None, output=outcome.out, error=message)
        await self.ports.hooks.after_step(r.run_id, r.node_id, "error")
        if uncertain:
            # The system may have acted: the run stops here with the reason, and nothing sends it again.
            raise WriteUncertainError(
                uncertain_failure(self.node.name or r.node_id),
                message,
                step=r.node_id,
                step_name=self.node.name,
                attempt=r.attempt,
            )
        # An outage, not an answer: a read is tried again; a write the system never got is sent again under the next
        # attempt's key, its first key recorded as failed at the gateway.
        await sleep(cast(float, pause))
        return None

    async def record(self, r: StepRow, outcome: Outcome, *, error: str | None = None) -> Json:
        """Finishes the attempt with the port it leaves by. The error port is recorded as an error, and like any
        recorded port it is returned on a re-run instead of running the node again."""
        status: StepStatus = "error" if outcome.port == "error" else "ok"
        await self.journal.finish(r, status=status, port=outcome.port, output=outcome.out, error=error)
        await self.ports.hooks.after_step(r.run_id, r.node_id, status)
        return {channel(r.node_id): _envelope(replace(r, port=outcome.port, output=outcome.out))}

    async def dead_gateway(
        self,
        dangling: StepRow,
        message: str,
        recorded: Any,
        params: Mapping[str, JsonValue] | None,
        *,
        may_resend: bool,
    ) -> Json | None:
        """A write whose gateway claimed it and then died (lost, or still claimed past the step's deadline), by the
        class its operation declares: an `idempotent` one returns None, so the caller sends it again; a `checkable` one
        is settled by a read of the system, and sent again when the read says it never ran; an `unsafe` one, or one
        whose read cannot tell, pauses the run for a person (WriteNeedsPersonError). Never a key held forever."""
        operation = str(cast(Json, dangling.input or {}).get("operation") or "")
        classify = getattr(self.ports.tools, "write_class", None)
        kind = await classify(operation) if classify is not None else "unsafe"
        await self.journal.finish(dangling, status="error", port=None, output=recorded, error=message)
        read_back = getattr(self.ports.tools, "read_back", None)
        if kind == "checkable" and read_back is not None and params is not None:
            seen = cast(ToolResult | None, await read_back(operation, cast(Json, params.get("input") or {})))
            if seen is not None and seen.ok:
                return await self.record(dangling, Outcome("ok", seen.output))
            if seen is None and may_resend:
                return None
        elif kind == "idempotent" and may_resend:
            return None
        raise WriteNeedsPersonError(uncertain_failure(self.node.name or self.node.id), f"{message} ({kind} write)")

    async def reconcile(
        self,
        dangling: StepRow,
        *,
        cause: str | None = None,
        deadline_s: float | None = None,
        may_resend: bool = False,
        params: Mapping[str, JsonValue] | None = None,
    ) -> Json | None:
        """A write whose outcome is unknown: the gateway's record under the attempt's own key decides. Found done
        means the write happened; refused or failed by its input is that port; absent means it never arrived, and the
        run takes the error port rather than risk a second send. Lost, failed after reaching the system, or still
        running past the step's deadline (from the attempt's start) is uncertain: the run fails with the reason. Still
        running inside the deadline is not yet known: the pass stops with WriteInDoubtError and the
        worker tries the run again later, the row left as it is. With `may_resend`, a write the gateway never ran under
        the key (no record, which also blocks the key, or a record that it never reached the system) returns None:
        the caller sends it again under the next attempt's key."""
        operation = str(cast(Json, dangling.input or {}).get("operation") or "")
        found = await self.ports.tools.find(dangling.key, operation)
        name = self.node.name or self.node.id
        if found is not None and found.pending:
            if _past(dangling.started_at, deadline_s if deadline_s is not None else self.type.timeout_seconds):
                message = f"{dangling.key} was still running at the gateway at the step's deadline"
                return await self.dead_gateway(dangling, message, None, params, may_resend=may_resend)
            raise WriteInDoubtError(f"{dangling.key} is still running at the gateway")
        if found is not None and not found.ok and not found.refused:
            recorded: Any = found.output
            if found.lost:
                message = found.reason or technical_error(recorded)
                return await self.dead_gateway(dangling, message, recorded, params, may_resend=may_resend)
            if sent_and_unanswered(_error_of(recorded)):
                message = found.reason or technical_error(recorded)
                await self.journal.finish(dangling, status="error", port=None, output=recorded, error=message)
                raise WriteUncertainError(uncertain_failure(name), message)
        if may_resend and (
            found is None or (not found.ok and not found.refused and never_sent(_error_of(found.output)))
        ):
            await self.journal.finish(dangling, status="error", port=None, output=None, error=cause or "never received")
            return None
        if found is not None and found.ok:
            outcome = Outcome("ok", found.output)
        elif found is not None and found.refused:
            outcome = Outcome("refused", {"reason": found.reason})
        else:
            reason = found.reason if found is not None else "the gateway has no record of the write"
            outcome = Outcome("error", {"error": found.output if found else None, "reason": reason, "cause": cause})
        return await self.record(dangling, outcome, error=cause if outcome.port == "error" else None)


def _since(started_at: str | None) -> float:
    """Seconds since an attempt began; 0 for one with no start time."""
    if not started_at:
        return 0.0
    began = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    if began.tzinfo is None:
        began = began.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - began).total_seconds())


def _past(started_at: str | None, seconds: float) -> bool:
    """Whether `seconds` have passed since an attempt began; an attempt with no start time has not."""
    if not started_at:
        return False
    began = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    if began.tzinfo is None:
        began = began.replace(tzinfo=UTC)
    return (datetime.now(UTC) - began).total_seconds() >= seconds


def technical_error(out: Any) -> str:
    error = _error_of(out)
    if isinstance(error, dict):
        e = cast(Json, error)
        return f"{e.get('code') or 'error'}: {e.get('message') or ''}".strip()
    return json.dumps(out)[:300]


def uncertain_failure(step: str) -> str:
    return f"{step}: {UNCERTAIN}."


SECRET_KEYS = frozenset({"approvalToken", "approval_token"})


def redacted(value: Any) -> Any:
    """`value` with every approval token replaced: what the journal and a run's detail may hold."""
    if isinstance(value, dict):
        items = cast(Json, value).items()
        return {k: ("[redacted]" if k in SECRET_KEYS and v else redacted(v)) for k, v in items}
    if isinstance(value, list):
        return [redacted(v) for v in cast(list[Any], value)]
    return value


def recorded(r: StepRow) -> bool:
    """A finished attempt that left by a port: its output is the step's, on every re-run."""
    return r.port is not None and r.status in ("ok", "error")


# ── the graph ──


def compile_definition(
    d: WorkflowDefinition,
    registry: TypeRegistry,
    *,
    ports: EnginePorts,
    journal: Journal,
    checkpointer: Any,
) -> Any:
    """The definition as a compiled LangGraph graph on `checkpointer`. The definition must have passed `validate`."""
    fields = {INPUT: Any, **{channel(n.id): Json | None for n in d.nodes}}
    state = TypedDict("WorkflowState", fields, total=False)  # type: ignore[misc]  # names are runtime data
    g: Any = StateGraph(cast(Any, state))
    trigger = ""
    for n in d.nodes:
        t = registry.get(n.type, n.type_version)
        if t.group == "trigger":
            trigger = n.id
        g.add_node(n.id, Wrapper(n, t, ports, journal, d), defer=t.deferred)
    g.add_edge(START, trigger)
    for n in d.nodes:
        t = registry.get(n.type, n.type_version)
        out_ports = t.output_ports(n.parameters)
        if not out_ports:
            g.add_edge(n.id, END)
            continue
        routes = {p: d.targets(n.id, p) for p in out_ports}

        def route(s: Json, nid: str = n.id, routes: dict[str, list[str]] = routes) -> list[str] | str:
            env = cast(Json, s.get(channel(nid)) or {})
            return routes.get(str(env.get("port")), []) or END

        g.add_conditional_edges(n.id, route, sorted({*[x for v in routes.values() for x in v], END}))
    return g.compile(checkpointer=checkpointer)


class CompiledCache:
    """Compiled graphs by digest: a digest names one definition forever, so nothing invalidates."""

    def __init__(self, registry: TypeRegistry, ports: EnginePorts, journal: Journal, checkpointer: Any) -> None:
        self.registry, self.ports, self.journal, self.checkpointer = registry, ports, journal, checkpointer
        self._graphs: Json = {}

    def get(self, d: WorkflowDefinition) -> Any:
        digest = d.digest()
        if digest not in self._graphs:
            self._graphs[digest] = compile_definition(
                d,
                self.registry,
                ports=self.ports,
                journal=self.journal,
                checkpointer=self.checkpointer,
            )
        return self._graphs[digest]
