"""scripts/lane-close.sh (`make lane-close BRANCH=<b>`): the builder's last step after its pull request merges. Trees
were never closed, so 35 sat beside the main checkout; a close that removed a tree holding unpushed or uncommitted work
would lose it, since only that folder held it. Whether a tree may go (kept list, files, processes, container mounts,
stack volumes) is the planning checkout's worktree-cleanup.sh --check/--close, stood in for here; a refused close must
stop no preview, because stopping one drops its database volume."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "lane-close.sh"
ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}
# Stand-in for the planning checkout's worktree-cleanup.sh: logs each call, refuses while the tree holds a file named
# REFUSE, refuses a full check or a close (not --quick) while it holds HELD, as the real one does for a process with
# files open, and on --close removes the tree.
CHECK = """#!/bin/sh
echo "$*" >> "$LOG"
[ -e "$2/REFUSE" ] && { echo "refuse: $2 is dirty, 1 files"; exit 1; }
[ -e "$2/HELD" ] && [ "$3" != --quick ] && { echo "refuse: $2 is held by sleep/1"; exit 1; }
common=$(git -C "$2" rev-parse --path-format=absolute --git-common-dir)
[ "$1" = --close ] && git --git-dir="$common" worktree remove "$2"
exit 0
"""
# Stand-in for preview.py: a preview runs while the file $RUNS exists; --dry-run says what stop would do. While
# $RUNS.refused exists it refuses the stop, as preview.py does when another checkout's stack shares the offset.
PREVIEW = """#!/bin/sh
echo "preview $*" >> "$LOG"
[ -e "$RUNS.refused" ] && { echo "refused: offset 36000 also runs a stack from /other" >&2; exit 1; }
[ -e "$RUNS" ] || { echo "no preview for $3" >&2; exit 1; }
[ "$4" = --dry-run ] && { echo "would stop $3"; exit 0; }
exit 0
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], env=ENV, capture_output=True, text=True, check=True).stdout


def repo(tmp_path: Path, branch: str = "fix/lane-thing") -> tuple[Path, Path, dict[str, str]]:
    """A main checkout, its origin, a lane tree on `branch` with one pushed commit in lanes.tsv, and the env."""
    origin, main, tree = tmp_path / "origin.git", tmp_path / "main", tmp_path / "wt" / "lane"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "develop", str(main)], check=True)
    git(main, "commit", "-q", "--allow-empty", "-m", "a")
    git(main, "remote", "add", "origin", str(origin))
    git(main, "push", "-q", "origin", "develop")
    git(main, "worktree", "add", "-q", "--no-track", "-b", branch, str(tree), "origin/develop")
    (tree / "f.txt").write_text("one\n")
    git(tree, "add", "f.txt")
    git(tree, "commit", "-q", "-m", "work")
    git(tree, "push", "-q", "origin", branch)
    (main / ".git" / "lanes.tsv").write_text(
        f"2026-12-20T00:00:00Z\t{branch}\t{tree}\n2026-12-20T00:00:00Z\tother\t/x\n"
    )
    plat = tmp_path / "plat" / "scripts" / "pm"
    plat.mkdir(parents=True)
    (plat / "worktree-cleanup.sh").write_text(CHECK)
    (tmp_path / "preview").write_text(PREVIEW)
    (tmp_path / "preview").chmod(0o755)
    env = {
        **ENV,
        "LANE_PLATFORM": str(tmp_path / "plat"),
        "LANE_PREVIEW": str(tmp_path / "preview"),
        "LOG": str(tmp_path / "log"),
        "RUNS": str(tmp_path / "preview-runs"),
    }
    return main, tree, env


def close(main: Path, env: dict[str, str], branch: str = "fix/lane-thing") -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), branch], cwd=main, env=env, capture_output=True, text=True, check=False)


def calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "log"
    return log.read_text().splitlines() if log.exists() else []


def merge_into_develop(main: Path, branch: str = "fix/lane-thing") -> None:
    git(main, "fetch", "-q", "origin")
    git(main, "merge", "-q", "--ff-only", f"origin/{branch}")
    git(main, "push", "-q", "origin", "develop")
    git(main, "fetch", "-q", "origin")


