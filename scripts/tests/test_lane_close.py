"""scripts/lane-close.sh (`make lane-close BRANCH=<b>`): the builder's last step after its pull request merges. Trees
were never closed, so 35 sat beside the main checkout; a close that removed a tree holding unpushed or uncommitted work
would lose it, since only that folder held it."""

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


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], env=ENV, capture_output=True, text=True, check=True).stdout


def repo(tmp_path: Path, branch: str = "fix/lane-thing") -> tuple[Path, Path]:
    """A main checkout on develop, its origin, and a lane tree on `branch` with one pushed commit, in lanes.tsv."""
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
    return main, tree


def close(main: Path, branch: str = "fix/lane-thing") -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT), branch], cwd=main, env=ENV, capture_output=True, text=True, check=False)


def merge_into_develop(main: Path, branch: str = "fix/lane-thing") -> None:
    git(main, "fetch", "-q", "origin")
    git(main, "merge", "-q", "--ff-only", f"origin/{branch}")
    git(main, "push", "-q", "origin", "develop")
    git(main, "fetch", "-q", "origin")


def test_a_tree_with_an_untracked_or_changed_file_is_refused_and_kept(tmp_path: Path) -> None:
    main, tree = repo(tmp_path)
    merge_into_develop(main)
    (tree / "stray.txt").write_text("x")
    out = close(main)
    assert out.returncode != 0 and "stray.txt" in out.stdout + out.stderr, out.stdout + out.stderr
    assert tree.is_dir() and "fix/lane-thing" in (main / ".git" / "lanes.tsv").read_text()


def test_a_tree_with_a_commit_on_no_remote_is_refused_and_kept(tmp_path: Path) -> None:
    main, tree = repo(tmp_path)
    (tree / "g.txt").write_text("two\n")
    git(tree, "add", "g.txt")
    git(tree, "commit", "-q", "-m", "not pushed")
    out = close(main)
    assert out.returncode != 0 and "not pushed" in out.stdout + out.stderr, out.stdout + out.stderr
    assert tree.is_dir()


def test_a_tree_something_runs_in_is_refused_and_the_process_named(tmp_path: Path) -> None:
    main, tree = repo(tmp_path)
    merge_into_develop(main)
    # Its own session, as another agent's process is: running_in leaves out the command's own process group.
    proc = subprocess.Popen(["sleep", "60"], cwd=tree, start_new_session=True)
    try:
        out = close(main)
    finally:
        proc.kill()
        proc.wait()
    assert out.returncode != 0 and f"pid {proc.pid}" in out.stdout + out.stderr, out.stdout + out.stderr
    assert tree.is_dir()


def test_a_merged_clean_tree_is_removed_with_its_branch_and_lanes_row(tmp_path: Path) -> None:
    main, tree = repo(tmp_path)
    merge_into_develop(main)
    out = close(main)
    assert out.returncode == 0, out.stdout + out.stderr
    assert not tree.exists()
    assert "fix/lane-thing" not in git(main, "branch", "--list")
    assert (main / ".git" / "lanes.tsv").read_text() == "2026-12-20T00:00:00Z\tother\t/x\n"


def test_a_squash_merged_tree_whose_remote_branch_was_deleted_is_removed(tmp_path: Path) -> None:
    """GitHub's squash merge leaves the branch's commits on no remote once the branch is deleted; the content is in
    develop, so nothing is lost."""
    main, tree = repo(tmp_path)
    git(main, "fetch", "-q", "origin")
    git(main, "merge", "-q", "--squash", "origin/fix/lane-thing")
    git(main, "commit", "-q", "-m", "squashed")
    git(main, "push", "-q", "origin", "develop", ":fix/lane-thing")
    git(main, "fetch", "-q", "--prune", "origin")
    out = close(main)
    assert out.returncode == 0, out.stdout + out.stderr
    assert not tree.exists()
