"""make lane-review and lane-review-status, by failure mode, in a throwaway repository with a bare origin and a fake
reviewer behind LANE_REVIEW_CMD; no model is called."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRANCH = "feat/x"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def fake_reviewer(path: Path, verdict: str) -> str:
    path.write_text(
        f"#!/bin/sh\ncat >/dev/null\necho 'a.txt:1 a probe finding (nit)'\necho {verdict}\n", encoding="utf-8"
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def make_repo(tmp_path: Path) -> Path:
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", "-b", "develop", str(repo))
    for key, value in (("user.name", "t"), ("user.email", "t@example.test"), ("commit.gpgsign", "false")):
        git(repo, "config", key, value)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "develop")
    git(repo, "switch", "-q", "-c", BRANCH)
    (repo / "a.txt").write_text("a\nb\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "change")
    (repo / "Makefile").write_text("include make/agents.mk\n", encoding="utf-8")
    (repo / "make").mkdir()
    shutil.copy2(ROOT / "make" / "agents.mk", repo / "make" / "agents.mk")
    (repo / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "lane_review.py", repo / "scripts" / "lane_review.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "tooling")
    return repo


def run(repo: Path, target: str, reviewer: str = "", **env: str) -> subprocess.CompletedProcess[str]:
    full = {k: v for k, v in os.environ.items() if k not in ("DRY", "MAKEFLAGS", "MFLAGS", "MAKELEVEL")}
    if reviewer:
        full["LANE_REVIEW_CMD"] = reviewer
    full.update(env)
    return subprocess.run(["make", "-s", target], cwd=repo, env=full, capture_output=True, text=True, check=False)


def script(repo: Path, reviewer: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "LANE_REVIEW_CMD": str(reviewer)}
    argv = ["python3", "scripts/lane_review.py", "review"]
    return subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, check=False)


def records(repo: Path) -> list[str]:
    folder = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "lane-review"
    return sorted(p.name for p in folder.glob("*") if p.is_file() and len(p.name) == 40)


def test_a_dirty_tree_is_refused(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    done = run(repo, "lane-review", fake_reviewer(tmp_path / "r.sh", "PASS"))
    assert done.returncode != 0 and "dirty" in (done.stdout + done.stderr).lower(), done.stdout + done.stderr
    assert records(repo) == []


def test_changes_writes_no_record_and_exits_1(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    done = run(repo, "lane-review", fake_reviewer(tmp_path / "r.sh", "CHANGES"))
    assert "a probe finding" in done.stdout
    assert records(repo) == []
    assert script(repo, tmp_path / "r.sh").returncode == 1


def test_pass_writes_a_record_at_head_and_a_new_commit_makes_status_refuse(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    assert run(repo, "lane-review", fake_reviewer(tmp_path / "r.sh", "PASS")).returncode == 0
    assert records(repo) == [head]
    ok = run(repo, "lane-review-status", DRY="1")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    (repo / "a.txt").write_text("a\nc\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "later")
    stale = run(repo, "lane-review-status", DRY="1")
    assert stale.returncode != 0 and "no PASS record" in stale.stderr and "statuses" not in stale.stdout, stale.stderr


def test_the_third_round_without_a_pass_exits_2(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    fake_reviewer(tmp_path / "r.sh", "CHANGES")
    codes = [script(repo, tmp_path / "r.sh") for _ in range(3)]
    assert [c.returncode for c in codes] == [1, 1, 2]
    assert "two review rounds used; hand the card back" in codes[2].stderr + codes[2].stdout


def test_dry_status_prints_the_call_with_context_review_and_the_head_sha(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    assert (
        run(repo, "lane-review", fake_reviewer(tmp_path / "r.sh", "PASS"), LANE_REVIEW_MODEL="sonnet").returncode == 0
    )
    done = run(repo, "lane-review-status", DRY="1")
    out = done.stdout
    assert done.returncode == 0 and "context=review" in out and f"statuses/{head}" in out and "state=success" in out, (
        out
    )


def test_a_record_that_names_another_sha_is_refused(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    assert run(repo, "lane-review", fake_reviewer(tmp_path / "r.sh", "PASS")).returncode == 0
    record = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "lane-review" / head
    record.write_text(record.read_text(encoding="utf-8").replace(head, "0" * 40), encoding="utf-8")
    done = run(repo, "lane-review-status", DRY="1")
    assert done.returncode != 0 and "not a PASS" in done.stderr and "statuses" not in done.stdout, done.stderr
