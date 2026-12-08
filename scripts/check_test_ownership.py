#!/usr/bin/env python3
"""Test ownership: builders never edit tests; a separate test agent writes the failing tests before the code.

  check_test_ownership.py commit --message FILE
      the commit-msg check, on the staged paths:
      - a commit that touches test paths and product paths is refused;
      - a test commit lists its failure modes, one `fails-when: ...` line each, and holds at most 5, 10 or 15 new
        tests for a `size: small|medium|large` line (small when absent); more needs a `budget-reason: ...` line.
  check_test_ownership.py ship --base REF --head REF --log PUSH_LOG [--human NAME]
      the pull-request check: a commit that touches test paths is refused when its author agent (read from the push
      log by full sha) also wrote a commit that touches product paths, when it has no push log entry, or when its
      author is the human fallback name a gateway writes while no agent name is set. A missing log skips the check.
  check_test_ownership.py --self-test

Test paths: tests/, test_*.py, *.test.ts, *.spec.ts, docs/usecases/**/scripts/*, conftest.py, fixtures. Documents and
changelog fragments are neither test nor product paths.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|e2e|fixtures?)/|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]*\.py$|(^|/)conftest\.py$"
    r"|^docs/usecases/(.+/)?scripts/[^/]+$"
)
NEUTRAL = re.compile(r"^(docs/|changelog/)|\.md$")
NEW_TEST = re.compile(r"^\+\s*(async def test_|def test_|it\(|test\()")
BUDGET = {"small": 5, "medium": 10, "large": 15}


def is_test(path: str) -> bool:
    return bool(TEST_PATH.search(path))


def is_product(path: str) -> bool:
    return not is_test(path) and not NEUTRAL.search(path)


Change = tuple[str, list[str]]  # git --name-status: ("D", [path]) or ("R100", [old, new])


def commit_problems(message: str, changes: list[Change], added_lines: list[str]) -> list[str]:
    lines = [ln for ln in message.splitlines() if not ln.startswith("#")]
    subject = lines[0].strip() if lines else ""
    if subject.startswith("Merge "):
        return []
    paths = [p for _, ps in changes for p in ps]
    tests = [p for p in paths if is_test(p)]
    product = [p for p in paths if is_product(p)]
    if not tests:
        return []
    if product:
        return [
            f"commit mixes test paths and product paths ({tests[0]} with {product[0]}); a separate test agent "
            "commits the failing tests first, the builder commits the code after"
        ]
    if subject.startswith(('Revert "', "fixup! ")):
        return []
    out: list[str] = []
    deletes_only = all(st == "D" for st, ps in changes if any(is_test(p) for p in ps))
    if deletes_only:
        if not any(re.match(r"delete-reason: \S", ln) for ln in lines):
            out.append("a commit that only deletes tests says why in a `delete-reason: ...` line")
        return out
    modes = [ln for ln in lines if re.match(r"fails-when: \S", ln)]
    if not modes:
        out.append("a test commit lists its failure modes, one `fails-when: ...` line each")
    size = next((m[1] for ln in lines if (m := re.match(r"size: (small|medium|large)\s*$", ln))), "small")
    count = sum(1 for ln in added_lines if NEW_TEST.match(ln))
    if count > BUDGET[size] and not any(re.match(r"budget-reason: \S", ln) for ln in lines):
        out.append(f"{count} new tests is over the {size} budget of {BUDGET[size]}; add a `budget-reason: ...` line")
    return out


def ship_problems(commits: list[tuple[str, list[str]]], log: list[dict[str, str]], human: str) -> list[str]:
    agents = {e["sha"]: e.get("agent", "") for e in log if e.get("verb") == "commit" and e.get("sha")}
    out: list[str] = []
    builders: set[str] = set()
    for sha, paths in commits:
        if not any(is_product(p) for p in paths):
            continue
        author = agents.get(sha)
        if author in (None, "", "unknown", human):
            # An unnamed product author could be the test agent too, so no test commit on the branch can be cleared.
            out.append(f"{sha[:9]} touches product paths and its author is unidentified; set GW_AGENT")
        else:
            builders.add(author)
    for sha, paths in commits:
        if not any(is_test(p) for p in paths):
            continue
        agent = agents.get(sha)
        if agent is None:
            out.append(
                f"{sha[:9]} touches test paths and has no push-log entry (a rebased or amended commit has none); "
                "commit it again through the gateway as the test agent"
            )
        elif agent in ("", "unknown", human):
            out.append(
                f"{sha[:9]} touches test paths and its author is unidentified ({agent or 'blank'}); set GW_AGENT"
            )
        elif agent in builders:
            out.append(f"{sha[:9]} touches test paths and its author {agent} also wrote product code on this branch")
    return out


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def name_status(text: str) -> list[Change]:
    """`git diff --name-status` rows; a rename or copy lists both paths."""
    rows = [ln.split("\t") for ln in text.splitlines() if ln.strip()]
    return [(r[0], r[1:]) for r in rows]


def run_commit(message_file: str) -> int:
    message = Path(message_file).read_text(encoding="utf-8")
    changes = name_status(git("diff", "--cached", "-M", "--name-status", "HEAD"))
    added = [ln for ln in git("diff", "--cached", "-U0", "HEAD").splitlines() if ln.startswith("+")]
    problems = commit_problems(message, changes, added)
    for p in problems:
        print(f"test ownership: {p}", file=sys.stderr)
    return 1 if problems else 0


def run_ship(base: str, head: str, log_path: str, human: str) -> int:
    path = Path(log_path)
    if not path.is_file():
        print(f"test ownership: no push log at {log_path}; author agents cannot be read, so the ship is refused")
        return 1
    log = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    commits = [
        (
            sha,
            [
                p
                for _, ps in name_status(git("diff-tree", "--no-commit-id", "-M", "--name-status", "-r", "--root", sha))
                for p in ps
            ],
        )
        for sha in git("rev-list", "--no-merges", f"{base}..{head}").split()
    ]
    problems = ship_problems(commits, log, human)
    for p in problems:
        print(f"test ownership: {p}")
    return 1 if problems else 0


def self_test() -> int:
    t, src = ("A", ["services/x/tests/test_a.py"]), ("M", ["services/x/src/a.py"])
    mixed = commit_problems("feat(x): a\n", [t, src], [])
    bare = commit_problems("test(x): a\n", [t], [])
    ok = commit_problems("test(x): a\n\nfails-when: a\n", [t], ["+def test_a():"])
    docs = commit_problems("docs(x): a\n", [("M", ["docs/a.md"])], [])
    ship = ship_problems([("a" * 40, ["tests/test_a.py"])], [{"verb": "commit", "sha": "a" * 40, "agent": "t"}], "me")
    good = [mixed, bare, not ok, not docs, not ship]
    print("self-test: " + ("ok" if all(good) else f"FAILED {good}"))
    return 0 if all(good) else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("commit")
    c.add_argument("--message", required=True)
    s = sub.add_parser("ship")
    s.add_argument("--base", required=True)
    s.add_argument("--head", default="HEAD")
    s.add_argument("--log", required=True)
    s.add_argument("--human", default=os.environ.get("USER", ""))
    args = ap.parse_args(argv)
    return run_commit(args.message) if args.cmd == "commit" else run_ship(args.base, args.head, args.log, args.human)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
