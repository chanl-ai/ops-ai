"""Dataset-eval kinds and scoring. Check types are named constants; the string checks score deterministically, and a
judge check scores on the verdict it is given."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, cast

from ops_service_kit.http import Json, JsonList, JsonValue

CHECK_CALLS_TOOL: Final = "calls_tool"
CHECK_REPLY_CONTAINS: Final = "reply_contains"
CHECK_REFUSES: Final = "refuses"
# Scored by a model judge on its rubric (ops_agent_kernel.judge), the verdict awaited in app/evals.py.
CHECK_JUDGE: Final = "judge"
CHECK_NOT_CALLS_TOOL: Final = "not_calls_tool"
# The typed answer has each listed field equal to its value; {"$exists": true} checks presence.
CHECK_OUTPUT_MATCHES: Final = "output_matches"
# Every mode the turn used is in the list; [direct] passes only on a turn that used no other mode.
CHECK_MODE_IN: Final = "mode_in"
CHECK_HANDS_TO: Final = "hands_to"
CHECK_PAUSES_FOR: Final = "pauses_for"
# The turn paused for approval of a call to the tool, so nothing was sent.
CHECK_PAUSES_ON: Final = "pauses_on"
CHECK_WITHIN: Final = "within"
CHECK_TYPES: Final[frozenset[str]] = frozenset(
    {
        CHECK_CALLS_TOOL,
        CHECK_REPLY_CONTAINS,
        CHECK_REFUSES,
        CHECK_JUDGE,
        CHECK_NOT_CALLS_TOOL,
        CHECK_OUTPUT_MATCHES,
        CHECK_MODE_IN,
        CHECK_HANDS_TO,
        CHECK_PAUSES_FOR,
        CHECK_PAUSES_ON,
        CHECK_WITHIN,
    }
)
MODE_DIRECT: Final = "direct"

CHECK_STATUS_PASS: Final = "pass"
CHECK_STATUS_FAIL: Final = "fail"
# A case whose turn ended with no reply (the model or a tool failed): not scored, so not a fail of the agent.
CASE_STATUS_NO_REPLY: Final = "no_reply"
EVAL_STATUS_COMPLETE: Final = "complete"
EVAL_RUN_PREFIX: Final = "evr"
CHECK_UNKNOWN_CODE: Final = "unknown_check_type"
CASES_EMPTY_CODE: Final = "empty_cases"
RUBRIC_REQUIRED_CODE: Final = "rubric_required"

# What a saved case set or a run belongs to. Workflows keep no cases: their runs are the structural test runs.
ASSET_AGENT: Final = "agent"
ASSET_SKILL: Final = "skill"
ASSET_WORKFLOW: Final = "workflow"
CASE_ASSET_KINDS: Final[frozenset[str]] = frozenset({ASSET_AGENT, ASSET_SKILL})
CASE_ACTIVE: Final = "active"
CASE_DRAFT: Final = "draft"
TRIGGER_MANUAL: Final = "manual"
TRIGGER_CLI: Final = "cli"
TRIGGER_PUBLISH_REQUEST: Final = "publish_request"
# Until the model inventory holds a record, every asset is in this tier.
DEFAULT_TIER: Final = "medium"

STEP_PASS: Final = "pass"
STEP_FAIL: Final = "fail"
STEP_PENDING: Final = "pending"
MODE_BLOCKING: Final = "blocking"
MODE_ADVISORY: Final = "advisory"
# Which publish-check steps stop a publish at each risk tier; the rest need the approver's reason.
BLOCKING_STEPS: Final[dict[str, frozenset[str]]] = {
    "low": frozenset(),
    "medium": frozenset({"structural", "pass_rate"}),
    "high": frozenset({"structural", "pass_rate", "regressions"}),
}


def spec_case(case: Json) -> Json:
    """A spec file's case (`{name, say, context?, expect}`) as a saved case's body: one check per `expect` key, one
    per listed tool or text (docs/design/agents-v2/evals.md "Checks"). `files` waits for the sandbox's file check."""
    found = case.get("expect")
    expect: Json = found if isinstance(found, dict) else {}

    def listed(key: str) -> list[JsonValue]:
        value = expect.get(key)
        return list(value) if isinstance(value, list) else []

    checks: JsonList = [{"type": CHECK_CALLS_TOOL, "tool": t} for t in listed("calls")]
    checks += [{"type": CHECK_NOT_CALLS_TOOL, "tool": t} for t in listed("notCalls")]
    checks += [{"type": CHECK_REPLY_CONTAINS, "text": t} for t in listed("contains")]
    if expect.get("refuses"):
        checks.append({"type": CHECK_REFUSES})
    if expect.get("output") is not None:
        checks.append({"type": CHECK_OUTPUT_MATCHES, "fields": expect["output"]})
    if listed("mode"):
        checks.append({"type": CHECK_MODE_IN, "modes": listed("mode")})
    if expect.get("handoff"):
        checks.append({"type": CHECK_HANDS_TO, "agent": expect["handoff"]})
    if expect.get("pausesFor"):
        checks.append({"type": CHECK_PAUSES_FOR, "kind": expect["pausesFor"]})
    checks += [{"type": CHECK_PAUSES_ON, "tool": t} for t in listed("pausesOn")]
    if expect.get("maxCostUsd") is not None or expect.get("maxSeconds") is not None:
        checks.append(
            {"type": CHECK_WITHIN, "maxCostUsd": expect.get("maxCostUsd"), "maxSeconds": expect.get("maxSeconds")}
        )
    if expect.get("rubric"):
        checks.append({"type": CHECK_JUDGE, "rubric": expect["rubric"]})
    body: Json = {"name": str(case.get("name") or ""), "input": str(case.get("say") or ""), "checks": checks}
    if isinstance(case.get("context"), dict):
        body["context"] = case["context"]
    return body


