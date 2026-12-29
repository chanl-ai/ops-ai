"""scripts/box-lock.sh: one agent drives a box at a time. Two agents running use cases on one box at once moved its
checkout under each other and each reported the other's results."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-lock.sh"
NOW = 1_800_000_000


def lock(tmp_path: Path, verb: str, owner: str, now: int = NOW, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "VERB": verb, "OWNER": owner, "LOCK_FILE": str(tmp_path / "lock"), "NOW": str(now), **extra}
    # Piped the way sprite-lane.sh sends it into the box.
    return subprocess.run(
        ["bash", "-s"], input=SCRIPT.read_text(), env=env, capture_output=True, text=True, check=False
    )


def test_a_second_owner_is_refused_while_the_lock_is_fresh(tmp_path: Path) -> None:
    assert lock(tmp_path, "take", "builder-a").returncode == 0
    out = lock(tmp_path, "take", "qa-b", NOW + 44 * 60)
    assert out.returncode == 1 and "held by builder-a for 44 min" in out.stderr, out.stderr
    assert (tmp_path / "lock").read_text().split()[:2] == ["builder-a", str(NOW)]


def test_a_lock_older_than_45_minutes_is_taken_with_a_line_saying_so(tmp_path: Path) -> None:
    lock(tmp_path, "take", "builder-a")
    out = lock(tmp_path, "take", "qa-b", NOW + 46 * 60)
    assert out.returncode == 0 and "stale lock of builder-a (46 min) taken by qa-b" in out.stdout, out.stdout
    assert (tmp_path / "lock").read_text().split()[0] == "qa-b"


def test_the_owner_renews_and_only_the_owner_releases(tmp_path: Path) -> None:
    lock(tmp_path, "take", "builder-a")
    assert lock(tmp_path, "renew", "builder-a", NOW + 600).returncode == 0
    assert (tmp_path / "lock").read_text().split()[:2] == ["builder-a", str(NOW + 600)]
    assert lock(tmp_path, "release", "qa-b").returncode == 1
    assert (tmp_path / "lock").exists()
    assert lock(tmp_path, "release", "builder-a").returncode == 0
    assert not (tmp_path / "lock").exists()


def test_a_taker_must_name_itself(tmp_path: Path) -> None:
    out = lock(tmp_path, "take", "")
    assert out.returncode == 2 and "OWNER" in out.stderr, out.stderr
    assert not (tmp_path / "lock").exists()


def one_of_two_takers_of_a_stale_lock_wins(tmp_path: Path) -> None:
    lock(tmp_path, "take", "old")
    env = {**os.environ, "VERB": "take", "LOCK_FILE": str(tmp_path / "lock"), "NOW": str(NOW + 3600)}
    env["BOX_LOCK_PAUSE"] = "0.6"
    takers = [
        subprocess.Popen(
            ["bash", "-s"],
            stdin=subprocess.PIPE,
            env={**env, "OWNER": who},
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for who in ("qa-a", "qa-b")
    ]
    for t in takers:
        assert t.stdin is not None
        t.stdin.write(SCRIPT.read_text())
        t.stdin.close()
    codes = sorted(t.wait() for t in takers)
    assert codes == [0, 1], codes
    # Refused because the other holds the box, not because the two writes collided.
    refused = next(t for t in takers if t.returncode == 1)
    assert refused.stderr is not None
    error = refused.stderr.read()
    assert "box held by qa-" in error, error


def test_two_takers_of_a_stale_lock_cannot_both_win(tmp_path: Path) -> None:
    """Both read the stale lock, the second deleted the first one's fresh lock, and both printed taken."""
    one_of_two_takers_of_a_stale_lock_wins(tmp_path)


@pytest.mark.usefixtures("mkdir_accepts_an_existing_folder")
def test_two_takers_cannot_both_win_when_mkdir_accepts_an_existing_folder(tmp_path: Path) -> None:
    """Both takers were let through to read the stale lock together, and both were told the box was theirs."""
    one_of_two_takers_of_a_stale_lock_wins(tmp_path)


def test_a_fresh_run_lock_is_refused_even_to_the_same_owner_but_a_hold_is_kept(tmp_path: Path) -> None:
    """Agents sharing a checkout share the default owner, so a second run as the same owner took the first one's box."""
    lock(tmp_path, "take", "dev@ops-ai")
    again = lock(tmp_path, "take", "dev@ops-ai", NOW + 60)
    assert again.returncode == 1 and "box held by dev@ops-ai" in again.stderr, again.stdout
    late = lock(tmp_path, "take", "dev@ops-ai", NOW + 2701)
    assert late.returncode == 0 and "stale lock of dev@ops-ai" in late.stdout, late.stdout
    lock(tmp_path, "release", "dev@ops-ai")
    lock(tmp_path, "take", "dev@ops-ai", KIND="hold")
    run = lock(tmp_path, "take", "dev@ops-ai", NOW + 60)
    assert "kept" in run.stdout and (tmp_path / "lock").read_text().split()[2] == "hold", run.stdout


