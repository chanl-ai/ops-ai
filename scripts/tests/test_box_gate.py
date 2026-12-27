"""scripts/box_gate.py: a box run for a branch needs a green for the exact commit that needs no uv: GitHub's `ci-ok`
check run, or a full `make ci-local` pass in walks.log. Nothing else opens the box."""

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
import pr_flow  # noqa: E402

BRANCH = "feat/x-thing"
EARLY, LATE = "2026-12-13T10:00:00Z", "2026-12-13T11:00:00Z"


@pytest.fixture(autouse=True)
def no_hook_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # A commit hook exports GIT_DIR and GIT_INDEX_FILE; the throwaway repositories below must not inherit them.
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)


def git(repo: Path, *args: str) -> str:
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(repo), *ident, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def lane(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    """A repository (the working directory) with feat/x-thing linked to a card, two commits deep, pushed to origin, with
    no green."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "commit", "-q", "--allow-empty", "-m", "slice")
    git(repo, "branch", BRANCH)
    git(repo, "update-ref", f"refs/remotes/origin/{BRANCH}", BRANCH)
    git(repo, "config", f"branch.{BRANCH}.card", "c-1")
    monkeypatch.chdir(repo)
    return repo, git(repo, "rev-parse", BRANCH)


def stand_ins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    check_runs: dict[str, list[dict]] | None = None,
    others: list[dict] | None = None,
    pulls: list[dict] | None = None,
) -> None:
    """gh answers the `ci-ok` check-runs lookup for each commit in check_runs, for every other commit with `others`
    (an error without it), and `pr list` with `pulls`; it writes each call it gets to tmp_path/asked. cl reads a card
    with no comments."""

    def reply(runs: list[dict]) -> str:
        return f"echo '{json.dumps({'check_runs': runs})}' ;;\n"

    cases = "".join(f"  *commits/{sha}/check-runs*) {reply(runs)}" for sha, runs in (check_runs or {}).items())
    cases += f"  \"pr list\"*) echo '{json.dumps(pulls)}' ;;\n" if pulls is not None else ""
    cases += f"  *commits/*/check-runs*) {reply(others)}" if others is not None else ""
    stubs = {
        "gh": f'#!/bin/sh\necho "$*" >>"{tmp_path}/asked"\ncase "$*" in\n{cases}  *) exit 1 ;;\nesac\n',
        "cl": '#!/bin/sh\necho \'{"data": {"events": []}}\'\n',
    }
    for name, text in stubs.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PUSH_GATE_TEST", "1")
    monkeypatch.setenv("OPS_GH", str(tmp_path / "gh"))
    monkeypatch.setenv("OPS_CL", str(tmp_path / "cl"))


def asked(tmp_path: Path) -> list[str]:
    path = tmp_path / "asked"
    return path.read_text().splitlines() if path.exists() else []


def ci_ok(conclusion: str | None, started: str = EARLY, name: str = "ci-ok") -> dict:
    """A check run as GitHub's check-runs API lists it; no conclusion is a run that has not finished."""
    state = {"status": "completed" if conclusion else "in_progress", "conclusion": conclusion}
    return {"name": name, "started_at": started, **state}


def logged(repo: Path, text: str) -> dict:
    """Writes walks.log (what `make ci-local` appends to); GitHub holds no ci-ok run."""
    (repo / ".git" / "walks.log").write_text(text)
    return {}


def box_pass(head: str) -> list[dict]:
    """The pull request a box run left its `qa #N PASS @sha` comment on (scripts/qa_batch.py), from the owner."""
    body = f"qa #7 PASS @{head[:9]} (qa batch on develop ddddddddd)"
    return [{"number": 7, "comments": [{"body": body, "author": {"login": "owner"}}]}]


def gate() -> int:
    return box_gate.main(["box_gate.py", BRANCH])


def test_a_green_ci_ok_run_of_the_exact_commit_opens_the_box_and_gh_is_asked_about_that_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch, {head: [ci_ok("success")]})
    assert gate() == 0
    assert capsys.readouterr().out.strip() == "2"
    assert len(asked(tmp_path)) == 1 and f"commits/{head}/check-runs" in asked(tmp_path)[0], asked(tmp_path)


def test_a_logged_ci_local_pass_of_the_commit_opens_the_box_with_no_gh_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch)
    logged(repo, f"ci-local {head[:9]} pass\n")
    assert gate() == 0
    assert asked(tmp_path) == []


