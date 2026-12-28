"""ci_steps.py: a CI step with no twin, a list entry CI no longer has, and a plan that runs nothing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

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


def _ci_ok_verdict(event: str, plan: str, ready: str, plan_may_skip: str = "false") -> subprocess.CompletedProcess[str]:
    """Runs ci-ok's last step as written in ci.yml, with the needs a run would hand it."""
    workflow, _ = ci_steps.load()
    step = workflow["jobs"]["ci-ok"]["steps"][-1]
    needs = {"plan": {"result": plan}, "checks": {"result": "skipped"}, "ready": {"result": ready}}
    env = {
        "PATH": "/usr/bin:/bin",
        "NEEDS": json.dumps(needs, indent=2),
        "DRAFT": "true" if plan == "skipped" else "false",
        "EVENT": event,
        "PLAN_MAY_SKIP": plan_may_skip,
    }
    return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)


def test_ci_ok_fails_a_pull_request_run_where_plan_and_ready_were_skipped() -> None:
    assert _ci_ok_verdict("pull_request", "skipped", "skipped").returncode == 1


def test_ci_ok_still_passes_a_real_run_a_push_and_the_rc_pull_request() -> None:
    assert _ci_ok_verdict("pull_request", "success", "success").returncode == 0
    assert _ci_ok_verdict("push", "success", "skipped").returncode == 0
    assert _ci_ok_verdict("pull_request", "skipped", "skipped", plan_may_skip="true").returncode == 0


def test_a_step_moved_into_an_action_with_no_entry_is_refused(tmp_path, monkeypatch, capsys) -> None:
    action = tmp_path / "planted" / "action.yml"
    action.parent.mkdir()
    action.write_text("runs:\n  using: composite\n  steps:\n    - name: Planted step\n      run: 'true'\n")
    monkeypatch.setattr(ci_steps, "ACTIONS", tmp_path, raising=False)
    assert ci_steps.main(["--check"]) == 1
    assert "Planted step" in capsys.readouterr().out


def test_a_job_that_holds_the_same_step_twice_is_refused() -> None:
    """One entry covered both, so the second ran in CI with no twin and no reason of its own."""
    # The second has no name: its first command line is the first step's name.
    twice = [{"name": "make lint", "run": "true"}, {"run": "make lint\nmake docs"}]
    listed = {"one": [{"step": "make lint", "twin": "make lint"}], "two": [{"step": "make lint", "twin": "make lint"}]}
    jobs = {"one": {"steps": twice}, "two": {"steps": twice[:1]}}

    problems = ci_steps.check({"jobs": jobs}, listed)

    assert problems == ["one: 2 steps are 'make lint', so one entry would cover them all; give each its own `name:`"]


def test_an_action_written_as_yaml_is_read_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "made-up").mkdir()
    (tmp_path / "made-up/action.yaml").write_text("runs:\n  using: composite\n  steps:\n    - run: echo planted\n")
    monkeypatch.setattr(ci_steps, "ACTIONS", tmp_path)

    assert ci_steps.ci_steps(ci_steps.load_actions()[0]) == {"made-up": ["echo planted"]}
