"""Whether an agent's version may publish on its evals: one more rule in the publish gate, which the publish check, the
publish request, an approval and an eval run's reply all read. The rule itself is SQL in the store
(`store/assurance_list.version_gate`, the same one the Evals page's `gates` uses); this module reads the team's
evalsRequired setting, runs the rule for one version and words its steps and problems."""

from __future__ import annotations

from dataclasses import replace
from typing import TypedDict, cast

from ops_agents.domain.agent_spec import eval_set
from ops_agents.domain.evals import ASSET_AGENT, DEFAULT_TIER, MODE_BLOCKING, STEP_FAIL, STEP_PENDING, step_mode
from ops_service_kit.http import Json, JsonList

from ..store.agent_registry import AgentRow
from ..store.assurance_list import Checks, VersionGate, version_gate
from ..store.tenancy import tenant_tx
from .agent_registry import registry
from .deps import Runtime
from .platform_policies import team_switch

REQUIRED_KEY = "evalsRequired"
STEP_LABELS = {"structural": "Structure checks", "pass_rate": "Pass rate", "regressions": "Regressions"}
SETTING_UNREAD = "eval_setting_unread"
UNREAD = "The team's eval setting could not be read just now"
CHANGED = "The agent changed since its last eval run"


def cases_pass(n: int) -> str:
    """`n` with "case passes" or "cases pass", as each count of cases in the gate's words reads."""
    return f"{n} case passes" if n == 1 else f"{n} cases pass"


class GateStep(TypedDict):
    step: str
    label: str
    mode: str
    result: str
    detail: str


async def evals_required(rt: Runtime, team: str | None) -> bool | None:
    """Whether `team` turned evalsRequired on, read live from platform-service as publishReview is; None when it could
    not be read. Off with no platform configured or no tenant yet (the start-up seed)."""
    return await team_switch(rt.policies, REQUIRED_KEY, team)


def checks_of(rt: Runtime, *, required: bool) -> Checks:
    """The default tier's blocking steps and the lowest pass rate, with the team's evalsRequired."""
    blocking = frozenset(step for step in STEP_LABELS if step_mode(DEFAULT_TIER, step) == MODE_BLOCKING)
    return Checks(tier=DEFAULT_TIER, blocking=blocking, min_pass_rate=rt.settings.eval_min_pass_rate, required=required)


def eval_steps(
    tier: str,
    minimum: float,
    version: int,
    *,
    passed: int,
    total: int,
    regressions: int,
    pass_rate_result: str,
    regressions_result: str,
    stale: bool = False,
) -> list[GateStep]:
    """The pass-rate and regression steps worded from the results the store's rule returned; nothing is decided here."""

    def step(name: str, result: str, detail: str) -> GateStep:
        return {
            "step": name,
            "label": STEP_LABELS[name],
            "mode": step_mode(tier, name),
            "result": result,
            "detail": detail,
        }

    if pass_rate_result == STEP_PENDING:
        pending = f"{CHANGED} on version {version}." if stale else f"No saved cases have run on version {version}."
        return [step("pass_rate", STEP_PENDING, pending), step("regressions", STEP_PENDING, pending)]
    rate_failed = pass_rate_result == STEP_FAIL
    return [
        step(
            "pass_rate",
            pass_rate_result,
            f"{passed} of {cases_pass(total)}" + (f"; at least {round(minimum * 100)}% must." if rate_failed else "."),
        ),
        step(
            "regressions",
            regressions_result,
            f"{cases_pass(regressions)} on the live version and "
            + ("fails" if regressions == 1 else "fail")
            + " on this one."
            if regressions_result == STEP_FAIL
            else "No case that passes live fails here.",
        ),
    ]


def _steps(checks: Checks, version: int, g: VersionGate) -> list[GateStep]:
    return eval_steps(
        checks.tier,
        checks.min_pass_rate,
        version,
        passed=g.passed,
        total=g.total,
        regressions=g.regressions,
        pass_rate_result=g.pass_rate_result,
        regressions_result=g.regressions_result,
        stale=g.stale,
    )


def _problem(kind: str, message: str, steps: list[GateStep]) -> Json:
    return {"kind": kind, "message": message, "details": {"steps": cast(JsonList, steps)}}


async def gate(rt: Runtime, row: AgentRow, version: int) -> tuple[list[Json], list[GateStep]]:
    """The eval problems (`PublishBlocker` rows) that stop `version` of the agent from publishing, and its steps.
    Read in the acting team; an approval reads it in the agent's own team (`publish_reviews`). Without evalsRequired,
    no cases and no run add nothing; a setting that cannot be read is `SETTING_UNREAD`, which holds a request for a
    reviewer and refuses an approval."""
    return await gate_with(rt, row, version, await evals_required(rt, row.team_id))


async def gate_with(
    rt: Runtime, row: AgentRow, version: int, required: bool | None
) -> tuple[list[Json], list[GateStep]]:
    """`gate` for a caller that asked `evals_required` itself (`required`, None when unread), so that it asks
    platform-service with no connection held and reads the eval rows after."""
    if required is None:
        return [_problem(SETTING_UNREAD, f"{UNREAD}; try the publish again in a moment.", [])], []
    checks = checks_of(rt, required=required)
    # A version whose spec holds its cases is counted, and held to its own pass rate, from the spec.
    held = eval_set((await registry(rt).version(row.id, version)).spec)
    if held is not None and held.pass_rate is not None:
        checks = replace(checks, min_pass_rate=held.pass_rate)
    async with tenant_tx(rt.db) as conn:
        found = await version_gate(
            conn, ASSET_AGENT, row.id, version, checks, cases=len(held.cases) if held is not None else None
        )
    steps = _steps(checks, version, found)
    if not found.blocked:
        return [], steps
    return [_problem(*_why(found, version, steps), steps)], steps


def _why(found: VersionGate, version: int, steps: list[GateStep]) -> tuple[str, str]:
    """The problem's kind and message for a blocked version: run, but not since its content changed (whatever the
    team's setting); no cases or no run (only with evalsRequired); else the blocking steps that failed."""
    required = "The team requires evals to publish, and"
    if found.stale:
        return "eval_not_run", f"{CHANGED} on version {version}; run its evals again."
    if found.pass_rate_result == STEP_PENDING:
        if found.cases == 0:
            return "eval_no_cases", f"{required} this agent has no saved cases."
        return "eval_not_run", f"{required} no saved cases have run on version {version}."
    failed = [f"{s['label']}: {s['detail']}" for s in steps if s["result"] == STEP_FAIL and s["mode"] == MODE_BLOCKING]
    return "eval_failed", f"A blocking eval step failed on version {version}. " + " ".join(failed)


async def problems(rt: Runtime, row: AgentRow, version: int) -> list[Json]:
    """Only the problems of `gate`."""
    return (await gate(rt, row, version))[0]
