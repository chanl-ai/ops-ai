"""The ci-ok step of ci.yml, run as written: it must not report green when the plan did not run."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"


def run_ci_ok(plan: str, *, draft: str = "false", plan_may_skip: str = "false") -> int:
    step = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["ci-ok"]["steps"][0]
    needs = {"plan": {"result": plan}, "checks": {"result": "skipped" if plan == "skipped" else "success"}}
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "NEEDS": json.dumps(needs, indent=2),
        "DRAFT": draft,
        "PLAN_MAY_SKIP": plan_may_skip,
    }
    return subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, check=False).returncode


def test_green_needs_with_a_successful_plan_pass() -> None:
    assert run_ci_ok("success") == 0


@pytest.mark.parametrize("plan", ["skipped", "cancelled", "failure"])
def test_a_plan_that_did_not_succeed_fails_ci_ok(plan: str) -> None:
    assert run_ci_ok(plan) == 1


def test_a_draft_pull_request_still_reports_success_without_a_plan() -> None:
    assert run_ci_ok("skipped", draft="true") == 0


def test_an_rc_or_hotfix_pull_request_into_main_may_skip_the_plan() -> None:
    assert run_ci_ok("skipped", plan_may_skip="true") == 0
