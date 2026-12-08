#!/usr/bin/env python3
"""At most 3 CI runs per pull request: the plan job of a pull_request run calls this first.

A run counts when it was created at or after COUNT_FROM, the step "At most 3 CI runs per pull request" of its `plan`
job passed, it finished (not cancelled or skipped), and its push added pull request code: the push is not only a merge
of develop, it changed a file outside docs/, `*.md` and config/ since the last head CI finished on, and it is the first
finished run of its head. A draft's run, a run cancelled before a runner started and a run this cap refused never
count. A fact the API does not give (a missing field, a failed call) counts the run. The run being judged is not
counted (`current`). The label `ci-runs-ok` lifts the limit for that pull request.

  GITHUB_REPOSITORY=<owner/repo> PR=<number> BRANCH=<head ref> RUN_ID=<this run> python3 scripts/ci_run_cap.py

Prints the refusal line and exits 1 on refuse. Tests: scripts/tests/test_ci_run_cap.py.
"""

from __future__ import annotations

import json
import os
import re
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
# Files that are not pull request code. scripts/ci-plan.sh keeps the same two patterns for its `code` flag (pinned by a
# test), except config/, which only the cap leaves out.
DOCS = r"(\.md$|^docs/)"
USECASE_CODE = r"^docs/usecases/.*\.(py|mjs|js|ts|sh)$"
CONFIG = r"^config/"


def is_code(path: str) -> bool:
    return bool(re.search(USECASE_CODE, path)) or not re.search(f"{DOCS}|{CONFIG}", path)


def ran_cap_step(run: dict[str, Any]) -> bool:
    """The cap's own step in the run's `plan` job passed (or is running). A refused run fails it; a draft's run and one
    cancelled before a runner started never reach it."""
    if datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) < COUNT_FROM:
        return False
    if run.get("jobs_unknown"):
        return True
    return any(
        j.get("name") == "plan"
        and any(
            st.get("name") == STEP and (st.get("conclusion") == "success" or st.get("status") == "in_progress")
            for st in j.get("steps") or []
        )
        for j in run.get("jobs") or []
    )


def finished(run: dict[str, Any]) -> bool:
    """CI came to a verdict: completed and not cancelled or skipped. An unknown conclusion, or no field, counts."""
    return run.get("status") in (None, "completed") and run.get("conclusion") not in ("cancelled", "skipped")


def adds_code(run: dict[str, Any]) -> bool:
    """The push brings pull request code. `develop_merge` (the push is only a merge of develop) and `changed` (files
    the push changed) are None when unknown, and unknown counts."""
    if run.get("develop_merge") is True:
        return False
    changed = run.get("changed")
    return changed is None or any(is_code(f) for f in changed)


def decide(runs: list[dict[str, Any]], labels: list[str], current: int, limit: int = LIMIT) -> tuple[bool, int]:
    """(allowed, k): this run is the k-th that did anything on the pull request. `runs` are the others (and may hold
    this one, which is skipped by id). Only the first finished run of a head counts."""
    before, seen = 0, set[str]()
    for r in sorted(runs, key=lambda r: r["created_at"]):
        if r["id"] == current or not ran_cap_step(r) or not finished(r):
            continue
        head = r.get("head_sha")
        if head is not None and head in seen:
            continue
        if head is not None:
            seen.add(head)
        before += adds_code(r)
    k = before + 1
    return (k <= limit or LABEL in labels), k


def _gh(path: str) -> Any:
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def _run_facts(repo: str, run: dict[str, Any], before: str | None, final: list[str] | None) -> None:
    """Fill develop_merge and changed for one run; a fact stays None when its call fails (unknown counts). `before` is
    the last head CI finished on; None for the branch's first run, which is judged by the pull request's own files."""
    if before is None:
        run["changed"] = final
        return
    head = run["head_sha"]
    try:
        parents = _gh(f"repos/{repo}/commits/{head}")["parents"]
        # Only a merge of develop onto the head CI already finished on brings nothing of the pull request's own: its
        # first parent is that head and its second is part of develop (compare develop...parent: behind or identical).
        if len(parents) == 2 and parents[0]["sha"] == before:
            state = _gh(f"repos/{repo}/compare/develop...{parents[1]['sha']}")["status"]
            if state in ("behind", "identical"):
                run["develop_merge"] = True
                return
        files = _gh(f"repos/{repo}/compare/{before}...{head}")["files"]
    except (subprocess.CalledProcessError, KeyError, ValueError):
        return
    # A compare lists at most 300 files; a full list may hide code, so it stays unknown.
    run["changed"] = None if len(files) >= 300 else [f["filename"] for f in files]


def _runs(repo: str, pr: int, branch: str, current: str) -> list[dict[str, Any]]:
    """This pull request's earlier runs that can count, newest first, paged until a short page or a page wholly older
    than COUNT_FROM; jobs are read only for runs created at or after it, and the facts for a run that passed the cheap
    tests."""
    found: list[dict[str, Any]] = []
    page = 1
    while True:
        listing = _gh(
            f"repos/{repo}/actions/workflows/ci.yml/runs?event=pull_request&branch={branch}&per_page={PAGE}&page={page}"
        )["workflow_runs"]
        recent = [r for r in listing if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= COUNT_FROM]
        for r in recent:
            if pr in [p["number"] for p in r.get("pull_requests") or []] and str(r["id"]) != current:
                run = {k: r[k] for k in ("id", "created_at", "status", "conclusion", "head_sha")}
                if not finished(run):
                    continue  # the run list already says it never counts, so its jobs are not needed
                try:
                    run["jobs"] = _gh(f"repos/{repo}/actions/runs/{r['id']}/jobs?per_page=100")["jobs"]
                except subprocess.CalledProcessError as err:
                    # GitHub answers 502 for the jobs of some old runs for good. A fact the API does not give counts
                    # the run, so the run is kept and marked instead of failing the plan job or letting it go free.
                    run["jobs_unknown"] = True
                    print(
                        f"ci run cap: jobs of run {r['id']} unreadable: {(err.stderr or '').strip()}", file=sys.stderr
                    )
                found.append(run)
        if len(listing) < PAGE or not recent:
            break
        page += 1
    _enrich(repo, pr, found)
    return found


def _enrich(repo: str, pr: int, runs: list[dict[str, Any]]) -> None:
    final: list[str] | None = None
    try:
        files = _gh(f"repos/{repo}/pulls/{pr}/files?per_page=100")
        final = None if len(files) >= 100 else [f["filename"] for f in files]
    except (subprocess.CalledProcessError, ValueError):
        pass
    previous, seen = None, set[str]()
    for r in sorted(runs, key=lambda r: r["created_at"]):
        if not (ran_cap_step(r) and finished(r)):
            continue  # a cancelled or refused run tested nothing, so the next push is judged from the one before it
        if r["head_sha"] not in seen:
            _run_facts(repo, r, previous, final)
        seen.add(r["head_sha"])
        previous = r["head_sha"]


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
