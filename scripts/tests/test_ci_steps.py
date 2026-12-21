"""ci_steps.py: a CI step with no twin, a list entry CI no longer has, and a plan that runs nothing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_steps

ROOT = Path(__file__).resolve().parents[2]


def test_a_ci_step_with_no_twin_is_refused() -> None:
    workflow, listed = ci_steps.load()
    workflow["jobs"]["docs"]["steps"].append({"run": "echo planted"})
    assert any("echo planted" in p for p in ci_steps.check(workflow, listed))


def test_a_listed_step_ci_no_longer_has_is_refused() -> None:
    workflow, listed = ci_steps.load()
    listed["docs"].append({"step": "gone step", "twin": "true"})
    listed["gone-job"] = [{"step": "x", "twin": "true"}]
    problems = ci_steps.check(workflow, listed)
    assert any("gone step" in p for p in problems) and any("gone-job" in p for p in problems)


def test_plan_prints_the_twins_and_runs_nothing() -> None:
    out = subprocess.run(
        ["make", "-s", "ci-local", "PLAN=1", "FULL=1", "JOB=docs"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert out.strip().splitlines()[-2:] == ["[docs]", "   make -s docs-verify"]


def _ci_ok_verdict(
    event: str, plan: str, ready: str, plan_may_skip: str = "false", draft: str = "false"
) -> subprocess.CompletedProcess[str]:
    """Runs ci-ok's last step as written in ci.yml, with the needs a run would hand it."""
    workflow, _ = ci_steps.load()
    step = workflow["jobs"]["ci-ok"]["steps"][-1]
    needs = {"plan": {"result": plan}, "checks": {"result": "skipped"}, "ready": {"result": ready}}
    env = {
        "PATH": "/usr/bin:/bin",
        "NEEDS": json.dumps(needs, indent=2),
        "DRAFT": draft,
        "EVENT": event,
        "PLAN_MAY_SKIP": plan_may_skip,
    }
    return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)


def test_ci_ok_fails_a_pull_request_run_where_plan_and_ready_were_skipped() -> None:
    # Not a draft: nothing ran and nobody meant it not to.
    assert _ci_ok_verdict("pull_request", "skipped", "skipped").returncode == 1


def test_ci_ok_reports_a_draft_as_neutral_instead_of_failing_it() -> None:
    # 21 of the 60 newest failed pull request runs failed only ci-ok, for being a draft that ran nothing by design.
    done = _ci_ok_verdict("pull_request", "skipped", "skipped", draft="true")
    assert done.returncode == 0, done.stdout
    assert "neutral" in done.stdout, done.stdout


def test_ci_ok_still_passes_a_real_run_a_push_and_the_rc_pull_request() -> None:
    assert _ci_ok_verdict("pull_request", "success", "success").returncode == 0
    assert _ci_ok_verdict("push", "success", "skipped").returncode == 0
    assert _ci_ok_verdict("pull_request", "skipped", "skipped", plan_may_skip="true").returncode == 0