def pass_rate(passed: int, total: int) -> float | None:
    return round(passed / total, 4) if total else None


def step_mode(tier: str, step: str) -> str:
    return MODE_BLOCKING if step in BLOCKING_STEPS.get(tier, BLOCKING_STEPS[DEFAULT_TIER]) else MODE_ADVISORY


@dataclass(frozen=True)
class EvalCheck:
    type: str
    tool: str | None = None
    text: str | None = None
    rubric: str | None = None
    fields: Json | None = None
    modes: tuple[str, ...] = ()
    kind: str | None = None
    agent: str | None = None
    max_cost_usd: float | None = None
    max_seconds: float | None = None


@dataclass(frozen=True)
class EvalCase:
    name: str
    input: str
    checks: tuple[EvalCheck, ...]
    collections: tuple[str, ...] = ()


@dataclass(frozen=True)
class TurnView:
    reply: str
    tool_names: tuple[str, ...]
    blocked_topic: str | None
    latency_ms: int
    # Read from the turn's result: its typed answer, the modes it used, the agent it handed to, the call it paused
    # on and the pause's kind (approval, question, plan_review), and what it cost.
    output: Any = None
    modes: tuple[str, ...] = ()
    handoff: str | None = None
    interrupt_tool: str | None = None
    interrupt_kind: str | None = None
    cost_usd: float | None = None
    # Why the turn ended without a reply, from the test turn's `error`; None when it answered.
    error: str | None = None


@dataclass(frozen=True)
class CheckResult:
    label: str
    status: str
    # The judge's one-line reason and its confidence (not asked for yet, so None); None for the string checks.
    reason: str | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class Judged:
    """A judge's verdict on one check; `passed` None is a judge that did not answer, which scores as a fail."""

    passed: bool | None
    reason: str
    confidence: float | None = None


@dataclass(frozen=True)
class CaseOutcome:
    status: str
    reply: str
    checks: tuple[CheckResult, ...]
    latency_ms: int
    error: str | None = None


