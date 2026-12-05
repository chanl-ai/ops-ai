"""scripts/ci_run_cap.py, the limit of 3 CI runs per pull request, by failure mode: the fourth run starts anyway, a run
that never did anything uses up the allowance, the label does not lift the limit."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_run_cap
import pytest
from ci_run_cap import LABEL, decide

AFTER = "2026-12-06T08:00:00Z"
PLAN = {"name": "plan", "steps": [{"status": "completed", "conclusion": "success"}]}


def ran(run_id: int, created: str = AFTER) -> dict[str, Any]:
    return {"id": run_id, "created_at": created, "jobs": [PLAN, {"name": "checks", "conclusion": "success"}]}


def draft(run_id: int) -> dict[str, Any]:
    """A draft pull request's run: the plan job is skipped, only ci-ok reports."""
    return {
        "id": run_id,
        "created_at": AFTER,
        "jobs": [{"name": "plan", "conclusion": "skipped", "steps": []}, {"name": "ci-ok", "steps": []}],
    }


def cancelled_before_start(run_id: int) -> dict[str, Any]:
    step = {"status": "completed", "conclusion": "cancelled"}
    return {"id": run_id, "created_at": AFTER, "jobs": [{"name": "plan", "conclusion": "cancelled", "steps": [step]}]}


def refused(run_id: int) -> dict[str, Any]:
    """The run the cap itself refused: plan failed, every other job skipped, ci-ok reported."""
    skipped = [{"name": n, "conclusion": "skipped"} for n in ("checks", "service", "docs")]
    return {"id": run_id, "created_at": AFTER, "jobs": [PLAN, *skipped, {"name": "ci-ok", "conclusion": "failure"}]}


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


def test_main_refuses_the_fourth_run_with_an_error_annotation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in {"GITHUB_REPOSITORY": "o/r", "PR": "7", "BRANCH": "b", "RUN_ID": "4"}.items():
        monkeypatch.setenv(key, value)
    plan_ran = [PLAN, {"name": "checks", "conclusion": "success"}]

    def fake_gh(path: str) -> object:
        if "/labels" in path:
            return []
        if path.endswith("/jobs?per_page=100"):
            return {"jobs": plan_ran}
        return {
            "workflow_runs": [{"id": i, "created_at": AFTER, "pull_requests": [{"number": 7}]} for i in (1, 2, 3, 4)]
        }

    monkeypatch.setattr(ci_run_cap, "_gh", fake_gh)
    assert ci_run_cap.main() == 1
    assert capsys.readouterr().out.startswith("::error title=CI run limit::this is CI run 4 on #7; the limit is 3.")


def test_runs_before_the_cap_started_and_runs_it_refused_do_not_count() -> None:
    before = ran(1, created="2026-12-05T21:02:26Z")
    assert decide([before, before | {"id": 2}, before | {"id": 3}, ran(4)], [], current=5) == (True, 2)
    assert decide([ran(1), ran(2), refused(3), refused(4)], [], current=5) == (True, 3)
