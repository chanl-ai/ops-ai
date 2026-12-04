#!/usr/bin/env python3
"""Whether a box run for a branch may start, and how many counted runs its pull request gets.

  box_gate.py <branch>        prints the run limit and exits 0, or prints why not and exits 1

Called by scripts/sprite-lane.sh before it takes the box. Two rules, both from data:
- the branch tip must have a local green recorded by scripts/local_verify.py for exactly that sha (an older sha's green
  does not cover a new commit);
- a pull request gets 2 counted runs; the limit rises to N when the branch's card has a comment `box-runs: N` (the
  orchestrator's note). The count itself is kept on the box by scripts/box-lock.sh, which sprite-lane.sh calls next.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_verify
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


def limit_from(story: dict) -> int:
    notes = [e.get("note") or "" for e in story.get("events") or [] if e.get("action") == "comment"]
    asked = [int(m.group(1)) for n in notes if (m := re.match(r"\s*box-runs:\s*(\d+)", n))]
    return max([DEFAULT_LIMIT, *asked])


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    branch = argv[1]
    if branch in ("develop", "main"):
        print(DEFAULT_LIMIT)
        return 0
    sha = sha_of(branch)
    if not sha or not local_verify.has_green(sha):
        print(
            f"box_gate: no local green for {branch}@{sha[:9] or '?'}; run `make local-verify` on this exact commit",
            file=sys.stderr,
        )
        return 1
    card = push_gate.card_for(branch)
    if not card:
        print(DEFAULT_LIMIT)
        return 0
    try:
        print(limit_from(push_gate.cl_story(card)))
    except RuntimeError as e:
        print(f"box_gate: refused, {e}; the run limit comes from the card", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