def test_a_third_counted_run_is_refused_until_the_limit_is_raised(tmp_path: Path) -> None:
    runs = {"BRANCH": "feat/x-thing", "SHA": "abc1234", "RUNS_DIR": str(tmp_path / "runs")}
    assert [lock(tmp_path, "runs", "a", **runs).returncode for _ in range(2)] == [0, 0]
    third = lock(tmp_path, "runs", "a", **runs)
    assert third.returncode == 1 and "used 2 of 2" in third.stderr, third.stderr
    assert lock(tmp_path, "runs", "a", LIMIT="3", **runs).returncode == 0


def test_a_box_without_its_folder_is_locked_quietly_and_a_lock_that_cannot_be_written_fails(tmp_path: Path) -> None:
    """Every run on a box without ~/box printed "~/box/lock: No such file or directory", and a lock write that failed
    still printed "box locked", so the run went ahead without holding the box."""
    box = tmp_path / "box"
    out = lock(box, "take", "builder-a")
    assert out.returncode == 0 and out.stderr == "", out.stderr
    assert (box / "lock").read_text().split()[0] == "builder-a"

    lock(box, "release", "builder-a")
    (box / "lock.tmp").mkdir()
    out = lock(box, "take", "builder-a")
    assert out.returncode == 1 and "could not write" in out.stderr, (out.stdout, out.stderr)
    assert "box locked" not in out.stdout


def test_many_takers_never_pass_a_mutex_left_by_a_killed_one_together(tmp_path: Path) -> None:
    """A taker that had seen the old mutex removed the one another had just made, and both were told the box was
    theirs; and a taker removed at its end whatever mutex was there."""
    mutex = tmp_path / "lock.mutex"
    # Each look at the mutex's age is followed by a wait, so that others act between the look and the removal.
    (tmp_path / "find").write_text(f'#!/bin/sh\n{shutil.which("find")} "$@"\nsleep "0.$(($$ % 4))"\n')
    (tmp_path / "find").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "VERB": "take"}
    env |= {"LOCK_FILE": str(tmp_path / "lock"), "NOW": str(NOW), "BOX_LOCK_PAUSE": "0.2"}

    def take(owner: str) -> subprocess.Popen[bytes]:
        return subprocess.Popen(["bash", "-c", SCRIPT.read_text()], env={**env, "OWNER": owner}, stderr=subprocess.PIPE)

    for _ in range(6):
        (tmp_path / "lock").write_text(f"old {NOW - 3600} run\n")
        mutex.touch()
        os.utime(mutex, (time.time() - 180,) * 2)
        takers = [take(f"qa-{n}") for n in range(6)]
        said = [t.communicate(timeout=30)[1].decode() for t in takers]
        assert sorted(t.returncode for t in takers) == [0, 1, 1, 1, 1, 1], said
        assert sorted(p.name for p in tmp_path.iterdir()) == ["find", "lock"]

    # Left by a taker killed while it was clearing an old mutex: both go.
    (tmp_path / "lock").unlink()
    for left in (mutex, tmp_path / "lock.mutex.takeover"):
        left.touch()
        os.utime(left, (time.time() - 180,) * 2)
    alone = take("qa-alone")
    assert alone.wait(timeout=30) == 0, alone.communicate()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["find", "lock"]

    # A mutex that is made and cannot be written, as on a full disk, is taken away again, and `release` says so at once.
    full = f"ulimit -f 0; {SCRIPT.read_text()}"
    begun = time.monotonic()
    failed = subprocess.run(
        ["bash", "-c", full],
        env=env | {"VERB": "release", "OWNER": "qa-alone"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1 and "could not write" in failed.stderr, failed
    assert time.monotonic() - begun < 10 and not mutex.exists() and (tmp_path / "lock").exists()

    env["BOX_LOCK_PAUSE"] = "3"
    (tmp_path / "lock").write_text(f"old {NOW - 3600} run\n")
    slow = take("qa-slow")
    deadline = time.monotonic() + 20
    while not (mutex.exists() and mutex.stat().st_size):
        assert time.monotonic() < deadline, "the mutex was never made"
        time.sleep(0.01)
    mutex.write_text("another taker's\n")
    slow.communicate(timeout=30)
    assert mutex.read_text() == "another taker's\n"
