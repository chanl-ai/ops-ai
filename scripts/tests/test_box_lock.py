"""scripts/box-lock.sh: one agent drives a box at a time. Two agents running use cases on one box at once moved its
checkout under each other and each reported the other's results."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-lock.sh"
NOW = 1_800_000_000


def lock(tmp_path: Path, verb: str, owner: str, now: int = NOW) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "VERB": verb, "OWNER": owner, "LOCK_FILE": str(tmp_path / "lock"), "NOW": str(now)}
    # Piped the way sprite-lane.sh sends it into the box.
    return subprocess.run(
        ["bash", "-s"], input=SCRIPT.read_text(), env=env, capture_output=True, text=True, check=False
    )


def test_a_second_owner_is_refused_while_the_lock_is_fresh(tmp_path: Path) -> None:
    assert lock(tmp_path, "take", "builder-a").returncode == 0
    out = lock(tmp_path, "take", "qa-b", NOW + 44 * 60)
    assert out.returncode == 1 and "held by builder-a for 44 min" in out.stderr, out.stderr
    assert (tmp_path / "lock").read_text().split() == ["builder-a", str(NOW)]


def test_a_lock_older_than_45_minutes_is_taken_with_a_line_saying_so(tmp_path: Path) -> None:
    lock(tmp_path, "take", "builder-a")
    out = lock(tmp_path, "take", "qa-b", NOW + 46 * 60)
    assert out.returncode == 0 and "stale lock of builder-a (46 min) taken by qa-b" in out.stdout, out.stdout
    assert (tmp_path / "lock").read_text().split()[0] == "qa-b"


def test_the_owner_retakes_to_refresh_and_only_the_owner_releases(tmp_path: Path) -> None:
    lock(tmp_path, "take", "builder-a")
    assert lock(tmp_path, "take", "builder-a", NOW + 600).returncode == 0
    assert (tmp_path / "lock").read_text().split() == ["builder-a", str(NOW + 600)]
    assert lock(tmp_path, "release", "qa-b").returncode == 1
    assert (tmp_path / "lock").exists()
    assert lock(tmp_path, "release", "builder-a").returncode == 0
    assert not (tmp_path / "lock").exists()


def test_a_taker_must_name_itself(tmp_path: Path) -> None:
    out = lock(tmp_path, "take", "")
    assert out.returncode == 2 and "OWNER" in out.stderr, out.stderr
    assert not (tmp_path / "lock").exists()
