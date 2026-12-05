"""scripts/ci_run_cap.py, the limit of 3 CI runs per pull request, by failure mode: the fourth run starts anyway, a run
that never did anything uses up the allowance, the label does not lift the limit."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci_run_cap import LABEL, decide


def ran(run_id: int) -> dict[str, Any]:
    return {"id": run_id, "jobs": [{"name": "plan", "steps": [{"status": "completed", "conclusion": "success"}]}]}


def draft(run_id: int) -> dict[str, Any]:
    """A draft pull request's run: the plan job is skipped, only ci-ok reports."""
    return {
        "id": run_id,
        "jobs": [{"name": "plan", "conclusion": "skipped", "steps": []}, {"name": "ci-ok", "steps": []}],
    }


def cancelled_before_start(run_id: int) -> dict[str, Any]:
    step = {"status": "completed", "conclusion": "cancelled"}
    return {"id": run_id, "jobs": [{"name": "plan", "conclusion": "cancelled", "steps": [step]}]}


def test_the_third_run_is_allowed_and_the_fourth_refused() -> None:
    assert decide([ran(1), ran(2)], [], current=3) == (True, 3)
    assert decide([ran(1), ran(2), ran(3)], [], current=4) == (False, 4)


def test_the_label_allows_the_fourth_run() -> None:
    assert decide([ran(1), ran(2), ran(3)], [LABEL], current=4) == (True, 4)


def test_draft_skips_and_cancelled_before_start_do_not_count() -> None:
    runs = [ran(1), draft(2), cancelled_before_start(3), ran(4)]
    assert decide(runs, [], current=5) == (True, 3)
