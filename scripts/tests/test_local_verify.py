"""scripts/local_verify.py and scripts/box_gate.py: a box run starts only for a sha with a local green, and a console
diff is green only when the layout walk ran at 390 wide; non-console source follows a red test commit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import box_gate  # noqa: E402
import local_verify  # noqa: E402
import pr_flow  # noqa: E402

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


def qa(number: int, verdict: str, sha: str, login: str = "owner") -> dict:
    """A pull request comment as `make qa-batch` writes it (scripts/qa_batch.py pass_comment), as gh prints it."""
    return {"body": f"qa #{number} {verdict} @{sha[:9]} (qa batch on develop {'d' * 9})", "author": {"login": login}}


def box_gate_with_comments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, comments) -> int:
    """box_gate.main for a lane branch that has a card, no local green and a pull request holding comments(head sha)."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = repo_with_branches(tmp_path / "repo", "feat/x-thing")
    subprocess.run(["git", "-C", str(repo), "config", "branch.feat/x-thing.card", "c-1"], check=True)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "feat/x-thing"], capture_output=True, text=True, check=True
    ).stdout.strip()
    # The box runs origin's tip, so the green must be of the commit origin holds.
    subprocess.run(["git", "-C", str(repo), "update-ref", "refs/remotes/origin/feat/x-thing", head], check=True)
    pulls = json.dumps([{"number": 7, "comments": comments(head)}])
    for name, reply in (("gh", pulls), ("cl", json.dumps({"data": {"events": []}}))):
        (tmp_path / name).write_text(f"#!/bin/sh\necho '{reply}'\n")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PUSH_GATE_TEST", "1")
    monkeypatch.setenv("OPS_GH", str(tmp_path / "gh"))
    monkeypatch.setenv("OPS_CL", str(tmp_path / "cl"))
    monkeypatch.setattr(pr_flow, "permission_of", lambda who: "admin" if who == "owner" else "read")
    monkeypatch.chdir(repo)
    return box_gate.main(["box_gate.py", "feat/x-thing"])


def test_a_box_runs_green_for_the_exact_commit_opens_the_box_like_a_local_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # make local-verify cannot run on the Mac (no uv, no stack), so the green a box run left on the pull request counts.
    assert box_gate_with_comments(tmp_path, monkeypatch, lambda head: [qa(7, "PASS", head)]) == 0


def test_a_green_for_another_commit_a_red_or_a_stranger_keeps_the_box_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = {
        "another-commit": lambda head: [qa(7, "PASS", "c" * 40)],
        "another-pull-request": lambda head: [qa(9, "PASS", head)],
        "red": lambda head: [qa(7, "FAIL", head)],
        "red-after-green": lambda head: [qa(7, "PASS", head), qa(7, "FAIL", head)],
        "stranger": lambda head: [qa(7, "PASS", head, login="stranger")],
        "none": lambda head: [],
    }
    got = {name: box_gate_with_comments(tmp_path / name, monkeypatch, make) for name, make in cases.items()}
    assert got == dict.fromkeys(cases, 1)


def lane_branch_with_card(tmp_path: Path) -> tuple[Path, str]:
    """A repository with the branch feat/x-thing linked to a card, and that branch's head sha."""
    repo = repo_with_branches(tmp_path / "repo", "feat/x-thing")
    subprocess.run(["git", "-C", str(repo), "config", "branch.feat/x-thing.card", "c-1"], check=True)
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "feat/x-thing"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return repo, head


@pytest.mark.parametrize("hang", ["pr", "api"])
def test_a_gh_that_hangs_ends_in_a_refusal_not_a_wait_for_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], hang: str
) -> None:
    """`pr` hangs the pull request lookup (box_green); `api` hangs the write-access lookup (pr_flow.permission_of),
    which runs because the pull request carries a box PASS from someone."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    repo, head = lane_branch_with_card(tmp_path)
    pulls = json.dumps([{"number": 7, "comments": [qa(7, "PASS", head)]}])
    # `exec` replaces the shell, so the kill that ends a timed-out call also closes the pipes it reads.
    stub = '#!/bin/sh\ncase "$1" in\n  pr) {} ;;\n  api) {} ;;\n  *) exit 1 ;;\nesac\n'
    answer = {"pr": f"echo '{pulls}'", "api": "echo admin"}
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/gh").write_text(
        stub.format(*("exec sleep 600" if hang == k else answer[k] for k in ("pr", "api")))
    )
    (tmp_path / "bin/gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("PUSH_GATE_TEST", raising=False)
    # A gh that never answers would hold this test for as long as the code under test waits. Each wait is cut to 2 s
    # here, and the limits the code asked for are kept: a call with none (None) is one that waits for ever.
    asked: list[float | None] = []
    real_run = subprocess.run

    def run(cmd: list[str], *args: object, **kwargs: float | None) -> subprocess.CompletedProcess[str]:
        if Path(cmd[0]).name == "gh":
            asked.append(kwargs.get("timeout"))
            kwargs["timeout"] = min(kwargs.get("timeout") or 2, 2)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.chdir(repo)
    assert box_gate.main(["box_gate.py", "feat/x-thing"]) == 1
    assert asked and None not in asked
    err = capsys.readouterr().err
    assert err.startswith("box_gate:") and "Traceback" not in err, err


def test_a_missing_gh_is_a_one_line_refusal_not_a_traceback(tmp_path: Path) -> None:
    repo, _ = lane_branch_with_card(tmp_path)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "GITHUB_REPOSITORY": "o/r"}  # no gh on this PATH
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/box_gate.py"), "feat/x-thing"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    lines = done.stderr.strip().splitlines()
    assert done.returncode == 1 and len(lines) == 1 and lines[0].startswith("box_gate:"), done.stderr


def test_a_missing_gh_gives_no_write_access_instead_of_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    # pr_flow.permission_of is also what the merge queue and `make queue` ask; a caller reads "" as no access.
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    assert pr_flow.permission_of("owner") == ""
