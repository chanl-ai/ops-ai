"""scripts/ci_run_cap.py, the limit of 3 CI runs per pull request, by failure mode: the fourth run starts anyway, a run
that never did anything uses up the allowance, the label does not lift the limit, runs from before the cap counted."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_run_cap
from ci_run_cap import LABEL, STEP, decide

AFTER = "2026-12-06T08:00:00Z"


def step(name: str, conclusion: str) -> dict[str, str]:
    return {"name": name, "status": "completed", "conclusion": conclusion}


def plan_job(cap: str) -> dict[str, Any]:
    """The plan job as the jobs API returns it (trimmed): the cap's own step is the third."""
    return {
        "name": "plan",
        "conclusion": "failure" if cap == "failure" else "success",
        "steps": [
            step("Set up job", "success"),
            step("Run actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "success"),
            step(STEP, cap),
            step("Run ./.github/actions/setup", "skipped" if cap == "failure" else "success"),
            step("Complete job", "success"),
        ],
    }


def ran(run_id: int, created: str = AFTER, other: str = "success") -> dict[str, Any]:
    return {"id": run_id, "created_at": created, "jobs": [plan_job("success"), {"name": "checks", "conclusion": other}]}


def refused(run_id: int) -> dict[str, Any]:
    """Run 47570517775 of the cap's first week, trimmed: the cap step failed, release-gate skipped, and `ready`
    (`if: always()`) and `ci-ok` failed, so a rule that looks at the other jobs still counts it."""
    return {
        "id": run_id,
        "created_at": AFTER,
        "jobs": [
            plan_job("failure"),
            {"name": "release-gate", "conclusion": "skipped", "steps": []},
            {"name": "ready", "conclusion": "failure", "steps": [step("Ready for the queue", "failure")]},
            {"name": "ci-ok", "conclusion": "failure", "steps": [step("Complete job", "success")]},
        ],
    }


def draft(run_id: int) -> dict[str, Any]:
    """A draft pull request's run: the plan job is skipped, only ci-ok reports."""
    return {
        "id": run_id,
        "created_at": AFTER,
        "jobs": [{"name": "plan", "conclusion": "skipped", "steps": []}, {"name": "ci-ok", "steps": []}],
    }


def cancelled_before_start(run_id: int) -> dict[str, Any]:
    return {"id": run_id, "created_at": AFTER, "jobs": [{"name": "plan", "conclusion": "cancelled", "steps": []}]}


def test_the_third_run_is_allowed_and_the_fourth_refused() -> None:
    assert decide([ran(1), ran(2)], [], current=3) == (True, 3)
    assert decide([ran(1), ran(2), ran(3)], [], current=4) == (False, 4)


def test_the_label_allows_the_fourth_run() -> None:
    assert decide([ran(1), ran(2), ran(3)], [LABEL], current=4) == (True, 4)


def test_draft_skips_and_cancelled_before_start_do_not_count() -> None:
    runs = [ran(1), draft(2), cancelled_before_start(3), ran(4)]
    assert decide(runs, [], current=5) == (True, 3)


def test_the_run_being_judged_is_not_counted_against_itself() -> None:
    assert decide([ran(1), ran(2), ran(3)], [], current=3) == (True, 3)


def test_a_run_the_cap_refused_does_not_count_even_when_its_other_jobs_failed_loudly() -> None:
    assert decide([ran(1), ran(2), refused(3), refused(4)], [], current=5) == (True, 3)


def test_a_run_counts_from_the_second_the_cap_started_and_a_failed_real_run_still_counts() -> None:
    exactly = ran(1, created="2026-12-05T21:02:27Z")
    before = ran(2, created="2026-12-05T21:02:26Z")
    assert decide([exactly, before], [], current=3) == (True, 2)
    failed = ran(4, other="failure")
    assert decide([failed, failed | {"id": 5}, failed | {"id": 6}], [], current=7) == (False, 4)


def run_listing(ids: range, created: str = AFTER) -> dict[str, Any]:
    return {"workflow_runs": [{"id": i, "created_at": created, "pull_requests": [{"number": 7}]} for i in ids]}


def test_main_pages_until_a_short_page_and_refuses_the_fourth_with_an_error_annotation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in {"GITHUB_REPOSITORY": "o/r", "PR": "7", "BRANCH": "b", "RUN_ID": "9"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ci_run_cap, "PAGE", 2)
    asked: list[str] = []

    def fake_gh(path: str) -> object:
        asked.append(path)
        if "/labels" in path:
            return []
        if path.endswith("/jobs?per_page=100"):
            return {"jobs": [plan_job("success")]}
        page = int(path.rsplit("page=", 1)[1])
        # Page 1 is full, page 2 is short (one run), page 3 must never be asked for.
        return {1: run_listing(range(1, 3)), 2: run_listing(range(3, 4))}[page]

    monkeypatch.setattr(ci_run_cap, "_gh", fake_gh)
    assert ci_run_cap.main() == 1
    assert capsys.readouterr().out.startswith("::error title=CI run limit::this is CI run 4 on #7; the limit is 3.")
    assert not [a for a in asked if a.endswith("page=3")]


def test_the_plan_job_has_a_step_named_exactly_as_the_cap_counts() -> None:
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text())
    assert STEP in [s.get("name") for s in workflow["jobs"]["plan"]["steps"]]
