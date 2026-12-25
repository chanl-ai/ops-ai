"""The full run of develop goes by the clock (scripts/ci_clock.py), by failure mode: every merge still pays a full run;
a red or old full run is not followed by another; a run that planned nothing counts as a full one, turns ci-ok green or
reaches staging; a red one does not say which merges it holds or which jobs failed; the command that keeps the clock
while nothing merges starts a run that is not due, or two."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_ci_plan import plan

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ci_clock  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def api(*runs: tuple[int, int, dict[str, str]], tip: int = 0, going: int = 0, rerun: int = 0, tries: int = 1):
    """The Actions API reads the clock makes, for develop push runs given as (id, minutes ago, job conclusions). The tip
    of develop is run `tip`'s commit; run `going` is not finished; run `rerun` was re-run just now; all are on attempt
    `tries`."""

    def read(path: str) -> dict[str, Any]:
        if path.endswith("/commits/develop"):
            return {"sha": f"sha{tip}"}
        if "/jobs" in path:
            run = int(path.split("actions/runs/")[1].split("/", maxsplit=1)[0])
            jobs = next(jobs for i, _, jobs in runs if i == run)
            return {"jobs": [{"name": n, "conclusion": c or None} for n, c in jobs.items()]}
        assert "branch=develop&event=push" in path, path

        def at(ago: int) -> str:
            return (NOW - timedelta(minutes=ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

        return {
            "workflow_runs": [
                {
                    "id": i,
                    "created_at": at(m),
                    "run_started_at": at(0 if i == rerun else m),
                    "head_sha": f"sha{i}",
                    "run_attempt": tries,
                    "status": "in_progress" if i == going else "completed",
                }
                for i, m, _ in runs
            ]
        }

    return read


GREEN = {"full-run": "success", "ci-ok": "success"}
RED = {"full-run": "success", "store-mssql kb": "failure", "ci-ok": "failure"}
NOTHING = {"plan": "success", "full-run": "skipped", "ci-ok": "skipped"}


def due(*runs: tuple[int, int, dict[str, str]], attempt: int = 1, read: Any = None) -> bool:
    return ci_clock.due(read or api(*runs), current=99, attempt=attempt, now=NOW)[0]


def test_a_merge_within_three_hours_of_a_green_full_run_runs_nothing_and_a_later_one_runs_everything() -> None:
    assert not due((2, 5, NOTHING), (1, 179, GREEN))
    assert due((2, 5, NOTHING), (1, 181, GREEN))
    # A full run still going counts: the merge a minute after it starts no second one.
    assert not due(read=api((1, 1, {"full-run": "success"}), going=1))


def test_a_red_missing_or_unreadable_full_run_and_a_rerun_run_everything() -> None:
    assert due((1, 10, RED))
    assert due((2, 5, NOTHING))  # no full run among the listed ones, as on the first push that carries the clock

    def down(path: str) -> dict[str, Any]:
        raise OSError("api.github.com: timed out")

    assert due(read=down)
    # Re-running an older commit's run does not hide the newer red one.
    assert due(read=api((2, 30, RED), (1, 100, GREEN), rerun=1))
    # "Re-run all jobs" on develop's newest run is how a person, or `make ci-full-run`, asks for the full run.
    assert due((1, 10, GREEN), attempt=2)


def test_the_report_names_the_merges_since_the_last_green_full_run_and_the_failed_jobs() -> None:
    read = api((99, 0, RED), (3, 60, NOTHING), (2, 200, RED), (1, 400, GREEN))
    asked: list[str] = []

    def merges(since: str) -> list[str]:
        asked.append(since)
        return ["abc1234 Merge pull request #1 from x/fix", "def5678 Merge pull request #2 from x/feat"]

    text = ci_clock.report(read, current=99, result="failure", merges=merges)
    assert asked == ["sha1"], asked
    assert "store-mssql kb" in text and "#1" in text and "#2" in text and "- ci-ok" not in text, text


@pytest.mark.parametrize(
    ("runs", "going", "starts"),
    [
        (((2, 5, NOTHING), (1, 200, GREEN)), 0, [2]),
        (((2, 5, NOTHING), (1, 30, RED)), 0, [2]),
        (((2, 5, NOTHING), (1, 30, GREEN)), 0, []),  # not three hours old, and green
        (((2, 5, RED),), 0, []),  # the newest commit has its full run
        (((2, 5, NOTHING), (1, 200, GREEN)), 2, []),  # a run of the newest commit is going: perhaps the one just asked
    ],
)
def test_the_clock_command_starts_the_newest_commits_full_run_only_when_it_is_owed(
    runs: tuple[tuple[int, int, dict[str, str]], ...], going: int, starts: list[int]
) -> None:
    started: list[int] = []
    code, said = ci_clock.start(api(*runs, tip=2, going=going), started.append, now=NOW)
    assert (code, started) == (0, starts), said


def test_the_clock_command_run_twice_at_once_starts_one_run_and_both_end_well() -> None:
    def refused(run: int) -> None:
        raise OSError("HTTP 403: This workflow is already running")

    code, said = ci_clock.start(api((2, 200, NOTHING), tip=2), refused, now=NOW)
    assert code == 0 and "already" in said, said

    def denied(run: int) -> None:
        raise OSError("HTTP 403: Resource not accessible by integration")

    assert ci_clock.start(api((2, 200, NOTHING), tip=2), denied, now=NOW)[0] == 1


def test_a_develop_push_that_is_not_due_plans_nothing_and_another_branch_ignores_the_clock(tmp_path: Path) -> None:
    env = {"CI_NOT_DUE": "true"}
    idle = plan(
        tmp_path, "services/kb-service/src/ops_kb/app.py", ref="refs/heads/develop", event="push", extra_env=env
    )
    for key in ("full", "heavy", "checklist", "code", "console", "docs", "store", "usecases", "mssql"):
        assert idle[key] == "false", (key, idle)
    for key in ("service_jobs", "repo_jobs", "packages", "mssql_jobs"):
        assert idle[key] == "[]", (key, idle)
    hotfix = plan(tmp_path, "README.md", ref="refs/heads/hotfix/1.0.1", event="push", extra_env=env)
    assert hotfix["full"] == "true", hotfix


def test_a_run_that_planned_nothing_has_no_ci_ok_and_reaches_no_staging() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    for name in ("ci-ok", "ready"):
        assert "needs.plan.outputs.clock != 'false'" in jobs[name]["if"], (name, jobs[name]["if"])
    assert "needs.plan.outputs.clock == 'true'" in jobs["staging"]["if"], jobs["staging"]["if"]
    assert "plan" in jobs["staging"]["needs"]
    assert jobs["full-run"]["if"] == "needs.plan.outputs.clock == 'true'"
    step = next(s for s in jobs["plan"]["steps"] if s.get("id") == "plan")["run"]
    assert "ci_clock.py due" in step and "CI_NOT_DUE=true" in step, step


CANCELLED = {"full-run": "success", "ci-ok": "cancelled"}


def test_a_finished_full_run_without_a_green_ci_ok_is_red_and_a_run_from_before_the_mark_is_full() -> None:
    for verdict in ("cancelled", "timed_out", "skipped", ""):
        assert due((1, 10, {"full-run": "success", "ci-ok": verdict})), verdict
    assert due((1, 10, CANCELLED))
    # No `full-run` job at all: the run is from before it, when every develop run was full.
    assert not due((1, 10, {"plan": "success", "ci-ok": "success"}))
    # A run still planning has not listed the job yet, and says nothing.
    assert due(read=api((1, 0, {"plan": ""}), going=1))


def develop_report(result: str, *runs: tuple[int, int, dict[str, str]], open_issue: str = "", read: Any = None):
    """(the report's text, the `gh issue` calls it made) for the full run 99."""
    asked: list[list[str]] = []

    def issues(args: list[str]) -> str:
        asked.append(args)
        return open_issue if args[1] == "list" else ""

    read = read or api((99, 0, RED if result != "success" else GREEN), *runs)
    text = ci_clock.track(read, issues, current=99, result=result, merges=lambda since: ["- m1"])
    return text, asked


@pytest.mark.parametrize(
    ("result", "before", "open_issue", "does"),
    [
        ("failure", GREEN, "", ["create"]),  # nothing re-runs a first red on develop by itself
        ("failure", RED, "", ["create"]),  # the run before was red too
        ("failure", CANCELLED, "", ["create"]),
        ("failure", GREEN, "7", ["comment"]),
        ("success", RED, "7", ["close"]),
        ("success", GREEN, "", []),
    ],
)
def test_one_issue_is_opened_for_a_red_and_closed_by_a_green_run(
    result: str, before: dict[str, str], open_issue: str, does: list[str]
) -> None:
    _, asked = develop_report(result, (1, 200, before), open_issue=open_issue)
    assert [a[1] for a in asked if a[1] != "list"] == does, asked
    # The repository is public: an issue anyone else opened under that name is never the workflow's.
    assert asked[0][1] == "list" and asked[0][asked[0].index("--author") + 1] == "app/github-actions", asked


def test_a_green_rerun_of_an_older_commit_leaves_a_newer_red_one_open() -> None:
    read = api((99, 100, GREEN), (3, 50, RED), (1, 400, GREEN))
    _, asked = develop_report("success", open_issue="7", read=read)
    assert "close" not in [a[1] for a in asked], asked


def test_a_red_rerun_of_an_older_commit_opens_nothing_when_a_newer_full_run_is_green() -> None:
    read = api((99, 100, RED), (3, 50, GREEN), (1, 400, GREEN))
    _, asked = develop_report("failure", read=read)
    assert [a[1] for a in asked] == ["list"], asked


def test_a_red_newest_commit_gets_another_full_run_without_a_merge_at_most_every_three_hours() -> None:
    def starts(read: Any) -> list[int]:
        asked: list[int] = []
        assert ci_clock.start(read, asked.append, now=NOW)[0] == 0
        return asked

    assert starts(api((2, 181, RED), tip=2)) == [2]
    assert starts(api((2, 181, CANCELLED), tip=2)) == [2]
    assert starts(api((2, 179, RED), tip=2)) == []
    # Re-run just now, however old the commit's run is.
    assert starts(api((2, 900, RED), tip=2, rerun=2)) == []
    assert starts(api((2, 181, GREEN), tip=2)) == []
    # Three attempts of one commit, then it waits for a fix.
    assert starts(api((2, 181, RED), tip=2, tries=2)) == [2]
    assert starts(api((2, 181, RED), tip=2, tries=3)) == []


def test_a_red_run_whose_jobs_cannot_be_read_still_opens_the_issue() -> None:
    def down(path: str) -> dict[str, Any]:
        raise OSError("api.github.com: timed out")

    text, asked = develop_report("failure", read=down)
    assert "could not be read" in text and [a[1] for a in asked] == ["list", "create"], (text, asked)


def test_a_green_run_whose_newer_runs_cannot_be_read_closes_nothing() -> None:
    def down(path: str) -> dict[str, Any]:
        raise OSError("api.github.com: timed out")

    _, asked = develop_report("success", read=down, open_issue="7")
    assert [a[1] for a in asked] == ["list", "comment"], asked


def test_the_report_job_runs_for_every_full_run_and_tracks_the_issue() -> None:
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["develop-report"]
    assert job["if"] == "${{ always() && needs.plan.outputs.clock == 'true' }}", job["if"]
    assert job["permissions"]["issues"] == "write"
    assert any("ci_clock.py report" in s.get("run", "") for s in job["steps"]), job["steps"]
