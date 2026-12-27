#!/usr/bin/env python3
"""Whether a box run for a branch may start, and how many counted runs its pull request gets.

  box_gate.py <branch> [<sha>]   prints the run limit and exits 0, or prints why not and exits 1

Called by scripts/sprite-lane.sh before it takes the box, with the sha it has just resolved from the branch (without
one, the branch's tip is read here). Two rules, all from data; none of them runs uv, so a lane never re-points the
shared .venv at its own sources to get through the gate:
- the sha must have a green for exactly that commit (an older sha's green does not cover a new commit): a full
  `make ci-local` pass logged in walks.log (scripts/walk_log.py), or GitHub's newest `ci-ok` check run of the sha with
  conclusion success (pr_flow.ci_ok, the reader scripts/pr_status.py shares: a pull request's CI leaves one, and only a
  ready pull request runs it). A red or unfinished run, a run for another sha or a missing run is no green. Neither a
  `make local-verify` run nor a box run's `qa #N PASS` comment is read;
- a pull request gets 2 counted runs; the limit rises to N when the branch's card has a comment `box-runs: N` written
  by the orchestrator seat's agent id (ORCHESTRATOR_SEATS, and only with "Decided YYYY-MM-DD" in it) or the owner;
  a builder's own note counts for nothing, even
  from an agent that carries the seat's name, and the gate says on stderr that it ignored one. A branch with no card,
  or a cl that cannot be read, gets the default limit and a `warning:` line (cl is a helper, never a blocker).
  The count itself is kept on the box by scripts/box-lock.sh, which sprite-lane.sh calls next.
The gate does not ask where origin/<branch> is: sprite-lane.sh gives the box this sha and the box fetches exactly it, so
the green belongs to what runs even when the branch on origin has moved on (the generated-commit job pushes to a pull
request's branch). A sha no remote-tracking branch holds (`git branch -r --contains`) is refused here, before a run is
counted, because the box would fail to fetch it from origin.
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
import pr_flow
import push_gate
import walk_log

DEFAULT_LIMIT = 2


def sha_of(branch: str) -> str:
    for ref in (branch, f"origin/{branch}"):
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], capture_output=True, text=True, check=False
        )
        if done.returncode == 0:
            return done.stdout.strip()
    return ""


# The orchestrator seat's agent id, with the name its session is shown under (decided 2026-12-18). Ids are matched,
# never names: cl lets any session carry any name, so a builder called housekeeper would otherwise raise its own
# limit. This list goes once cl lists the seat's holder on the board.
ORCHESTRATOR_SEATS = {"agent-fece22b7-ffba-4bfb-ac34-e5980692c009": "housekeeper"}
# A seat's note counts only when it records the decision with its date (decided 2026-12-19); the owner's always counts.
DATED = re.compile(r"\bDecided \d{4}-\d{2}-\d{2}\b")


def raises(event: dict, allowed: set[str]) -> bool:
    """Whether a `box-runs: N` comment may raise the limit: an allowed writer, and from a seat a dated decision."""
    actor, note = event.get("actor"), event.get("note") or ""
    return actor in allowed and (actor not in ORCHESTRATOR_SEATS or bool(DATED.search(note)))


def orchestrators() -> set[str]:
    """Ids of the identities allowed to raise the limit: the orchestrator seat's id and the owner, as cl's board lists
    members."""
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
    owners = [m["id"] for m in data.get("members") or [] if m.get("role") == "owner"]
    return {*ORCHESTRATOR_SEATS, *owners}


def limit_from(story: dict, allowed: set[str]) -> int:
    """2, or the largest `box-runs: N` from a comment written by an allowed identity."""
    events = story.get("events") or []
    notes = [e.get("note") or "" for e in events if e.get("action") == "comment" and raises(e, allowed)]
    asked = [int(m.group(1)) for n in notes if (m := re.match(r"\s*box-runs:\s*(\d+)", n))]
    return max([DEFAULT_LIMIT, *asked])


def ignored_notes(story: dict, allowed: set[str]) -> int:
    """How many `box-runs: N` comments may not raise the limit: the writer may not, or a seat gave no dated decision."""
    events = story.get("events") or []
    return sum(
        1
        for e in events
        if e.get("action") == "comment"
        and not raises(e, allowed)
        and re.match(r"\s*box-runs:\s*\d+", e.get("note") or "")
    )


def ci_local_green(sha: str) -> bool:
    """True when the newest `ci-local <sha9>` line in walks.log is a pass (`make ci-local` writes it, walk_log.py reads
    it). An unreadable log is no green: walk_log exits on one, which is no answer for a gate."""
    try:
        return walk_log.ci_passed(walk_log.lines("."), sha[:9])
    except SystemExit:
        return False


def ci_ok_green(sha: str) -> bool:
    """True when GitHub's newest `ci-ok` check run of exactly `sha` concluded success (pr_flow.ci_ok). Every failure,
    hang and odd answer reads as no green there: pr_flow.ci_ok returns "" for them, and "" is not `success`."""
    gh = push_gate.stand_in("OPS_GH", "gh")
    return pr_flow.ci_ok(sha, os.environ.get("GITHUB_REPOSITORY") or "{owner}/{repo}", gh) == "success"


def on_a_remote_branch(sha: str) -> bool:
    """True when a remote-tracking branch holds `sha`: the box fetches the commit from origin. A git that cannot say
    (an unknown commit) is no."""
    done = subprocess.run(["git", "branch", "-r", "--contains", sha], capture_output=True, text=True, check=False)
    return done.returncode == 0 and bool(done.stdout.strip())


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or (len(argv) == 3 and not re.fullmatch(r"[0-9a-f]{40}", argv[2])):
        print(__doc__, file=sys.stderr)
        return 2
    branch = argv[1]
    # hotfix/* and dependabot/* pass every gate; push_gate.py names the prefixes, so the rule is written once.
    if branch in ("develop", "main") or push_gate.exempt(branch):
        print(DEFAULT_LIMIT)
        return 0
    sha = argv[2] if len(argv) == 3 else sha_of(branch)
    if not sha or not (ci_local_green(sha) or ci_ok_green(sha)):
        print(
            f"box_gate: no green for {branch}@{sha[:9] or '?'}; it needs a green `ci-ok` run on GitHub for this exact "
            "commit (mark a pull request ready and let its CI finish), or a `make ci-local` pass logged here",
            file=sys.stderr,
        )
        return 1
    if not on_a_remote_branch(sha):
        print(
            f"box_gate: {branch}@{sha[:9]} is on no remote branch; push it (or git fetch, if it was pushed from "
            "elsewhere), because the box fetches that commit from origin",
            file=sys.stderr,
        )
        return 1
    # cl is a helper, never a blocker (decided 2026-12-21): with no card link, or a cl that cannot be read, there is no
    # `box-runs:` note to read, so the default limit applies and a warning says why. The green above stays the gate.
    card = push_gate.card_for(branch)
    if not card:
        print(DEFAULT_LIMIT)
        print(
            f"warning: box_gate: branch {branch} has no card link, so the run limit is {DEFAULT_LIMIT}; "
            f"run `scripts/lane.sh --set-card {branch} <card id>` to read a `box-runs:` note",
            file=sys.stderr,
        )
        return 0
    try:
        story = push_gate.cl_story(card)
        # The board (large) is read only when a `box-runs:` comment exists to check the author of.
        asked = any(re.match(r"\s*box-runs:", e.get("note") or "") for e in story.get("events") or [])
        allowed = orchestrators() if asked else set()
        print(limit_from(story, allowed))
        if ignored_notes(story, allowed):
            print(
                "box_gate: a box-runs note was ignored; only a note from the orchestrator seat "
                f"({', '.join(f'{name} {seat}' for seat, name in ORCHESTRATOR_SEATS.items())}, with a line "
                "Decided YYYY-MM-DD) or the owner raises the run limit",
                file=sys.stderr,
            )
    except (RuntimeError, AttributeError, KeyError, TypeError, ValueError) as e:
        # A RuntimeError names what failed; the others are an answer in bytes or a shape this gate does not know.
        why = str(e) if isinstance(e, RuntimeError) else f"cl's answer is unreadable ({type(e).__name__})"
        print(DEFAULT_LIMIT)
        print(
            f"warning: box_gate: {why}; the run limit is {DEFAULT_LIMIT}, the default, until cl answers",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
