"""The box half of `make qa-batch`, run against a throwaway repository with a real remote. The evidence branch must
never reach the remote (a push would start CI on it and could open a pull request), a pull request that conflicts
must leave the batch, and `down` must leave nothing behind."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import qa_batch  # noqa: E402

BOX = SCRIPTS / "qa-batch-box.sh"


def git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_the_evidence_branch_stays_in_the_box_and_a_conflict_leaves_the_batch(tmp_path: Path) -> None:
    remote, seed, box = tmp_path / "remote.git", tmp_path / "seed", tmp_path / "box"
    git(tmp_path, "init", "-q", "--bare", "-b", "develop", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(seed))
    (seed / "a.txt").write_text("base\n")
    git(seed, "add", "a.txt")
    git(seed, "commit", "-qm", "base")
    git(seed, "push", "-q", "origin", "HEAD:develop")
    heads = {}
    for n, (name, text) in {1: ("b.txt", "one\n"), 2: ("a.txt", "two\n"), 3: ("a.txt", "three\n")}.items():
        git(seed, "checkout", "-q", "-B", f"pr{n}", "origin/develop")
        (seed / name).write_text(text)
        git(seed, "add", name)
        git(seed, "commit", "-qm", f"pr {n}")
        git(seed, "push", "-q", "origin", f"HEAD:refs/pull/{n}/head")
        heads[n] = git(seed, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", str(remote), str(box))
    before = git(box, "ls-remote", "origin")
    env = {**os.environ, "QA_REPO": str(box), "QA_WT": str(tmp_path / "wt"), "QA_LOCK": str(tmp_path / "lock")}

    def run(*args: str) -> str:
        return subprocess.run(["bash", str(BOX), *args], env=env, check=True, capture_output=True, text=True).stdout

    out = run("up", "t1", f"1:{heads[1]}", f"2:{heads[2][:12]}", f"3:{heads[3]}")
    lines = out.splitlines()
    assert "merged 1" in lines and "merged 2" in lines and "conflict 3" in lines  # 3 touches the file 2 changed
    evidence = git(box, "rev-parse", "qa-batch/t1/evidence")
    assert (
        git(box, "rev-parse", f"{evidence}^2") and (box / "b.txt").exists() is False
    )  # a merge commit, never checked out in the box
    assert git(box, "ls-remote", "origin") == before  # nothing reached the remote
    assert subprocess.run(
        ["bash", str(BOX), "busy"], env=env, capture_output=True, text=True, check=False
    ).stdout.startswith("busy")

    run("down", "t1")
    assert git(box, "branch", "--list", "qa-batch/*") == ""
    assert not Path(tmp_path / "lock").exists()
    assert git(box, "ls-remote", "origin") == before

    with pytest.raises(SystemExit):  # the script's one command runner refuses a push as well
        qa_batch.sh("git", "push", "origin", "qa-batch/t/evidence")
