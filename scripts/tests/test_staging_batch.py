"""scripts/staging_batch.py, the rule that runs the staging checks once per batch of merges, by failure mode: a batch
that starts too early or never starts, and two batches that overlap."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from staging_batch import due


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
