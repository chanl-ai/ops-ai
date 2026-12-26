"""make box-lock-status: a lock nobody renewed looked like a live one, so the next agent waited on a dead owner."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NOW = 1_800_000_000


def show(tmp_path: Path, age: int, **extra: str) -> str:
    (tmp_path / "lock").write_text(f"builder-a {NOW - age} hold\n")
    env = {**os.environ, "VERB": "show", "LOCK_FILE": str(tmp_path / "lock"), "NOW": str(NOW), **extra}
    return subprocess.run(
        ["bash", "-s"],
        input=(ROOT / "scripts/box-lock.sh").read_text(),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    ).stdout


def test_status_gives_the_age_and_marks_a_lock_past_box_lock_stale(tmp_path: Path) -> None:
    fresh = show(tmp_path, 600)
    assert "builder-a" in fresh and "10 min" in fresh and "stale" not in fresh, fresh
    old = show(tmp_path, 3000)
    assert "50 min" in old and "STALE" in old, old
    assert "STALE" not in show(tmp_path, 3000, BOX_LOCK_STALE="4000")
    assert "STALE" in show(tmp_path, 700, BOX_LOCK_STALE="600")
