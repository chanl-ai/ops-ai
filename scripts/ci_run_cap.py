#!/usr/bin/env python3
"""At most 3 CI runs per pull request: the plan job of a pull_request run calls this first.

A run counts when it was created at or after COUNT_FROM and the step "At most 3 CI runs per pull request" of its
`plan` job passed. A draft pull request's run skips the plan, a run cancelled by a newer push before a runner picked it
up never reaches the step, and a run this cap refused fails it, so none of them counts. The run being judged is not
counted (`current`). The label `ci-runs-ok` lifts the limit for that pull request.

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


STEP = "At most 3 CI runs per pull request"
PAGE = 100


def counts(run: dict[str, Any]) -> bool:
    """A run counts when it was created at or after COUNT_FROM and the cap's own step in its `plan` job passed (or is
    running). A refused run fails that step; a draft's run and one cancelled before a runner started never reach it.
    Another job failing or being cancelled does not change the answer."""
    if datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) < COUNT_FROM:
        return False
    return any(
        j.get("name") == "plan"
        and any(
            st.get("name") == STEP and (st.get("conclusion") == "success" or st.get("status") == "in_progress")
            for st in j.get("steps") or []
        )
        for j in run.get("jobs") or []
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


def _runs(repo: str, pr: int, branch: str, current: str) -> list[dict[str, Any]]:
    """This pull request's earlier runs that can count, newest first, paged until a short page or a page wholly older
    than COUNT_FROM; jobs are read only for runs created at or after it."""
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        listing = _gh(
            f"repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&branch={branch}&per_page={PAGE}&page={page}"
        )["workflow_runs"]
        recent = [r for r in listing if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= COUNT_FROM]
        for r in recent:
            if pr in [p["number"] for p in r.get("pull_requests") or []] and str(r["id"]) != current:
                jobs = _gh(f"repos/{repo}/actions/runs/{r['id']}/jobs?per_page=100")["jobs"]
                found.append({"id": r["id"], "created_at": r["created_at"], "jobs": jobs})
        if len(listing) < PAGE or not recent:
            return found
        page += 1


def main() -> int:
    repo, pr, branch, run_id = (os.environ[k] for k in ("GITHUB_REPOSITORY", "PR", "BRANCH", "RUN_ID"))
    runs = _runs(repo, int(pr), branch, run_id)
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
