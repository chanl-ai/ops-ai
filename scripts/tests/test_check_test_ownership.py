"""Test ownership by failure mode: a commit mixing tests and product code passes; a test commit with no stated failure
modes passes; a test commit over its budget passes without a reason; a builder's own test edit reaches the queue; a
test commit whose author cannot be identified reaches the queue; a test agent's commit is refused by mistake."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check_test_ownership.py"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def repo_with_first_commit(tmp_path: Path, config: bool = True) -> Path:
    """`develop` holds the check's config with the first commit as its start: ship reads the config from the base."""
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    git(repo, "config", "user.email", "a@b.c")
    git(repo, "config", "user.name", "a")
    (repo / "README.md").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: first")
    if config:
        stage(repo, {"config/test-ownership.json": json.dumps({"start": git(repo, "rev-parse", "HEAD")})})
        git(repo, "commit", "-q", "-m", "chore: ownership config")
    return repo


def stage(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")


def commit_check(repo: Path, message: str) -> subprocess.CompletedProcess[str]:
    msg = repo / ".git" / "MSG"
    msg.write_text(message)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "commit", "--message", str(msg)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_commit_mixing_test_paths_and_product_paths_is_refused(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    stage(repo, {"services/x/tests/test_a.py": "def test_a():\n    pass\n", "services/x/src/a.py": "A = 1\n"})
    out = commit_check(repo, "feat(x): a\n\nfails-when: a is missing\n")
    assert out.returncode == 1 and "mixes test paths and product paths" in out.stderr


def test_a_test_commit_must_list_its_failure_modes_one_per_line(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    stage(repo, {"services/x/tests/test_a.py": "def test_a():\n    pass\n"})
    refused = commit_check(repo, "test(x): a\n\nWhy.\n")
    allowed = commit_check(
        repo,
        "test(x): a\n\nfails-when: a is missing\nfails-when: a is doubled\nfails-when: a is late\nfails-when: a leaks\n",  # noqa: E501
    )
    assert refused.returncode == 1 and "fails-when" in refused.stderr
    assert allowed.returncode == 0, allowed.stderr


def test_a_test_commit_over_its_budget_needs_a_budget_reason(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    stage(repo, {"services/x/tests/test_a.py": "".join(f"def test_{i}():\n    pass\n" for i in range(6))})
    refused = commit_check(repo, "test(x): a\n\nfails-when: one\n")
    allowed = commit_check(repo, "test(x): a\n\nfails-when: one\nbudget-reason: six modes, one each\n")
    assert refused.returncode == 1 and "budget-reason" in refused.stderr
    assert allowed.returncode == 0, allowed.stderr


def ship(
    repo: Path, log: list[dict[str, str]], tmp_path: Path, human: str = "nobody"
) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "push-log.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in log))
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "ship",
            "--base",
            "develop",
            "--head",
            "HEAD",
            "--log",
            str(path),
            "--human",
            human,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def branch_with_code_and_test(tmp_path: Path, config: bool = True) -> tuple[Path, str, str]:
    """A product commit, then a test commit that states its failure mode, on a base with (or without) the config."""
    repo = repo_with_first_commit(tmp_path, config)
    git(repo, "checkout", "-q", "-b", "chore/x")
    stage(repo, {"services/x/src/a.py": "A = 1\n"})
    git(repo, "commit", "-q", "-m", "feat(x): a")
    code = git(repo, "rev-parse", "HEAD")
    stage(repo, {"services/x/tests/test_a.py": "def test_a():\n    pass\n"})
    git(repo, "commit", "-q", "-m", "test(x): a", "-m", "fails-when: a is missing")
    return repo, code, git(repo, "rev-parse", "HEAD")


def test_a_test_commit_by_the_lane_builder_or_an_unidentified_author_is_refused_at_ship(tmp_path: Path) -> None:
    repo, code, test = branch_with_code_and_test(tmp_path)
    by_builder = ship(
        repo, [{"verb": "commit", "sha": code, "agent": "b1"}, {"verb": "commit", "sha": test, "agent": "b1"}], tmp_path
    )
    unidentified = ship(repo, [{"verb": "commit", "sha": code, "agent": "b1"}], tmp_path)
    assert by_builder.returncode == 1 and "b1" in by_builder.stdout
    assert unidentified.returncode == 1 and "no push-log entry" in unidentified.stdout


def test_a_test_commit_by_another_agent_is_accepted_at_ship(tmp_path: Path) -> None:
    repo, code, test = branch_with_code_and_test(tmp_path)
    out = ship(
        repo, [{"verb": "commit", "sha": code, "agent": "b1"}, {"verb": "commit", "sha": test, "agent": "t1"}], tmp_path
    )
    assert out.returncode == 0, out.stdout
