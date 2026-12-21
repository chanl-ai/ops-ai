#!/usr/bin/env python3
"""Refuses a change to what a use case expects unless the pull request says why the expected behaviour changed.

A use case's Then lines are the product's agreed behaviour. A pull request that removes or rewrites one (in a
packages/usecase-bdd/features/**/*.feature file) must carry a line in its body starting with
"Expected behaviour changed:" and saying why. Adding a new Then line needs no reason. A use case is never edited
only to make a run pass; that is the change this check stops quietly happening.

    python3 scripts/check_then_changes.py [--base origin/develop] [--body-file pr-body.md]

With no --body-file it reads the body from PR_BODY, else from `gh pr view`. Exits 1 when a reason is missing.
"""

import argparse
import os
import re
import subprocess
import sys

FEATURES = "packages/usecase-bdd/features"
# The reason must be on the same line: `\s` after the colon would run on to the next line's text.
REASON = re.compile(r"^[ \t]*Expected behaviour changed:[ \t]*\S", re.M)
STEP = re.compile(r"^\s*(Given|When|Then|And|But)\b")


def changed_then_lines(base: str) -> list[str]:
    """Then lines (and the And/But lines that continue them) that the branch removed, as `file: line`."""
    diff = subprocess.run(
        ["git", "diff", "--unified=200", "--merge-base", base, "--", FEATURES],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found, path, keyword = [], "", ""
    for line in diff.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else path
            continue
        if line.startswith("@@"):
            keyword = ""
            continue
        body = line[1:] if line[:1] in "+- " else line
        step = STEP.match(body)
        if step:
            keyword = step.group(1) if step.group(1) in ("Given", "When", "Then") else keyword
        if line.startswith("-") and step and keyword == "Then":
            found.append(f"{path}: {body.strip()}")
    return found


def pr_body(args: argparse.Namespace) -> str:
    if args.body_file:
        return open(args.body_file, encoding="utf8").read()
    if os.environ.get("PR_BODY") is not None:
        return os.environ["PR_BODY"]
    got = subprocess.run(
        ["gh", "pr", "view", "--json", "body", "-q", ".body"], capture_output=True, text=True, check=False
    )
    return got.stdout if got.returncode == 0 else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="origin/develop")
    ap.add_argument("--body-file")
    args = ap.parse_args()
    lines = changed_then_lines(args.base)
    if not lines:
        print("then-changes: no expected behaviour removed or rewritten")
        return 0
    if REASON.search(pr_body(args)):
        print(f"then-changes: {len(lines)} expected line(s) changed, and the pull request says why")
        return 0
    print("then-changes: FAIL these expected lines changed, and the pull request body has no line starting with")
    print('  "Expected behaviour changed:" that says why:')
    for line in lines:
        print(f"  - {line}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