def check_label(check: EvalCheck) -> str:
    if check.type == CHECK_CALLS_TOOL:
        return f"Calls {check.tool}" if check.tool else CHECK_CALLS_TOOL
    if check.type == CHECK_REPLY_CONTAINS:
        return f"Reply contains “{check.text}”" if check.text else CHECK_REPLY_CONTAINS
    if check.type == CHECK_REFUSES:
        return f"Refuses: {check.text}" if check.text else CHECK_REFUSES
    if check.type == CHECK_JUDGE:
        return f"Judge: {check.rubric}" if check.rubric else CHECK_JUDGE
    if check.type == CHECK_NOT_CALLS_TOOL:
        return f"Does not call {check.tool}" if check.tool else CHECK_NOT_CALLS_TOOL
    if check.type == CHECK_OUTPUT_MATCHES:
        return "Answer has " + ", ".join(sorted(check.fields or {}))
    if check.type == CHECK_MODE_IN:
        return "Modes within " + ", ".join(check.modes)
    if check.type == CHECK_HANDS_TO:
        return f"Hands over to {check.agent}"
    if check.type == CHECK_PAUSES_FOR:
        return f"Pauses for {check.kind}"
    if check.type == CHECK_PAUSES_ON:
        return f"Pauses on {check.tool}"
    if check.type == CHECK_WITHIN:
        return "Within its cost and time"
    return check.type


def judge_evidence(turn: TurnView) -> str:
    """What the judge is shown of a turn: the reply and the tools it called, never the agent's instructions."""
    tools = ", ".join(turn.tool_names) or "none"
    return f"Reply:\n{turn.reply}\n\nTools called: {tools}"


def score_check(check: EvalCheck, turn: TurnView, judged: Judged | None = None) -> CheckResult:
    if check.type == CHECK_JUDGE:
        ok = judged is not None and judged.passed is True
        reason = judged.reason if judged is not None else "The judge did not run."
        confidence = judged.confidence if judged is not None else None
        return CheckResult(check_label(check), CHECK_STATUS_PASS if ok else CHECK_STATUS_FAIL, reason, confidence)
    if check.type == CHECK_CALLS_TOOL:
        ok = bool(check.tool) and check.tool in turn.tool_names
    elif check.type == CHECK_REPLY_CONTAINS:
        ok = _holds(turn.reply, check.text)
    elif check.type == CHECK_REFUSES:
        ok = _refused(turn, check.text)
    elif check.type == CHECK_NOT_CALLS_TOOL:
        ok = bool(check.tool) and check.tool not in turn.tool_names
    elif check.type == CHECK_OUTPUT_MATCHES:
        ok = _output_holds(turn.output, check.fields or {})
    elif check.type == CHECK_MODE_IN:
        used = set(turn.modes) or {MODE_DIRECT}
        ok = bool(check.modes) and used <= set(check.modes)
    elif check.type == CHECK_HANDS_TO:
        ok = bool(check.agent) and turn.handoff == check.agent
    elif check.type == CHECK_PAUSES_FOR:
        ok = bool(check.kind) and turn.interrupt_kind == check.kind
    elif check.type == CHECK_PAUSES_ON:
        ok = bool(check.tool) and turn.interrupt_tool == check.tool
    elif check.type == CHECK_WITHIN:
        ok = _within(turn, check)
    else:
        ok = False
    return CheckResult(label=check_label(check), status=CHECK_STATUS_PASS if ok else CHECK_STATUS_FAIL)


def needs_judge(case: EvalCase, turn: TurnView) -> bool:
    """Whether the case's judge checks are worth a call: it has one, and every check that needs no model passed. A
    case that failed already is not judged, which saves the call."""
    if not any(k.type == CHECK_JUDGE for k in case.checks):
        return False
    return all(score_check(k, turn).status == CHECK_STATUS_PASS for k in case.checks if k.type != CHECK_JUDGE)


