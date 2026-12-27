#!/usr/bin/env python3
"""The full run of develop goes by the clock, not by every merge (the queue already tested each merged commit).

  ci_clock.py due               ci.yml's plan on a push to develop: prints true when this run is to be the full one,
                                that is when the last full run started over FULL_EVERY ago, ended red, cannot be found
                                or read, or this run is a re-run; false plans nothing. The reason goes to stderr.
  ci_clock.py since             ci.yml's plan on a full run: prints usecase_base=, the commit of the last green full run
                                before this one, and usecase_owed=, the use cases red on a full run since. The
                                use case job picks from that commit; an empty base is said on stderr and the job
                                then picks from the newest push only.
  ci_clock.py report --result R ci.yml's develop-report: prints the merges since the last green full run and the failed
                                jobs, and keeps the one issue `develop is red`.
  ci_clock.py start             `make ci-full-run`: re-runs the newest develop commit's push run, which makes it the
                                full one, when that commit has none and one is owed, or when its full run is red and
                                started over FULL_EVERY ago. For the hours nothing merges.

A full run is a ci.yml push run on develop whose job `full-run` ran (release.py asks the same); a run from before that
job, which has none, was full. Its verdict is that run's `ci-ok`, of its latest attempt, so re-running a failed job
turns it green, and a finished run without a green `ci-ok` is red. A run that planned nothing also ends "success", so
no run's own conclusion is read."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

FULL_EVERY = timedelta(hours=3)
# How often `start` runs one commit, the push's own run counted; a commit red this often needs a fix, not another go.
ATTEMPTS = 3
MARK = "full-run"  # ci.yml's job that only a full run of develop has; keep the name
TITLE = "develop is red"
REPO = os.environ.get("GITHUB_REPOSITORY") or "{owner}/{repo}"
RUNS = f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=develop&event=push&per_page=100"
RED = ("failure", "cancelled", "timed_out")
UNREAD = (OSError, ValueError, KeyError, subprocess.TimeoutExpired)
# The lines of a use case job's log: what its shard picked, and how each one ended (scripts/ci_usecases.py).
PICKED = re.compile(r"use cases: ((?:uc|story)-[\w:-]+(?:[ \t]+(?:uc|story)-[\w:-]+)*)[ \t]*$", re.MULTILINE)
ENDED = re.compile(r"\b(PASSED|QUARANTINED|FAILED) +((?:uc|story)-[\w-]+(?::[a-z]+)?) +\d+s ")

Read = Callable[[str], dict[str, Any]]
Issues = Callable[[list[str]], str]  # `gh <args>`, its output


def gh(path: str) -> dict[str, Any]:
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip())
    return json.loads(done.stdout)


def gh_log(job: int) -> str:
    path = f"repos/{REPO}/actions/jobs/{job}/logs"
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip())
    return done.stdout


def gh_rerun(run: int) -> None:
    path = f"repos/{REPO}/actions/runs/{run}/rerun"
    done = subprocess.run(["gh", "api", "-X", "POST", path], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip())


def gh_cli(args: list[str]) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip())
    return done.stdout.strip()


def started(run: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))


def jobs_of(read: Read, run: int) -> dict[str, str]:
    """Each job of the run's latest attempt and its conclusion, empty while it is going."""
    found = read(f"repos/{REPO}/actions/runs/{run}/jobs?per_page=100")["jobs"]
    return {j["name"]: j.get("conclusion") or "" for j in found}


def was_full(jobs: Mapping[str, str], finished: bool) -> bool:
    """Whether a run with these jobs is a full one. A run from before the mark has no such job and ran everything; an
    unfinished run without it has not listed it yet."""
    mark = jobs.get(MARK)
    return finished if mark is None else mark != "skipped"


def full_runs(read: Read, runs: list[dict[str, Any]], current: int) -> Iterator[tuple[dict[str, Any], str]]:
    """The full runs among `runs`, newest commit first, each with "success", "red" or "going". A re-run restarts an
    older commit's run, so its start time does not order them."""
    for run in sorted(runs, key=lambda r: r["created_at"], reverse=True):
        if run["id"] == current:
            continue
        jobs, finished = jobs_of(read, run["id"]), run["status"] == "completed"
        if not was_full(jobs, finished):
            continue
        end = jobs.get("ci-ok", "")
        yield run, "success" if end == "success" else "red" if finished or end in RED else "going"


