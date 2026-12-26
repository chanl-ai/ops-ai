"""Refuse a PASS comment that leaves out what R-WALK-17 asks of a review.

  python3 scripts/pass_check.py --pr N [--repo chanl-ai/ops-ai]
  python3 scripts/pass_check.py --pr N --json <file>     # `gh pr view` JSON from a file (tests)

Reads the latest comment that starts with PASS and prints one line per missing piece; exit 1 when any is missing.

The format a reviewer copies (R-WALK-17, config/pm/rules/walks-and-qa.md in the hub):

  PASS on <head sha, 9 characters or more>.

  Criteria, each with its evidence:
  - <criterion 1>: what proves it, who ran it.
  - <criterion 2>: ...

  red: <the failing output the reviewer saw with the fix off>
  walk: <role and head walked>          (only when the diff touches a screen or an access path)

The number of criteria expected is the count of numbered or checkbox lines in the pull request body; with none,
one bullet is the minimum.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import TypedDict, cast

WALK_PATHS = re.compile(r"^(apps/console/|apps/embed/)|ops_access|ops_policy|tools-service/.*policy\.py$")
HEX = re.compile(r"\b[0-9a-f]{7,40}\b")
BULLET = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+\S")
LISTED = re.compile(r"^\s*(?:\d+[.)]|[-*]\s+\[[ xX]\])\s+\S")


class Comment(TypedDict):
    body: str


class PrFile(TypedDict):
    path: str


class Pr(TypedDict):
    """The fields of `gh pr view --json comments,headRefOid,files,body` this check reads."""

    headRefOid: str
    body: str
    comments: list[Comment]
    files: list[PrFile]


def check(pr: Pr) -> list[str]:
    head = pr["headRefOid"]
    passes = [c["body"] for c in pr["comments"] if c["body"].lstrip().startswith("PASS")]
    if not passes:
        return ["no comment starting with PASS"]
    lines = passes[-1].lstrip().splitlines()
    problems: list[str] = []

    named = HEX.findall(lines[0].lower())
    if not named:
        problems.append(f"the PASS names no head sha; the head is {head[:9]}")
    elif not any(head.startswith(sha) for sha in named):
        problems.append(f"the PASS is on {named[0]}, the head is {head[:9]}: re-review commits since {named[0]}")

    expected = max(1, sum(1 for line in pr["body"].splitlines() if LISTED.match(line)))
    found, in_section = 0, False
    for line in lines[1:]:
        if re.match(r"^criteria\b", line.strip(), re.I):
            in_section = True
        elif not line.strip():
            in_section = False
        elif in_section and BULLET.match(line):
            found += 1
    if found < expected:
        problems.append(f"criteria: found {found} of {expected} evidence bullets under a 'Criteria' line")

    if not any(re.match(r"^\s*red:\s*\S", line) for line in lines):
        problems.append("no 'red:' line showing the failing output the reviewer ran")

    touched = [f["path"] for f in pr["files"] if WALK_PATHS.search(f["path"])]
    if touched and not any(re.match(r"^\s*walk:\s*\S", line) for line in lines):
        problems.append(f"no 'walk:' line, and the diff touches {touched[0]}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pr", required=True)
    ap.add_argument("--repo", default="chanl-ai/ops-ai")
    ap.add_argument("--json", help="read `gh pr view` JSON from this file instead of calling gh")
    args = ap.parse_args()
    if args.json:
        with open(args.json) as f:
            pr = cast("Pr", json.load(f))
    else:
        fields = "comments,headRefOid,files,body"
        out = subprocess.run(
            ["gh", "pr", "view", args.pr, "-R", args.repo, "--json", fields],
            capture_output=True,
            text=True,
            check=False,
        )
        if out.returncode:
            print(f"pass_check: gh failed: {out.stderr.strip()}", file=sys.stderr)
            return 2
        pr = cast("Pr", json.loads(out.stdout))
    problems = check(pr)
    for p in problems:
        print(f"refused: {p}")
    if not problems:
        print(f"ok: PASS names head {pr['headRefOid'][:9]} with evidence")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
