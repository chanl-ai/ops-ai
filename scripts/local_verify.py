#!/usr/bin/env python3
"""Local checks before a push, and the record of their green.

  local_verify.py run [--base origin/develop] [--routes /a /b] [--dry]   run the checks for this branch's diff, record
  the sha
  local_verify.py check <sha>                                             exit 0 when a green is recorded for exactly
  that sha
(the cases are in scripts/tests/test_local_verify.py)

A green record is a file under <git common dir>/local-green/<sha>, shared by every worktree of the clone and never
pushed.
`run` refuses a dirty tree, so the record is for the committed content. It runs:
- every diff: `make test` (the tests the diff touches);
- a diff outside apps/console and apps/embed: test-first order (the first commit that changes non-test source comes
  after
  a commit that changes only tests and whose message holds a `Red:` line);
- the use cases `scripts/ci_usecases.py pick` names, in parallel (`make usecase-batch`);
- a diff in the console: `ui_walk.mjs` on --routes at 1440 and 390 wide on the local stack (`make agent-ui-walk`). A
  console
  diff with no routes, or a walk without the 390 width, records nothing.
scripts/box_gate.py does not read the record: this command runs uv, which re-points the shared .venv at the lane, so the
box gate reads a `ci-ok` run or a logged `ci-local` pass instead.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

CONSOLE = ("apps/console/", "apps/embed/")
DOC_ONLY = re.compile(r"(^docs/|\.md$|^changelog/)")
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]*$|\.(test|spec)\.[jt]sx?$|^docs/usecases/")


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def is_console(path: str) -> bool:
    return path.startswith(CONSOLE)


def is_test(path: str) -> bool:
    return bool(TEST_PATH.search(path))


def test_first_problem(commits: list[tuple[str, list[str], str]]) -> str:
    """commits: oldest first, (sha, files, message). Empty when tests come first or no non-test source changed."""
    red_seen = False
    for sha, files, message in commits:
        source = [f for f in files if not is_test(f) and not is_console(f) and not DOC_ONLY.search(f)]
        if source and not red_seen:
            return (
                f"commit {sha[:9]} changes {source[0]} before any test-only commit with a `Red:` line; "
                "write the failing test first, commit it with the red output, then the fix"
            )
        if files and all(is_test(f) for f in files) and re.search(r"^Red:", message, re.M):
            red_seen = True
    return ""


def finish_problem(console_diff: bool, widths: list[int], failed: list[str]) -> str:
    """Why a run may not be recorded, or empty."""
    if failed:
        return "red: " + ", ".join(failed)
    if console_diff and 390 not in widths:
        return "the diff changes the console and the layout walk did not run at 390 wide (pass --routes)"
    return ""


def green_dir() -> Path:
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")) / "local-green"


def record(sha: str, layers: list[str], widths: list[int]) -> None:
    d = green_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / sha).write_text(json.dumps({"sha": sha, "layers": layers, "widths": widths, "at": int(time.time())}) + "\n")


def has_green(sha: str, directory: Path | None = None) -> bool:
    return (((directory or green_dir()) / sha).is_file()) and len(sha) == 40


def sh(cmd: list[str]) -> int:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False).returncode


def run(base: str, routes: list[str], dry: bool) -> int:
    if git("status", "--porcelain"):
        print("local_verify: the tree has uncommitted changes; commit them, then run again", file=sys.stderr)
        return 1
    head = git("rev-parse", "HEAD")
    mb = git("merge-base", base, "HEAD") or base
    files = git("diff", "--name-only", f"{mb}..HEAD").splitlines()
    console_diff = any(is_console(f) for f in files)
    layers = ["tests"]
    failed: list[str] = []
    widths: list[int] = []
    if any(not is_console(f) and not is_test(f) and not DOC_ONLY.search(f) for f in files):
        shas = git("rev-list", "--reverse", f"{mb}..HEAD").splitlines()
        commits = [
            (
                s,
                git("diff-tree", "--no-commit-id", "--name-only", "-r", s).splitlines(),
                git("log", "-1", "--format=%B", s),
            )
            for s in shas
        ]
        problem = test_first_problem(commits)
        if problem:
            print(f"local_verify: {problem}", file=sys.stderr)
            return 1
    if console_diff and not routes:
        print(
            "local_verify: the diff changes the console; name the changed routes (make local-verify ROUTES='/a /b')",
            file=sys.stderr,
        )
        return 1
    if dry:
        print(f"local_verify: dry run, files={len(files)} console={console_diff}")
        return 0
    if sh(["make", "test"]):
        failed.append("tests")
    picks = [
        ln
        for ln in subprocess.run(
            [sys.executable, "scripts/ci_usecases.py", "pick", "--base", base, "--head", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        if re.fullmatch(r"uc-\d+(:\w+)?", ln)
    ]
    if picks:
        layers.append("usecases")
        if sh(["make", "usecase-batch", f"UCS={' '.join(picks)}"]):
            failed.append("use cases")
    if console_diff:
        layers.append("layout")
        if sh(["make", "agent-ui-walk", f"ROUTES={' '.join(routes)}", "WIDTHS=1440,390"]):
            failed.append("layout walk")
        else:
            widths = [1440, 390]
    problem = finish_problem(console_diff, widths, failed)
    if problem:
        print(f"local_verify: nothing recorded, {problem}", file=sys.stderr)
        return 1
    record(head, layers, widths)
    print(f"local_verify: green recorded for {head[:9]} ({', '.join(layers)})")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--base", default="origin/develop")
    r.add_argument("--routes", nargs="*", default=[])
    r.add_argument("--dry", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("sha")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        return run(a.base, a.routes, a.dry)
    return 0 if has_green(a.sha) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
