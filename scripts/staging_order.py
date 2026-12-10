#!/usr/bin/env python3
"""Tells .github/workflows/deploy-staging.yml whether a deploy would put an older commit over a newer one.

A push to develop deploys after its own full run (2 to 25 minutes), so two pushes can finish out of order: the older
one's deploy, started last, replaces the newer commit on staging. The deploy job's concurrency group runs deploys one at
a time but does not order them. This reads the release staging runs now from `fly releases --json` (the newest complete
release; its image tag is the commit's 8 character sha, set by deploy/fly/stg_deploy.sh, and the same list is read by
.github/actions/stg-deploy for the rollback) and asks git whether the commit to deploy is already in that commit.

  SHA=<commit to deploy> RELEASES=<file holding fly releases --json> python3 scripts/staging_order.py
      prints state=contained|proceed|unknown and text=

contained: staging runs this commit or a later one, so the deploy is skipped. proceed: staging runs an older commit, or
one on another branch (a hotfix), so the deploy goes on. unknown: what staging runs is not a commit this checkout holds
(an image tag of another kind, a commit that was never fetched), so the order cannot be judged and the deploy goes on.
Run in a checkout with the full history. Stdlib only; tests: scripts/tests/test_staging_order.py.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

COMMIT_TAG = re.compile(r"^[0-9a-f]{7,40}$")


def running_tag(releases: object) -> str:
    """The image tag of the newest complete release, '' when there is none."""
    for row in releases if isinstance(releases, list) else []:
        ref = row.get("ImageRef", "") if isinstance(row, dict) else ""
        if isinstance(row, dict) and row.get("Status") == "complete" and ":" in ref:
            return str(ref).rsplit(":", 1)[1]
    return ""


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def judge(sha: str, tag: str) -> tuple[str, str]:
    if not COMMIT_TAG.match(tag):
        return "unknown", f"staging runs {tag or 'no complete release'}, which is not a commit"
    found = _git("rev-parse", "--verify", "-q", f"{tag}^{{commit}}")
    if found.returncode != 0:
        return "unknown", f"staging runs {tag}, which this checkout does not hold"
    running = found.stdout.strip()
    contains = _git("merge-base", "--is-ancestor", sha, running).returncode
    if contains == 0:
        return "contained", f"staging already runs {running[:8]}, which contains {sha[:8]}"
    if contains == 1:
        return "proceed", f"staging runs {running[:8]}, which does not contain {sha[:8]}"
    return "unknown", f"git could not compare {sha[:8]} with {running[:8]}"


def main() -> int:
    sha, path = os.environ.get("SHA", ""), os.environ.get("RELEASES", "")
    if not sha or not path:
        print("staging_order: set SHA and RELEASES", file=sys.stderr)
        return 1
    try:
        with open(path, encoding="utf-8") as f:
            releases = json.load(f)
    except (OSError, ValueError):
        releases = None
    state, text = judge(sha, running_tag(releases))
    print(f"state={state}\ntext={text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