def test_a_tree_the_cleanup_check_refuses_is_kept_and_no_preview_is_stopped(tmp_path: Path) -> None:
    main, tree, env = repo(tmp_path)
    merge_into_develop(main)
    (tree / "REFUSE").write_text("x")
    out = close(main, env)
    assert out.returncode != 0 and "dirty" in out.stdout + out.stderr, out.stdout + out.stderr
    assert tree.is_dir() and "fix/lane-thing" in (main / ".git" / "lanes.tsv").read_text()
    assert [c for c in calls(tmp_path) if c.startswith("preview") and "--dry-run" not in c] == [], calls(tmp_path)


def test_a_tree_with_a_commit_on_no_remote_is_refused_and_kept(tmp_path: Path) -> None:
    main, tree, env = repo(tmp_path)
    (tree / "g.txt").write_text("two\n")
    git(tree, "add", "g.txt")
    git(tree, "commit", "-q", "-m", "not pushed")
    out = close(main, env)
    assert out.returncode != 0 and "not pushed" in out.stdout + out.stderr, out.stdout + out.stderr
    assert tree.is_dir() and not any(c.startswith("preview") and "--dry-run" not in c for c in calls(tmp_path))


def test_the_checks_run_before_the_preview_stops_and_the_close_after_it_for_the_exact_branch(tmp_path: Path) -> None:
    main, tree, env = repo(tmp_path)
    merge_into_develop(main)
    (tmp_path / "preview-runs").write_text("x")
    out = close(main, env)
    assert out.returncode == 0, out.stdout + out.stderr
    real = str(tree.resolve())
    stop = "preview stop --branch fix/lane-thing"
    assert calls(tmp_path) == [f"{stop} --dry-run", f"--check {real} --quick", stop, f"--close {real}"]
    assert not tree.exists()
    assert "fix/lane-thing" not in git(main, "branch", "--list")
    assert (main / ".git" / "lanes.tsv").read_text() == "2026-12-20T00:00:00Z\tother\t/x\n"


def test_a_squash_merged_tree_whose_remote_branch_was_deleted_is_removed(tmp_path: Path) -> None:
    """GitHub's squash merge leaves the branch's commits on no remote once the branch is deleted; the content is in
    develop, so nothing is lost."""
    main, tree, env = repo(tmp_path)
    git(main, "fetch", "-q", "origin")
    git(main, "merge", "-q", "--squash", "origin/fix/lane-thing")
    git(main, "commit", "-q", "-m", "squashed")
    git(main, "push", "-q", "origin", "develop", ":fix/lane-thing")
    git(main, "fetch", "-q", "--prune", "origin")
    out = close(main, env)
    assert out.returncode == 0, out.stdout + out.stderr
    assert not tree.exists()


def test_with_no_preview_a_held_tree_is_refused_by_the_full_check_before_anything_else(tmp_path: Path) -> None:
    """Held files and container mounts are skipped only while the branch's own preview runs, since its processes and
    containers hold the tree; with none, the full check refuses first."""
    main, tree, env = repo(tmp_path)
    merge_into_develop(main)
    (tree / "HELD").write_text("x")
    out = close(main, env)
    assert out.returncode != 0 and "held by" in out.stdout + out.stderr, out.stdout + out.stderr
    real = str(tree.resolve())
    assert calls(tmp_path) == ["preview stop --branch fix/lane-thing --dry-run", f"--check {real}"]
    assert tree.is_dir()


def test_a_preview_stop_that_preview_py_refuses_refuses_the_close(tmp_path: Path) -> None:
    """Only "no preview for" means none runs. Any other failed --dry-run (another checkout's stack on the offset,
    docker not answering) keeps the tree: removing it would leave a running preview on a deleted folder."""
    main, tree, env = repo(tmp_path)
    merge_into_develop(main)
    (tmp_path / "preview-runs.refused").write_text("x")
    out = close(main, env)
    assert out.returncode != 0 and "also runs a stack" in out.stdout + out.stderr, out.stdout + out.stderr
    assert calls(tmp_path) == ["preview stop --branch fix/lane-thing --dry-run"]
    assert tree.is_dir() and "fix/lane-thing" in (main / ".git" / "lanes.tsv").read_text()