def due(read: Read, current: int, attempt: int, now: datetime) -> tuple[bool, str]:
    """Whether a full run is owed, and why or why not."""
    if attempt > 1:
        return True, "this run is a re-run"
    try:
        recent = [r for r in read(RUNS)["workflow_runs"] if now - started(r) < FULL_EVERY]
        last = next(full_runs(read, recent, current), None)
    except UNREAD as error:
        return True, f"the last full run could not be read ({error})"
    if last is None:
        return True, f"no full run started in the last {FULL_EVERY}"
    run, verdict = last
    if verdict == "red":
        return True, f"the last full run, of {run['head_sha'][:8]}, is red"
    return False, f"a full run of {run['head_sha'][:8]} started {now - started(run)} ago ({verdict})"


def owed_by(read: Read, log: Callable[[int], str], run: int) -> tuple[set[str], list[str]]:
    """The use cases a run's red shards picked and did not see pass (one that failed, and one cut off before it
    ended), and why each shard whose log could not be read was left out."""
    owed: set[str] = set()
    unread: list[str] = []
    for job in read(f"repos/{REPO}/actions/runs/{run}/jobs?per_page=100")["jobs"]:
        if job["name"].startswith("usecases (") and job.get("conclusion") not in ("success", "skipped"):
            try:
                text = log(job["id"])
            except UNREAD as error:
                unread.append(f"{job['name']}: {error}")
                continue
            ends = ENDED.findall(text)
            picked = {item for line in PICKED.findall(text) for item in line.split()}
            passed = {item for end, item in ends if end != "FAILED"}
            # A case run by layer owes each of them; its bare id in the pick says nothing more.
            split = {item.partition(":")[0] for item in picked if ":" in item}
            left = {item for item in picked - passed if ":" in item or item not in split}
            left |= {item for end, item in ends if end == "FAILED"}
            owed |= {item.partition(":")[0] for item in left}
    return owed, unread


def since(read: Read, log: Callable[[int], str], current: int) -> tuple[str, list[str], str]:
    """(the commit of the last green full run before this one, the use cases red on a full run since, what could not
    be read or why there is no such commit). Runs made after this one are left out: a re-run of an older commit's run
    would otherwise compare with a newer commit."""
    owed: set[str] = set()
    notes: list[str] = []
    try:
        runs: list[dict[str, Any]] = read(RUNS)["workflow_runs"]
        made = next((r["created_at"] for r in runs if r["id"] == current), "")
        earlier = [r for r in runs if not made or r["created_at"] <= made]
        for run, verdict in full_runs(read, earlier, current):
            if verdict == "success":
                return run["head_sha"], sorted(owed), "; ".join(notes)
            if verdict == "red":
                what = f"the use cases of the red run of {run['head_sha'][:8]} could not be read"
                try:
                    found, unread = owed_by(read, log, run["id"])
                    owed |= found
                    notes += [f"{what} ({why})" for why in unread]
                except UNREAD as error:
                    notes.append(f"{what} ({error})")
        notes.append("no green full run among the last 100 runs of develop")
    except UNREAD as error:
        notes.append(f"the full runs could not be read ({error})")
    return "", sorted(owed), "; ".join(notes)


def report(read: Read, current: int, result: str, merges: Callable[[str], list[str]]) -> str:
    failed = [name for name, end in jobs_of(read, current).items() if end in RED and name != "ci-ok"]
    runs = full_runs(read, read(RUNS)["workflow_runs"], current)
    green = next((run for run, verdict in runs if verdict == "success"), None)
    lines = [f"Full run of develop: {result}."]
    if failed:
        lines += ["", "Failed jobs:", *(f"- {name}" for name in failed)]
    if green is None:
        lines += ["", "No green full run among the last 100 runs of develop to compare with."]
    else:
        since = green["head_sha"]
        lines += ["", f"Merged since the last green full run ({since[:8]}):", *merges(since)]
    return "\n".join(lines)


