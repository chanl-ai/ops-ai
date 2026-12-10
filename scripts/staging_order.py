#!/usr/bin/env python3
"""Tells .github/workflows/deploy-staging.yml whether a deploy would put an older commit over a newer one.

A push to develop deploys after its own full run (2 to 25 minutes), so two pushes can finish out of order: the older
one's deploy, started last, replaces the newer commit on staging. The deploy job's concurrency group runs deploys one at
a time but does not order them. This reads the image staging runs now from `flyctl image show -a $STG_APP --json` (its
Tag is the commit's 8 character sha, set by deploy/fly/stg_deploy.sh; `make stg-has` and ci.yml's batch step read the
same field) and asks git whether the commit to deploy is already in that commit. The release list is not used: a
rollback goes through `fly machine update` and adds no release, so the newest release can name a commit staging no
longer runs.

  SHA=<commit to deploy> STG_APP=<staging app> python3 scripts/staging_order.py
      prints state=contained|proceed|unknown and text=

contained: staging runs this commit or a later one, so the deploy is skipped. proceed: staging runs an older commit, or
one on another branch (a hotfix), so the deploy goes on. unknown: what staging runs could not be judged (flyctl is
missing, fails or is silent for STAGING_ORDER_TIMEOUT seconds, 60 by default; an image tag of another kind; a commit
that was never fetched), and the deploy goes on: a deploy is skipped only on proof.
Run in a checkout with the full history. Stdlib only; tests: scripts/tests/test_staging_order.py.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys

COMMIT_TAG = re.compile(r"^[0-9a-f]{7,40}$")
DEFAULT_TIMEOUT = 60.0


def image_tag(info: object) -> str:
    """The Tag of `flyctl image show --json`: one object, or a list whose first row is the app's image."""
    row = info[0] if isinstance(info, list) and info else info
    return str(row.get("Tag") or row.get("tag") or "") if isinstance(row, dict) else ""


def read_image(app: str, timeout: float) -> tuple[object, str]:
    """(the image JSON, '') or (None, why it could not be read). A hung flyctl is killed with anything it started."""
    try:
        proc = subprocess.Popen(
            ["flyctl", "image", "show", "-a", app, "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return None, f"flyctl could not start ({exc.__class__.__name__})"
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return None, f"flyctl image show gave no answer in {timeout:g}s"
    if proc.returncode != 0:
        return None, f"flyctl image show exited {proc.returncode}"
    try:
        return json.loads(out), ""
    except ValueError:
        return None, "flyctl image show printed no JSON"


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def judge(sha: str, tag: str) -> tuple[str, str]:
    if not COMMIT_TAG.match(tag):
        return "unknown", f"staging runs {tag or 'an image with no tag'}, which is not a commit"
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
    sha, app = os.environ.get("SHA", ""), os.environ.get("STG_APP", "")
    if not sha or not app:
        print("staging_order: set SHA and STG_APP", file=sys.stderr)
        return 1
    try:
        timeout = float(os.environ.get("STAGING_ORDER_TIMEOUT") or DEFAULT_TIMEOUT)
    except ValueError:
        timeout = DEFAULT_TIMEOUT
    info, why = read_image(app, timeout)
    state, text = ("unknown", f"what staging runs could not be read: {why}") if why else judge(sha, image_tag(info))
    print(f"state={state}\ntext={text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
