"""The ci-local line in walks.log (scripts/walk_log.py, make ci-local, make queue): a PR head is queued only after a
full local CI run of that exact commit passed. One test per way the gate can fail to hold."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=GIT_ENV)
    return done.stdout.strip()


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", str(repo))
    (repo / "app.txt").write_text("1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    return repo, git(repo, "rev-parse", "HEAD")


def walk_log(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(ROOT / "scripts/walk_log.py"), *args, "--tree", str(repo)],
        capture_output=True,
        text=True,
        check=False,
    )


def lines(repo: Path) -> list[str]:
    log = repo / ".git/walks.log"
    return log.read_text().splitlines() if log.exists() else []


def test_a_head_with_no_ci_local_pass_is_refused_and_a_pass_of_another_commit_does_not_help(tmp_path: Path) -> None:
    repo, sha = make_repo(tmp_path)
    out = walk_log(repo, "ci-has", "--sha", sha)
    assert out.returncode == 1 and sha[:9] in out.stdout and "make ci-local" in out.stdout, out.stdout
    (repo / "b.txt").write_text("2\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "two")
    assert walk_log(repo, "ci-log", "--sha", "HEAD", "--rc", "0").returncode == 0
    assert walk_log(repo, "ci-has", "--sha", "HEAD").returncode == 0
    assert walk_log(repo, "ci-has", "--sha", sha).returncode == 1


def test_a_red_run_writes_fail_and_the_latest_line_of_a_commit_decides(tmp_path: Path) -> None:
    repo, sha = make_repo(tmp_path)
    walk_log(repo, "ci-log", "--sha", sha, "--rc", "0")
    walk_log(repo, "ci-log", "--sha", sha, "--rc", "1")
    assert lines(repo) == [f"ci-local {sha[:9]} pass", f"ci-local {sha[:9]} fail"]
    assert walk_log(repo, "ci-has", "--sha", sha).returncode == 1


def test_a_partial_run_or_a_dirty_tree_writes_nothing(tmp_path: Path) -> None:
    repo, sha = make_repo(tmp_path)
    out = walk_log(repo, "ci-log", "--sha", sha, "--rc", "0", "--partial")
    assert out.returncode == 0 and "not logged" in out.stdout and lines(repo) == []
    (repo / "app.txt").write_text("changed\n")
    out = walk_log(repo, "ci-log", "--sha", sha, "--rc", "0")
    assert out.returncode == 0 and "not logged" in out.stdout and lines(repo) == []


def test_make_queue_checks_the_ci_local_line_before_it_asks_github() -> None:
    plan = subprocess.run(
        ["make", "-n", "queue", "PR=1", "SHA=abcdef1"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout
    assert plan.index("walk_log.py ci-has") < plan.index("pr_status.py queue"), plan
    plan = subprocess.run(["make", "-n", "ci-local"], cwd=ROOT, capture_output=True, text=True, check=False).stdout
    assert "walk_log.py ci-log" in plan, plan
