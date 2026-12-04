"""scripts/push_gate.py and the pre-push hook's call to it: a branch is pushed only when its card has an approved plan
and an architecture review. cl is a fake program printing a canned card."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def repo_with_card(tmp_path: Path, story: dict | None, branch: str = "feat/x-thing") -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", f"branch.{branch}.card", "c-1"], check=True)
    (repo / ".githooks").mkdir()
    (repo / "scripts").mkdir()
    (repo / ".githooks/pre-push").write_text((ROOT / ".githooks/pre-push").read_text())
    (repo / "scripts/push_gate.py").write_text((ROOT / "scripts/push_gate.py").read_text())
    fake = tmp_path / "cl"
    fake.write_text("#!/bin/sh\n" + (f"echo '{json.dumps({'data': story})}'\n" if story is not None else "exit 1\n"))
    fake.chmod(0o755)
    return repo, {**os.environ, **GIT_ENV, "OPS_CL": str(fake)}


def run_gate(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", "scripts/push_gate.py", "feat/x-thing"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


APPROVED = {"plan": {"approvedBy": "agent-1"}, "events": [{"action": "review-approve"}]}


def test_an_unapproved_plan_refuses_the_push(tmp_path: Path) -> None:
    repo, env = repo_with_card(tmp_path, {"plan": {"approvedBy": None}, "events": [{"action": "review-approve"}]})
    done = run_gate(repo, env)
    assert done.returncode == 1 and "plan is not approved" in done.stderr, done.stderr


def test_a_plan_with_no_approving_architecture_review_refuses_the_push(tmp_path: Path) -> None:
    story = {"plan": {"approvedBy": "agent-1"}, "events": [{"action": "review-approve"}, {"action": "review-changes"}]}
    repo, env = repo_with_card(tmp_path, story)
    done = run_gate(repo, env)
    assert done.returncode == 1 and "architecture review" in done.stderr, done.stderr
    assert run_gate(*repo_with_card(tmp_path / "ok", APPROVED)).returncode == 0
    assert run_gate(*repo_with_card(tmp_path / "down", None)).returncode == 1  # cl unreachable fails closed


def test_the_hook_gates_a_feature_branch_and_lets_develop_through(tmp_path: Path) -> None:
    repo, env = repo_with_card(tmp_path, {"plan": {}, "events": []})
    sha = "1" * 40
    zero = "0" * 40

    def push(ref: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", ".githooks/pre-push"],
            cwd=repo,
            env=env,
            input=f"refs/heads/x {sha} {ref} {zero}\n",
            capture_output=True,
            text=True,
            check=False,
        )

    blocked = push("refs/heads/feat/x-thing")
    assert blocked.returncode == 1 and "push_gate" in blocked.stderr, blocked.stdout + blocked.stderr
    assert push("refs/heads/develop").returncode == 0


def test_a_plan_touching_no_shared_part_needs_no_owner_approval(tmp_path: Path) -> None:
    # cl records such a plan as claimable with the owner reviewing the result; a plan held for the owner is not.
    story = {"plan": {"gated": []}, "wait": None, "events": [{"action": "review-approve"}]}
    assert run_gate(*repo_with_card(tmp_path / "free", story)).returncode == 0
    held = {"plan": {"gated": ["deploy/x"]}, "wait": "plan", "events": [{"action": "review-approve"}]}
    assert run_gate(*repo_with_card(tmp_path / "held", held)).returncode == 1