def test_the_newest_ci_ok_run_decides_whatever_order_gh_lists_the_runs_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = {}
    for name, runs in {
        "newest red listed first": [ci_ok("failure", LATE), ci_ok("success", EARLY)],
        "newest green listed first": [ci_ok("success", LATE), ci_ok("failure", EARLY)],
    }.items():
        _, head = lane(tmp_path / name.replace(" ", "-"), monkeypatch)
        stand_ins(tmp_path / name.replace(" ", "-"), monkeypatch, {head: runs})
        got[name] = gate()
    assert got == {"newest red listed first": 1, "newest green listed first": 0}


def test_no_other_record_opens_the_box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each case is a commit that has a record of some kind, and none of them is a green for this commit."""
    monkeypatch.setattr(pr_flow, "permission_of", lambda who: "admin")
    cases: dict[str, Callable[[Path, str], dict]] = {
        "ci-ok failed": lambda r, h: {"check_runs": {h: [ci_ok("failure")]}},
        "ci-ok still running": lambda r, h: {"check_runs": {h: [ci_ok(None)]}},
        "ci-ok green, then a rerun red": lambda r, h: {
            "check_runs": {h: [ci_ok("success", EARLY), ci_ok("failure", LATE)]}
        },
        "a newer green lint run beside a red ci-ok": lambda r, h: {
            "check_runs": {h: [ci_ok("failure", EARLY), ci_ok("success", LATE, name="lint")]}
        },
        "ci-ok of every other commit green": lambda r, h: {"check_runs": {h: []}, "others": [ci_ok("success")]},
        "no ci-ok run": lambda r, h: {"check_runs": {h: []}},
        "ci-local pass, then a fail": lambda r, h: logged(r, f"ci-local {h[:9]} pass\nci-local {h[:9]} fail\n"),
        "ci-local pass of another commit": lambda r, h: logged(r, "ci-local ccccccccc pass\n"),
        "a box run's qa PASS comment from a writer": lambda r, h: {"pulls": box_pass(h)},
    }
    got = {}
    for name, plant in cases.items():
        repo, head = lane(tmp_path / name.replace(" ", "-"), monkeypatch)
        stand_ins(repo.parent, monkeypatch, **plant(repo, head))
        got[name] = gate()
    assert got == dict.fromkeys(cases, 1)


def test_a_green_commit_that_is_on_no_remote_branch_is_refused_before_a_run_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The box fetches the commit from origin: one that only this clone holds would fail there, after the run was
    counted. origin/feat/x-thing is one commit behind the green tip here; once it holds the tip, the box opens."""
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch)
    logged(repo, f"ci-local {head[:9]} pass\n")
    git(repo, "update-ref", f"refs/remotes/origin/{BRANCH}", f"{head}~1")
    assert gate() == 1
    shown = capsys.readouterr()
    assert shown.out == "" and f"{BRANCH}@{head[:9]}" in shown.err and "remote branch" in shown.err, shown
    git(repo, "update-ref", f"refs/remotes/origin/{BRANCH}", head)
    assert gate() == 0


def test_the_refusal_is_one_line_that_names_both_ways_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch, {head: []})
    assert gate() == 1
    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith(f"box_gate: no green for {BRANCH}@{head[:9]}"), lines
    assert "ci-ok" in lines[0] and "ci-local" in lines[0], lines
    assert "local-verify" not in lines[0] and "qa #" not in lines[0], lines


def test_a_gh_that_never_answers_ends_in_a_refusal_not_a_wait_for_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, head = lane(tmp_path, monkeypatch)
    # `exec` replaces the shell, so the kill that ends a timed-out call also closes the pipes it reads.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/gh").write_text("#!/bin/sh\nexec sleep 600\n")
    (tmp_path / "bin/gh").chmod(0o755)
    # A card that reads fine, so a gate that took the hang for a green would go on and open the box (print 2, exit 0).
    (tmp_path / "bin/cl").write_text('#!/bin/sh\necho \'{"data": {"events": []}}\'\n')
    (tmp_path / "bin/cl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("PUSH_GATE_TEST", raising=False)
    # Each wait is cut to 2 s here, and the limits the code asked for are kept: a call with none (None) waits for ever.
    waits: list[float | None] = []
    real_run = subprocess.run

    def run(cmd: list[str], *args: object, **kwargs: float | None) -> subprocess.CompletedProcess[str]:
        if Path(cmd[0]).name == "gh":
            waits.append(kwargs.get("timeout"))
            kwargs["timeout"] = min(kwargs.get("timeout") or 2, 2)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert gate() == 1
    assert waits and None not in waits, (head, waits)
    err = capsys.readouterr().err
    assert err.startswith(f"box_gate: no green for {BRANCH}@{head[:9]}") and "Traceback" not in err, err


ORCHESTRATOR_SEAT = "agent-fece22b7-ffba-4bfb-ac34-e5980692c009"


def a_card_with_box_runs_note_from(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    writer: str,
    shown_as: str,
    text: str = "box-runs: 4. Decided 2026-12-19: a fair second try.",
) -> None:
    """A lane with a green commit whose card holds `text` (`box-runs: 4`), written by the agent with id `writer`; the
    board lists that agent as `shown_as` and the owner. cl answers `board` and `story read` from two files."""
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch)
    logged(repo, f"ci-local {head[:9]} pass\n")
    note = {"action": "comment", "actor": writer, "note": text}
    board = {"agents": [{"id": writer, "name": shown_as}], "members": [{"id": "p-1", "role": "owner"}]}
    (tmp_path / "board.json").write_text(json.dumps({"data": board}))
    (tmp_path / "story.json").write_text(json.dumps({"data": {"events": [note]}}))
    (tmp_path / "cl").write_text(
        f'#!/bin/sh\ncase "$*" in *board*) cat "{tmp_path}/board.json" ;; *) cat "{tmp_path}/story.json" ;; esac\n'
    )


