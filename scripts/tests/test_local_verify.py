"""scripts/local_verify.py and scripts/box_gate.py: a box run starts only for a sha with a local green, and a console
diff is green only when the layout walk ran at 390 wide; non-console source follows a red test commit."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import box_gate  # noqa: E402
import local_verify  # noqa: E402

A = "a" * 40
B = "b" * 40


def test_a_console_diff_without_the_390_walk_records_nothing() -> None:
    assert "390" in local_verify.finish_problem(True, [1440], [])
    assert local_verify.finish_problem(True, [1440, 390], []) == ""
    assert local_verify.finish_problem(False, [], []) == ""


def test_source_before_a_red_test_commit_is_refused() -> None:
    fix_first = [
        ("c1" * 20, ["services/x/src/app.py"], "fix: thing"),
        ("c2" * 20, ["services/x/tests/test_a.py"], "Red: 1 failed"),
    ]
    assert "write the failing test first" in local_verify.test_first_problem(fix_first)
    test_first = list(reversed(fix_first))
    assert local_verify.test_first_problem(test_first) == ""


def test_a_green_for_an_older_sha_does_not_cover_a_new_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": "/usr/bin:/bin",
    }
    for n in ("one", "two"):
        (repo / "f").write_text(n)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", n], check=True, env=env)
    first, second = subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--reverse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.split()
    green = repo / ".git" / "local-green"
    green.mkdir()
    (green / first).write_text("{}")

    def gate(sha: str) -> int:
        cmd = [sys.executable, str(ROOT / "scripts/local_verify.py"), "check", sha]
        return subprocess.run(cmd, cwd=repo, env=env, check=False).returncode

    assert gate(first) == 0 and gate(second) == 1


def test_only_the_orchestrators_note_raises_the_box_run_limit() -> None:
    story = {
        "events": [
            {"action": "comment", "actor": "agent-builder", "note": "box-runs: 9"},
            {"action": "comment", "actor": "agent-orch", "note": "box-runs: 3"},
        ]
    }
    assert box_gate.limit_from(story, {"agent-orch"}) == 3
    assert box_gate.limit_from(story, set()) == 2


def repo_with_branches(path: Path, *names: str) -> Path:
    """A repository with one commit and a branch of each name, none of them with a recorded local green."""
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), *ident, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    for name in names:
        subprocess.run(["git", "-C", str(path), "branch", name], check=True)
    return path


def test_hotfix_and_dependabot_branches_pass_the_box_gate_with_no_green_but_a_lookalike_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main() is what scripts/sprite-lane.sh runs before it takes the box. hotfix/* and dependabot/* need no local green
    and no card (decided 2026-12-11); a name that only contains one of those prefixes is gated like any lane branch."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    exempt = ("hotfix/x", "dependabot/x")
    lookalikes = ("feat/hotfix-x", "feat/hotfix/x", "hotfixes/x", "dependabot-x", "feat/dependabot/x")
    monkeypatch.chdir(repo_with_branches(tmp_path / "repo", *exempt, *lookalikes))
    assert {b: box_gate.main(["box_gate.py", b]) for b in exempt} == dict.fromkeys(exempt, 0)
    assert {b: box_gate.main(["box_gate.py", b]) for b in lookalikes} == dict.fromkeys(lookalikes, 1)
