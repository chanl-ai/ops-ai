#!/usr/bin/env python3
"""One review per change, in the builder's lane, before the push.

`review` hands a fresh reviewer the diff against origin/develop (it may also read the checkout and run the touched
tests) and records a PASS under the git common directory, so every worktree of the clone shares it. `status` turns a
PASS for the current head into a GitHub commit status after the push. A branch gets two review rounds; the third run
without a PASS exits 2.

  lane_review.py review     exit 0 PASS, 1 CHANGES or a refusal, 2 rounds used up
  lane_review.py status     exit 0 status written (or printed with --dry), 1 no record for the head sha

LANE_REVIEW_CMD replaces the claude call (tests); the diff arrives on its stdin, the prompt in LANE_REVIEW_PROMPT.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

BASE_REF = "origin/develop"
MAX_ROUNDS = 2
PROMPT = (
    "You have this diff and the whole checkout: read any file and run the tests the change touches. You have no "
    "card, no plan and no builder notes. Review the change for defects. List each defect as "
    "`file:line problem (blocker|should|nit)`, one per line. End with a last line that is exactly PASS "
    "(no blocker) or CHANGES (at least one blocker or should)."
)


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        sys.exit(f"lane-review: git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def folder() -> Path:
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "lane-review"


def branch_key() -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", git("rev-parse", "--abbrev-ref", "HEAD"))


def verdict_of(text: str) -> str:
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    return lines[-1] if lines and lines[-1] in ("PASS", "CHANGES") else "CHANGES"


def reviewer_command(model: str) -> list[str]:
    override = os.environ.get("LANE_REVIEW_CMD")
    if override:
        return shlex.split(override)
    return ["claude", "-p", PROMPT, "--agent", "ops-code-reviewer", "--model", model]


def review() -> int:
    if git("status", "--porcelain"):
        print("lane-review: the tree is dirty; commit or remove the changes first", file=sys.stderr)
        return 1
    rounds_file = folder() / "rounds" / branch_key()
    rounds = int(rounds_file.read_text()) if rounds_file.exists() else 0
    if rounds >= MAX_ROUNDS:
        print("lane-review: two review rounds used; hand the card back", file=sys.stderr)
        return 2
    head = git("rev-parse", "HEAD")
    diff = git("diff", git("merge-base", BASE_REF, "HEAD"), "HEAD")
    if not diff:
        print(f"lane-review: no changes against {BASE_REF}", file=sys.stderr)
        return 1
    rounds_file.parent.mkdir(parents=True, exist_ok=True)
    rounds_file.write_text(str(rounds + 1))
    model = os.environ.get("LANE_REVIEW_MODEL") or "sonnet"
    env = {**os.environ, "LANE_REVIEW_PROMPT": PROMPT}
    done = subprocess.run(reviewer_command(model), input=diff, capture_output=True, text=True, env=env, check=False)
    print(done.stdout, end="" if done.stdout.endswith("\n") else "\n")
    if done.returncode != 0:
        print(f"lane-review: the reviewer exited {done.returncode}: {done.stderr.strip()}", file=sys.stderr)
        return 1
    verdict = verdict_of(done.stdout)
    if verdict != "PASS":
        return 1
    record = {
        "sha": head,
        "verdict": verdict,
        "model": model,
        "time": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "findings": done.stdout.strip(),
    }
    (folder() / head).write_text(json.dumps(record, indent=2) + "\n")
    rounds_file.unlink()
    return 0


def status(dry: bool) -> int:
    head = git("rev-parse", "HEAD")
    record = folder() / head
    if not record.exists():
        print(f"lane-review-status: no PASS record for {head}; run make lane-review first", file=sys.stderr)
        return 1
    try:
        data = json.loads(record.read_text())
    except ValueError:
        data = {}
    if data.get("verdict") != "PASS" or data.get("sha") != head:
        print(f"lane-review-status: the record is not a PASS for {head}; run make lane-review again", file=sys.stderr)
        return 1
    model = data.get("model", "unknown")
    call = [
        "gh", "api", f"repos/{{owner}}/{{repo}}/statuses/{head}",
        "-f", "state=success", "-f", "context=review", "-f", f"description=lane review PASS {model}",
    ]  # fmt: skip
    if dry:
        print(" ".join(shlex.quote(part) for part in call))
        return 0
    return subprocess.run(call, check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("review", "status"))
    parser.add_argument("--dry", action="store_true", help="status: print the gh call instead of making it")
    args = parser.parse_args()
    return review() if args.command == "review" else status(args.dry)


if __name__ == "__main__":
    sys.exit(main())