def test_a_box_runs_note_from_the_orchestrator_seat_raises_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The seat is matched by its agent id, whatever name the board shows for it (decided 2026-12-18), and its note
    raises the limit only when it records a dated decision (decided 2026-12-19); the same note undated raises none."""
    a_card_with_box_runs_note_from(tmp_path, monkeypatch, ORCHESTRATOR_SEAT, "design-reviewer-x")
    assert gate() == 0
    assert capsys.readouterr().out.strip() == "4"
    (tmp_path / "story.json").write_text(
        json.dumps({"data": {"events": [{"action": "comment", "actor": ORCHESTRATOR_SEAT, "note": "box-runs: 4."}]}})
    )
    assert gate() == 0
    shown = capsys.readouterr()
    assert shown.out.strip() == "2", shown
    assert "Decided YYYY-MM-DD" in shown.err, shown.err


def test_a_note_from_an_agent_that_only_shares_a_raisers_name_is_ignored_and_names_who_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """cl lets two agents carry one name, so a builder who is called housekeeper raises nothing. stderr names the seats
    and the owner, so the next run's refusal can."""
    a_card_with_box_runs_note_from(tmp_path, monkeypatch, "agent-someone-else", "housekeeper (abc123)")
    assert gate() == 0
    shown = capsys.readouterr()
    assert shown.out.strip() == "2", shown
    assert ORCHESTRATOR_SEAT in shown.err and "housekeeper" in shown.err and "owner" in shown.err, shown.err


def test_a_branch_with_no_card_gets_the_default_limit_and_a_warning_but_still_needs_its_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """cl is a helper, never a blocker: no card link means no `box-runs:` note to read, so the default limit applies.
    The green for the exact commit is the real gate and stays."""
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch)
    git(repo, "config", "--unset", f"branch.{BRANCH}.card")
    assert gate() == 1  # no green yet
    assert "box_gate: no green" in capsys.readouterr().err
    logged(repo, f"ci-local {head[:9]} pass\n")
    assert gate() == 0
    shown = capsys.readouterr()
    assert shown.out.strip() == "2", shown
    assert shown.err.startswith("warning: box_gate:") and "no card link" in shown.err, shown.err


def test_a_cl_that_answers_something_unreadable_gets_the_default_limit_and_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bytes that are not UTF-8, and a card whose events are not objects, each raised out of the gate and refused."""
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch)
    logged(repo, f"ci-local {head[:9]} pass\n")
    answers = {"bytes": "printf '\\377\\376'", "shape": 'echo \'{"data": {"events": ["not an event"]}}\''}
    for name, answer in answers.items():
        (tmp_path / "cl").write_text(f"#!/bin/sh\n{answer}\n")
        assert gate() == 0, name
        shown = capsys.readouterr()
        assert shown.out.strip() == "2" and shown.err.startswith("warning: box_gate:"), (name, shown)


def test_a_cl_that_cannot_be_read_gets_the_default_limit_and_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, head = lane(tmp_path, monkeypatch)
    stand_ins(tmp_path, monkeypatch)
    logged(repo, f"ci-local {head[:9]} pass\n")
    (tmp_path / "cl").write_text("#!/bin/sh\nexit 1\n")
    assert gate() == 0
    shown = capsys.readouterr()
    assert shown.out.strip() == "2", shown
    assert shown.err.startswith("warning: box_gate:") and "cl failed" in shown.err, shown.err