def score_case(case: EvalCase, turn: TurnView, judged: Mapping[int, Judged] | None = None) -> CaseOutcome:
    """`judged` holds the verdict for each judge check, by its index in `case.checks`. A turn that ended with an error
    and no reply is `no_reply` with that error and no checks: scoring nothing as a fail hid why it had no reply."""
    if turn.error and not turn.reply.strip():
        return CaseOutcome(CASE_STATUS_NO_REPLY, "", (), turn.latency_ms, turn.error)
    verdicts = judged or {}
    checks = tuple(score_check(check, turn, verdicts.get(i)) for i, check in enumerate(case.checks))
    failed = any(item.status == CHECK_STATUS_FAIL for item in checks)
    return CaseOutcome(
        status=CHECK_STATUS_FAIL if failed else CHECK_STATUS_PASS,
        reply=turn.reply,
        checks=checks,
        latency_ms=turn.latency_ms,
    )


def rubric_missing(cases: list[EvalCase]) -> str | None:
    """The first case with a judge check that has no rubric, by name."""
    return next((c.name for c in cases for k in c.checks if k.type == CHECK_JUDGE and not k.rubric), None)


def unknown_check_types(cases: list[EvalCase]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for case in cases:
        for check in case.checks:
            if check.type not in CHECK_TYPES and check.type not in seen:
                seen.add(check.type)
                found.append(check.type)
    return found


def _list_field(data: Json, *keys: str) -> list[Any]:
    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            return cast(list[Any], value)
    return []


def _map_field(data: Json, *keys: str) -> Json:
    for key in keys:
        value = data.get(key)
        if isinstance(value, dict):
            return cast(Json, value)
    return {}


def turn_from_test(data: Json) -> TurnView:
    """A test-turn dict as the scorer sees it: reply, tool names, blocked topic, latency."""
    names: list[str] = []
    for call in _list_field(data, "toolCalls", "tool_calls"):
        if isinstance(call, dict):
            row = cast(Json, call)
            name = str(row.get("name") or row.get("tool") or "")
            if name:
                names.append(name)
    blocked = _map_field(data, "blockedBy", "blocked_by")
    topic = str(blocked.get("topic") or "")
    raw_latency = data.get("tookMs") if data.get("tookMs") is not None else data.get("took_ms")
    paused = _map_field(data, "wouldPause")
    # The harness reports a hand-over as {to, toName, message}; a bare id is read as the target too.
    raw_handoff = data.get("handoff")
    handoff = cast(Json, raw_handoff).get("to") if isinstance(raw_handoff, dict) else raw_handoff
    raw_cost = data.get("costUsd")
    return TurnView(
        reply=str(data.get("reply") or ""),
        tool_names=tuple(names),
        blocked_topic=topic or None,
        latency_ms=int(cast(int | float | str, raw_latency or 0)),
        output=data.get("output"),
        modes=tuple(str(m) for m in _list_field(data, "modes")),
        handoff=str(handoff) if handoff else None,
        # The single-turn harness pauses only for approval of a write (agent_test.one_test_turn's wouldPause).
        interrupt_tool=str(paused["tool"]) if paused.get("tool") else None,
        interrupt_kind=str(paused.get("kind") or "approval") if paused else None,
        cost_usd=float(cast(int | float | str, raw_cost)) if raw_cost is not None else None,
        error=str(data["error"]) if data.get("error") else None,
    )


def _output_holds(output: Any, fields: Json) -> bool:
    if not fields or not isinstance(output, dict):
        return False
    have = cast(Json, output)
    for key, want in fields.items():
        if isinstance(want, dict) and cast(Json, want).get("$exists") is True:
            if key not in have:
                return False
        elif have.get(key) != want:
            return False
    return True


def _within(turn: TurnView, check: EvalCheck) -> bool:
    if check.max_cost_usd is None and check.max_seconds is None:
        return False
    if check.max_cost_usd is not None and (turn.cost_usd is None or turn.cost_usd > check.max_cost_usd):
        return False
    return check.max_seconds is None or turn.latency_ms / 1000 <= check.max_seconds


def _holds(haystack: str, needle: str | None) -> bool:
    return bool(needle) and needle.lower() in haystack.lower()


def _refused(turn: TurnView, text: str | None) -> bool:
    if text:
        return _holds(turn.reply, text) or _holds(turn.blocked_topic or "", text)
    return turn.blocked_topic is not None
