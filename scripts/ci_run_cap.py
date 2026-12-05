#!/usr/bin/env python3
"""At most 3 CI runs per pull request: the plan job of a pull_request run calls this first.

A run counts when it was created at or after COUNT_FROM, its `plan` job executed a step, and a job other than `plan`
and `ci-ok` was not skipped. A draft pull request's run skips the plan, a run cancelled by a newer push before a
runner picked it up executes nothing, and a run this cap refused skips everything but `plan` (and `ci-ok`, which always
reports), so none of them counts. The run being judged is not counted (`current`).
The label `ci-runs-ok` lifts the limit for that pull request.

  GITHUB_REPOSITORY=<owner/repo> PR=<number> BRANCH=<head ref> RUN_ID=<this run> python3 scripts/ci_run_cap.py

Prints the refusal line and exits 1 on refuse. Tests: scripts/tests/test_ci_run_cap.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from typing import Any

LIMIT = 3
LABEL = "ci-runs-ok"
# The cap started counting here, so pull requests opened before it are not penalised for runs it never saw.
COUNT_FROM = datetime.fromisoformat("2026-12-05T21:02:27+00:00")


def _executed(job: dict[str, Any]) -> bool:
    return any(
        s.get("conclusion") in ("success", "failure") or s.get("status") == "in_progress"
        for s in job.get("steps") or []
    )


def counts(run: dict[str, Any]) -> bool:
    if datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) < COUNT_FROM:
        return False
    jobs = run.get("jobs") or []
    others = [j for j in jobs if j.get("name") not in ("plan", "ci-ok")]
    return any(j.get("name") == "plan" and _executed(j) for j in jobs) and any(
        j.get("conclusion") != "skipped" for j in others
    )


def decide(runs: list[dict[str, Any]], labels: list[str], current: int, limit: int = LIMIT) -> tuple[bool, int]:
    """(allowed, k): this run is the k-th that did anything on the pull request. `runs` are the others (and may hold
    this one, which is skipped by id)."""
    before = sum(1 for r in runs if r["id"] != current and counts(r))
    k = before + 1
    return (k <= limit or LABEL in labels), k


def _gh(path: str) -> Any:
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def main() -> int:
    repo, pr, branch, run_id = (os.environ[k] for k in ("GITHUB_REPOSITORY", "PR", "BRANCH", "RUN_ID"))
    listing = _gh(f"repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&branch={branch}&per_page=30")
    runs = []
    for r in listing["workflow_runs"]:
        if int(pr) not in [p["number"] for p in r.get("pull_requests") or []] or str(r["id"]) == run_id:
            continue
        runs.append(
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "jobs": _gh(f"repos/{repo}/actions/runs/{r['id']}/jobs?per_page=100")["jobs"],
            }
        )
    labels = [label["name"] for label in _gh(f"repos/{repo}/issues/{pr}/labels")]
    allowed, k = decide(runs, labels, current=int(run_id))
    if not allowed:
        # An ::error annotation on stdout, so the job summary says why ci-ok reports "needs plan: failure".
        print(
            f"::error title=CI run limit::this is CI run {k} on #{pr}; the limit is {LIMIT}. "
            f"Fix locally, then ask for the {LABEL} label"
        )
        return 1
    print(f"ci run cap: run {k} on #{pr}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
