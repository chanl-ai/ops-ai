#!/usr/bin/env python3
"""Whether a box run for a branch may start, and how many counted runs its pull request gets.

  box_gate.py <branch>        prints the run limit and exits 0, or prints why not and exits 1

Called by scripts/sprite-lane.sh before it takes the box. Two rules, both from data:
- the branch tip must have a green for exactly that sha (an older sha's green does not cover a new commit): a local
  green recorded by scripts/local_verify.py, or, where `make local-verify` cannot run (the Mac), a box run's green: the
  newest `qa #N PASS @<sha>` comment (scripts/qa_batch.py) on the branch's open pull request, from someone with write
  access. A red run, a run for another sha or a missing run is no green;
- a pull request gets 2 counted runs; the limit rises to N when the branch's card has a comment `box-runs: N` written
  by the agent named cl-orch or the owner (a builder's own note counts for nothing). A branch with no card is refused.
  The count itself is kept on the box by scripts/box-lock.sh, which sprite-lane.sh calls next.
develop, main, hotfix/* and dependabot/* need neither the green nor the card (prefixes: push_gate.EXEMPT_PREFIXES).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_verify
import pr_flow
import push_gate

DEFAULT_LIMIT = 2


def sha_of(branch: str) -> str:
    for ref in (branch, f"origin/{branch}"):
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], capture_output=True, text=True, check=False
        )
        if done.returncode == 0:
            return done.stdout.strip()
    return ""


ORCHESTRATOR = "cl-orch"


def orchestrators() -> set[str]:
    """Ids of the identities allowed to raise the limit: the agent named cl-orch (`cl name cl-orch`) and the owner, as
    cl's board lists them."""
    cl = os.environ.get("OPS_CL", "cl")
    done = subprocess.run(
        [cl, "--project", push_gate.PROJECT, "board", "--json"], capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise RuntimeError("cannot read the board from cl")
    try:
        data = json.loads(done.stdout)["data"]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError("cl answered something unreadable") from e
    named = [a["id"] for a in data.get("agents") or [] if str(a.get("name", "")).split(" (")[0] == ORCHESTRATOR]
    owners = [m["id"] for m in data.get("members") or [] if m.get("role") == "owner"]
    return {*named, *owners}


def limit_from(story: dict, allowed: set[str]) -> int:
    """2, or the largest `box-runs: N` from a comment written by an allowed identity."""
    events = story.get("events") or []
    notes = [e.get("note") or "" for e in events if e.get("action") == "comment" and e.get("actor") in allowed]
    asked = [int(m.group(1)) for n in notes if (m := re.match(r"\s*box-runs:\s*(\d+)", n))]
    return max([DEFAULT_LIMIT, *asked])


# The comment `make qa-batch` posts on a pull request for a run that passed (scripts/qa_batch.py pass_comment): its
# first line is `qa #<pull request> PASS @<head9> (...)`. Any other word after the number is a run that did not pass.
BOX_RUN = re.compile(r"qa\s+#(\d+)\s+(\w+)\s+@([0-9a-f]{9,40})\b", re.IGNORECASE)


def box_green(branch: str, sha: str) -> bool:
    """True when a box run recorded a green for exactly `sha` on the branch's open pull request: the newest
    `qa #<n> <state> @<sha>` comment for that commit, written by someone with write access to the repository, says PASS.
    A run for another commit, a run that did not pass, a comment from a stranger, no pull request, or gh or the
    permission lookup failing (an error, no answer within pr_flow.GH_TIMEOUT, no gh installed) all count as no green."""
    gh = push_gate.stand_in("OPS_GH", "gh")
    try:
        done = subprocess.run(
            [gh, "pr", "list", "--head", branch, "--state", "open", "--json", "number,comments"],
            capture_output=True,
            text=True,
            check=False,
            timeout=pr_flow.GH_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if done.returncode:
        return False
    try:
        pulls = json.loads(done.stdout)
    except ValueError:
        return False
    writes: dict[str, bool] = {}
    for pr in pulls if isinstance(pulls, list) else []:
        newest = ""
        for comment in sorted(pr.get("comments") or [], key=lambda c: str(c.get("createdAt") or "")):
            found = BOX_RUN.match((comment.get("body") or "").strip())
            if not found or int(found.group(1)) != pr.get("number") or not sha.startswith(found.group(3).lower()):
                continue
            who = str((comment.get("author") or {}).get("login") or "")
            if who not in writes:
                writes[who] = bool(who) and pr_flow.permission_of(who) in pr_flow.WRITERS
            if writes[who]:
                newest = found.group(2).upper()
        if newest == "PASS":
            return True
    return False


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    branch = argv[1]
    # hotfix/* and dependabot/* pass every gate; push_gate.py names the prefixes, so the rule is written once.
    if branch in ("develop", "main") or push_gate.exempt(branch):
        print(DEFAULT_LIMIT)
        return 0
    sha = sha_of(branch)
    if not sha or not (local_verify.has_green(sha) or box_green(branch, sha)):
        print(
            f"box_gate: no local green for {branch}@{sha[:9] or '?'}; run `make local-verify` on this exact commit "
            "(or a box run must have passed it: a `qa #N PASS @<sha>` comment on the pull request)",
            file=sys.stderr,
        )
        return 1
    card = push_gate.card_for(branch)
    if not card:
        print(push_gate.EXIT_NO_CARD.format(b=branch), file=sys.stderr)
        return 1
    try:
        story = push_gate.cl_story(card)
        # The board (large) is read only when a `box-runs:` comment exists to check the author of.
        asked = any(re.match(r"\s*box-runs:", e.get("note") or "") for e in story.get("events") or [])
        print(limit_from(story, orchestrators() if asked else set()))
    except RuntimeError as e:
        print(f"box_gate: refused, {e}; the run limit comes from the card", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
