#!/usr/bin/env python3
"""The full run of develop goes by the clock, not by every merge (the queue already tested each merged commit).

  ci_clock.py due               ci.yml's plan on a push to develop: prints true when this run is to be the full one,
                                that is when the last full run started over FULL_EVERY ago, ended red, cannot be found
                                or read, or this run is a re-run; false plans nothing. The reason goes to stderr.
  ci_clock.py report --result R ci.yml's develop-report: the merges since the last green full run and the failed jobs.
  ci_clock.py start             `make ci-full-run`: re-runs the newest develop commit's push run, which makes it the
                                full one, when that commit has none and one is owed. For the hours nothing merges.

A full run is a ci.yml push run on develop whose job `full-run` ran; its verdict is that run's `ci-ok`, of its latest
attempt, so re-running a failed job turns it green. A run that planned nothing also ends "success", so no run's own
conclusion is read."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

FULL_EVERY = timedelta(hours=3)
MARK = "full-run"  # ci.yml's job that only a full run of develop has
REPO = os.environ.get("GITHUB_REPOSITORY") or "{owner}/{repo}"
RUNS = f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=develop&event=push&per_page=100"
RED = ("failure", "cancelled", "timed_out")

Read = Callable[[str], dict[str, Any]]


def gh(path: str) -> dict[str, Any]:
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip())
    return json.loads(done.stdout)


def gh_rerun(run: int) -> None:
    path = f"repos/{REPO}/actions/runs/{run}/rerun"
    done = subprocess.run(["gh", "api", "-X", "POST", path], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip())


def started(run: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))


def jobs_of(read: Read, run: int) -> dict[str, str]:
    """Each job of the run's latest attempt and its conclusion, empty while it is going."""
    found = read(f"repos/{REPO}/actions/runs/{run}/jobs?per_page=100")["jobs"]
    return {j["name"]: j.get("conclusion") or "" for j in found}


def full_runs(read: Read, runs: list[dict[str, Any]], current: int) -> Iterator[tuple[dict[str, Any], str]]:
    """The full runs among `runs`, newest commit first, each with its ci-ok conclusion. A re-run restarts an older
    commit's run, so its start time does not order them."""
    for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
        if run["id"] == current:
            continue
        jobs = jobs_of(read, run["id"])
        if jobs.get(MARK, "skipped") != "skipped":
            yield run, jobs.get("ci-ok", "")


def due(read: Read, current: int, attempt: int, now: datetime) -> tuple[bool, str]:
    """Whether a full run is owed, and why or why not."""
    if attempt > 1:
        return True, "this run is a re-run"
    try:
        recent = [r for r in read(RUNS)["workflow_runs"] if now - started(r) < FULL_EVERY]
        last = next(full_runs(read, recent, current), None)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        return True, f"the last full run could not be read ({error})"
    if last is None:
        return True, f"no full run started in the last {FULL_EVERY}"
    run, verdict = last
    if verdict in RED:
        return True, f"the last full run, of {run['head_sha'][:8]}, ended {verdict}"
    return False, f"a full run of {run['head_sha'][:8]} started {now - started(run)} ago ({verdict or 'going'})"


def report(read: Read, current: int, result: str, merges: Callable[[str], list[str]]) -> str:
    failed = [name for name, end in jobs_of(read, current).items() if end in RED and name != "ci-ok"]
    green = next((run for run, end in full_runs(read, read(RUNS)["workflow_runs"], current) if end == "success"), None)
    lines = [f"Full run of develop: {result}."]
    if failed:
        lines += ["", "Failed jobs:", *(f"- {name}" for name in failed)]
    if green is None:
        return "\n".join([*lines, "", "No green full run among the last 100 runs of develop to compare with."])
    since = green["head_sha"]
    return "\n".join([*lines, "", f"Merged since the last green full run ({since[:8]}):", *merges(since)])


def start(read: Read, rerun: Callable[[int], None], now: datetime) -> tuple[int, str]:
    """(exit code, what was done). GitHub refuses to re-run a run that is going, so two calls at once start one."""
    try:
        tip = read(f"repos/{REPO}/commits/develop")["sha"]
        run = next((r for r in read(RUNS)["workflow_runs"] if r["head_sha"] == tip), None)
        if run is None:
            return 0, f"nothing started: {tip[:8]} has no push run yet"
        if run["status"] != "completed":
            return 0, f"nothing started: a run of {tip[:8]} is going already"
        if jobs_of(read, run["id"]).get(MARK, "skipped") != "skipped":
            return 0, f"nothing started: {tip[:8]} has had its full run"
        owed, why = due(read, current=run["id"], attempt=1, now=now)
        if not owed:
            return 0, f"nothing started: {why}"
        rerun(run["id"])
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        if "already running" in str(error):
            return 0, "nothing started: the run is going already"
        return 1, f"ci-full-run failed: {error}"
    return 0, f"started the full run of {tip[:8]}: {why}"


def merged_since(since: str) -> list[str]:
    log = ["git", "log", "--first-parent", "--merges", "--format=- %h %s", f"{since}..HEAD"]
    done = subprocess.run(log, capture_output=True, text=True, check=False)
    return done.stdout.splitlines() if done.returncode == 0 else [f"- not readable: {done.stderr.strip()}"]


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("command", choices=["due", "report", "start"])
    ap.add_argument("--result", default="")
    args = ap.parse_args()
    current, now = int(os.environ.get("GITHUB_RUN_ID") or 0), datetime.now(UTC)
    if args.command == "due":
        owed, why = due(gh, current, int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1), now)
        print(f"ci_clock: {'a full run' if owed else 'nothing to run'}: {why}", file=sys.stderr)
        print("true" if owed else "false")
        return 0
    if args.command == "report":
        print(report(gh, current, args.result, merged_since))
        return 0
    code, said = start(gh, gh_rerun, now)
    print(said)
    return code


if __name__ == "__main__":
    sys.exit(main())
