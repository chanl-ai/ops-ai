#!/usr/bin/env python3
"""Decides whether the staging checks (use cases against the deployed staging app) are due for this push to develop.

The checks run once per batch of merges, not once per pull request. A batch is marked on the commit it ran on by a
commit status with context `batch` (pending while it runs, then success or failure). A batch is due when
BATCH_COMMITS commits (default 10) landed since the newest commit carrying that status, or BATCH_HOURS hours (default 2)
passed and at least one commit landed. A pending status younger than 90 minutes means a batch is running, so none is
due; an older pending status belongs to a run that died and is ignored.

  GITHUB_REPOSITORY=<owner/repo> SHA=<develop head> DEPLOYED=<deployed commit> python3 scripts/staging_batch.py
      prints due=true|false, since=<sha>, sha=<commit that gets the status> and note=

`since` is the commit that carries the newest batch status, empty when there is none within the last 30 commits.
Tests: scripts/tests/test_staging_batch.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime

CONTEXT = "batch"
RUNNING_MINUTES = 90
LOOKBACK = 30


def due(commits: int, hours: float, state: str, batch_commits: int = 10, batch_hours: float = 2.0) -> bool:
    """`state` is the newest batch status ("" when none); `hours` is its age."""
    if state == "pending" and hours * 60 < RUNNING_MINUTES:
        return False
    return commits >= batch_commits or (hours >= batch_hours and commits >= 1)


def batch_sha(head: str, deployed: str) -> tuple[str, str]:
    """(commit that gets the status, note for its description). Empty commit: nothing was deployed (a hold skipped the
    deploy, or staging already runs a later commit), so no batch runs for this push."""
    if not deployed:
        return "", ""
    return deployed, "" if deployed == head else f"deployed commit {deployed}, not {head}"


def _gh(path: str) -> object:
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def facts(repo: str, head: str) -> tuple[int, float, str, str]:
    """(commits since the newest batch status, hours since it, its state, its commit). No status: lookback, inf."""
    listing = _gh(f"repos/{repo}/commits?sha={head}&per_page={LOOKBACK}")
    assert isinstance(listing, list)
    for index, commit in enumerate(listing):
        statuses = _gh(f"repos/{repo}/commits/{commit['sha']}/statuses?per_page=100")
        assert isinstance(statuses, list)
        mine = [s for s in statuses if s.get("context") == CONTEXT]
        if mine:
            made = datetime.fromisoformat(mine[0]["created_at"].replace("Z", "+00:00"))
            hours = (datetime.now(UTC) - made).total_seconds() / 3600
            return index, hours, mine[0]["state"], commit["sha"]
    return len(listing), float("inf"), "", ""


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    head, note = batch_sha(os.environ["SHA"], os.environ.get("DEPLOYED", ""))
    print(f"sha={head}")
    print(f"note={note}")
    if not head:
        print("due=false")
        print("batch: no commit was deployed, so staging holds an older release", file=sys.stderr)
        return 0
    commits, hours, state, since = facts(repo, head)
    go = due(
        commits,
        hours,
        state,
        int(os.environ.get("BATCH_COMMITS", "10")),
        float(os.environ.get("BATCH_HOURS", "2")),
    )
    print(f"due={'true' if go else 'false'}")
    print(f"since={since}")
    print(
        f"batch: {commits} commits and {hours:.1f} h since the last batch ({state or 'none'}); due={go}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