def track(read: Read, issues: Issues, current: int, result: str, merges: Callable[[str], list[str]]) -> str:
    """The report of full run `current`, and its one issue: opened by any red with none open (nothing re-runs a red
    develop run by itself: GitHub runs main's copy of queue-retry.yml, which starts for the merge queue only),
    commented on while open, closed by a green run unless a newer commit's full run is red. A red run of an older
    commit opens nothing when a newer full run is green. A run whose jobs cannot be read opens it with what is known,
    and closes nothing."""
    try:
        text = report(read, current, result, merges)
        runs: list[dict[str, Any]] = read(RUNS)["workflow_runs"]
        made = next((r["created_at"] for r in runs if r["id"] == current), "")
        newer = full_runs(read, [r for r in runs if r["created_at"] > made], current)
        since = next((verdict for _, verdict in newer if verdict != "going"), "")
    except UNREAD as error:
        url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}/actions/runs/{current}"
        text = f"Full run of develop: {result}. Its jobs and merges could not be read ({error}). See {url}"
        since = "unread"
    # The repository is public: only an issue the workflow's own account opened is this one.
    mine = ["--state", "open", "--author", "app/github-actions", "--search", f'in:title "{TITLE}"']
    number = issues(["issue", "list", *mine, "--json", "number", "--jq", ".[0].number // empty"])
    if result == "success" and since not in ("red", "unread"):
        if number:
            issues(["issue", "close", number, "--comment", text])
    elif number:
        issues(["issue", "comment", number, "--body", text])
    elif result != "success" and since != "success":
        issues(["issue", "create", "--title", TITLE, "--body", text])
    return text


def start(read: Read, rerun: Callable[[int], None], now: datetime) -> tuple[int, str]:
    """(exit code, what was done). GitHub refuses to re-run a run that is going, so two calls at once start one."""
    try:
        tip = read(f"repos/{REPO}/commits/develop")["sha"]
        run = next((r for r in read(RUNS)["workflow_runs"] if r["head_sha"] == tip), None)
        if run is None:
            return 0, f"nothing started: {tip[:8]} has no push run yet"
        if run["status"] != "completed":
            return 0, f"nothing started: a run of {tip[:8]} is going already"
        jobs = jobs_of(read, run["id"])
        if not was_full(jobs, finished=True):
            owed, why = due(read, current=run["id"], attempt=1, now=now)
            if not owed:
                return 0, f"nothing started: {why}"
        elif jobs.get("ci-ok") == "success" or now - started(run) < FULL_EVERY:
            return 0, f"nothing started: {tip[:8]} has had its full run (a red one runs again after {FULL_EVERY})"
        else:
            why = "its full run is red"
        if run.get("run_attempt", 1) >= ATTEMPTS:
            return 0, f"nothing started: {tip[:8]} has had {ATTEMPTS} attempts"
        rerun(run["id"])
    except UNREAD as error:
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
    ap.add_argument("command", choices=["due", "since", "report", "start"])
    ap.add_argument("--result", default="")
    args = ap.parse_args()
    current, now = int(os.environ.get("GITHUB_RUN_ID") or 0), datetime.now(UTC)
    if args.command == "due":
        owed, why = due(gh, current, int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1), now)
        print(f"ci_clock: {'a full run' if owed else 'nothing to run'}: {why}", file=sys.stderr)
        print("true" if owed else "false")
        return 0
    if args.command == "since":
        base, owed, why = since(gh, gh_log, current)
        said = f"picking from {base[:8]}, the last green full run" if base else "picking from the newest push only"
        print(f"ci_clock: use cases: {said}{': ' if why else ''}{why}", file=sys.stderr)
        print(f"usecase_base={base}\nusecase_owed={' '.join(owed)}")
        return 0
    if args.command == "report":
        print(track(gh, gh_cli, current, args.result, merges=merged_since))
        return 0
    code, said = start(gh, gh_rerun, now)
    print(said)
    return code


if __name__ == "__main__":
    sys.exit(main())
