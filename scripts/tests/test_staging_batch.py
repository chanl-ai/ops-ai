"""scripts/staging_batch.py, the rule that runs the staging checks once per batch of merges, by failure mode: a batch
that starts too early or never starts, and two batches that overlap."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yaml
from staging_batch import batch_sha, due


def test_nine_commits_in_an_hour_is_not_due() -> None:
    assert not due(commits=9, hours=1, state="success")


def test_ten_commits_is_due_and_one_commit_after_three_hours_is_due() -> None:
    assert due(commits=10, hours=0.2, state="success")
    assert due(commits=1, hours=3, state="failure")


def test_a_running_batch_blocks_until_it_is_ninety_minutes_old() -> None:
    assert not due(commits=40, hours=0.5, state="pending")
    assert due(commits=1, hours=2, state="pending")


def test_no_commit_since_the_last_batch_is_never_due() -> None:
    assert not due(commits=0, hours=48, state="success")


def test_the_batch_job_has_a_concurrency_group_of_its_own_that_never_cancels() -> None:
    root = Path(__file__).resolve().parents[2]
    job = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())["jobs"]["staging-batch"]
    assert job["concurrency"] == {"group": "staging-batch", "cancel-in-progress": False}


def test_the_status_goes_on_the_deployed_commit_and_nothing_runs_when_none_was_deployed() -> None:
    assert batch_sha("aaa", "aaa") == ("aaa", "")
    assert batch_sha("aaa", "bbb") == ("bbb", "deployed commit bbb, not aaa")
    assert batch_sha("aaa", "") == ("", "")


def test_the_local_twin_reads_the_deployed_sha_so_it_does_not_always_print_due_false() -> None:
    root = Path(__file__).resolve().parents[2]
    steps = json.loads((root / "scripts/ci_steps.json").read_text())["jobs"]["staging-batch"]
    twin = next(s["twin"] for s in steps if s["step"] == "Is a batch due")
    assert "DEPLOYED=" in twin and "fly image show" in twin
