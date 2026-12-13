"""scripts/box_gate.py: a box run for a branch needs a green for the exact commit that needs no uv: GitHub's `ci-ok`
check run, or a full `make ci-local` pass in walks.log. The box runs origin's tip, so that tip must be the commit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import box_gate  # noqa: E402

BRANCH = "feat/x-thing"
ORIGIN_REF = f"refs/remotes/origin/{BRANCH}"


@pytest.fixture(autouse=True)
def no_hook_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # A commit hook exports GIT_DIR and GIT_INDEX_FILE; the throwaway repositories below must not inherit them.
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)


def git(repo: Path, *args: str) -> str:
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(repo), *ident, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def lane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str = "tip") -> tuple[Path, str]:
    """A repository (the working directory) with feat/x-thing linked to a card, two commits deep and no green anywhere.
    `origin` says where origin/feat/x-thing is: the branch tip, the commit before it, or nowhere (never pushed)."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "commit", "-q", "--allow-empty", "-m", "slice")
    git(repo, "branch", BRANCH)
    git(repo, "config", f"branch.{BRANCH}.card", "c-1")
    head = git(repo, "rev-parse", BRANCH)
    if origin != "none":
        git(repo, "update-ref", ORIGIN_REF, head if origin == "tip" else git(repo, "rev-parse", f"{BRANCH}~1"))
    monkeypatch.chdir(repo)
    return repo, head


def stand_ins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check_runs: dict[str, list[dict]]) -> None:
    """gh answers the `ci-ok` check-runs lookup for the commits named in check_runs and fails every other call; cl
    reads a card with no comments."""
    answers = "".join(
        f"  *commits/{sha}/check-runs*) echo '{json.dumps({'check_runs': runs})}' ;;\n"
        for sha, runs in check_runs.items()
    )
    stubs = {
        "gh": f'#!/bin/sh\ncase "$*" in\n{answers}  *) exit 1 ;;\nesac\n',
        "cl": '#!/bin/sh\necho \'{"data": {"events": []}}\'\n',
    }
    for name, text in stubs.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PUSH_GATE_TEST", "1")
    monkeypatch.setenv("OPS_GH", str(tmp_path / "gh"))
    monkeypatch.setenv("OPS_CL", str(tmp_path / "cl"))


def ci_ok(conclusion: str | None, started: str = "2026-12-13T10:00:00Z") -> dict:
    """A `ci-ok` check run as GitHub's check-runs API lists it; no conclusion is a run that has not finished."""
    return {
        "name": "ci-ok",
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "started_at": started,
    }


def logged(repo: Path, text: str) -> dict[str, list[dict]]:
    """Writes walks.log (what `make ci-local` appends to) and says GitHub holds no ci-ok run."""
    (repo / ".git" / "walks.log").write_text(text)
    return {}


def gate() -> int:
    return box_gate.main(["box_gate.py", BRANCH])


def test_a_green_ci_ok_run_of_the_exact_commit_opens_the_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch, {head: [ci_ok("success")]})
    assert gate() == 0
    assert capsys.readouterr().out.strip() == "2"


def test_a_logged_ci_local_pass_of_the_commit_opens_the_box_with_no_gh_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch, logged(repo, f"ci-local {head[:9]} pass\n"))
    assert gate() == 0


def test_no_other_record_opens_the_box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each case is a commit that has a record of some kind, and none of them is a green for this commit."""

    def local_verify_record(repo: Path, head: str) -> dict[str, list[dict]]:
        (repo / ".git" / "local-green").mkdir()
        (repo / ".git" / "local-green" / head).write_text("{}")
        return {}

    cases: dict[str, Callable[[Path, str], dict[str, list[dict]]]] = {
        "ci-ok failed": lambda r, h: {h: [ci_ok("failure")]},
        "ci-ok still running": lambda r, h: {h: [ci_ok(None)]},
        "ci-ok green, then a rerun red": lambda r, h: {
            h: [ci_ok("success", "2026-12-13T10:00:00Z"), ci_ok("failure", "2026-12-13T11:00:00Z")]
        },
        "ci-ok of another commit": lambda r, h: {"c" * 40: [ci_ok("success")]},
        "no ci-ok run": lambda r, h: {h: []},
        "ci-local pass, then a fail": lambda r, h: logged(r, f"ci-local {h[:9]} pass\nci-local {h[:9]} fail\n"),
        "ci-local pass of another commit": lambda r, h: logged(r, "ci-local ccccccccc pass\n"),
        "a make local-verify record": local_verify_record,
    }
    got = {}
    for name, plant in cases.items():
        repo, head = lane(tmp_path / name.replace(" ", "-"), monkeypatch)
        stand_ins(repo.parent, monkeypatch, plant(repo, head))
        got[name] = gate()
    assert got == dict.fromkeys(cases, 1)


def test_the_refusal_is_one_line_that_names_both_ways_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch, {head: []})
    assert gate() == 1
    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith(f"box_gate: no green for {BRANCH}@{head[:9]}"), lines
    assert "ci-ok" in lines[0] and "ci-local" in lines[0] and "local-verify" not in lines[0], lines


@pytest.mark.parametrize("origin", ["none", "behind"])
def test_a_green_commit_that_is_not_origins_tip_is_refused_because_the_box_runs_origins_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], origin: str
) -> None:
    """Never pushed, or pushed and then committed on: the box would fetch another commit than the one that is green."""
    repo, head = lane(tmp_path, monkeypatch, origin)
    stand_ins(tmp_path, monkeypatch, {head: [ci_ok("success")]})
    logged(repo, f"ci-local {head[:9]} pass\n")
    assert gate() == 1
    err = capsys.readouterr().err.strip()
    assert err.startswith("box_gate:") and f"origin/{BRANCH}" in err and "\n" not in err, err
