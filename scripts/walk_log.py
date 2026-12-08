#!/usr/bin/env python3
"""The one store of walk lines, and the pre-push gate that reads it.

A lane branch is pushed, or marked ready, only after a local walk of that exact commit is logged. The store is
<git common dir>/walks.log: shared by every lane tree and the main checkout (like lanes.tsv), never
committed. Four kinds of line, in time order:

  walk <sha9> clean|dirty pass|fail <journey>     written by `make walk-log`, by the builder's lane-walker and by pm
  ci-local <sha9> pass|fail                       written by `make ci-local` after a full run of a clean tree
  push <branch> <sha9>                          written by the pre-push hook for each push it let through
  skip <branch> <sha9> <reason>                   written for each WALK_SKIP override

  walk_log.py log --sha S --result pass|fail --journey J [--tree DIR]   append a walk line
  walk_log.py has --sha S [--tree DIR]                                  exit 0 when S has a clean pass line
  walk_log.py ci-log --sha S --rc N [--partial] [--tree DIR]   append a ci-local line (none: partial run, dirty tree)
  walk_log.py ci-has --sha S [--tree DIR]                      exit 0 when S's latest ci-local line is pass
  walk_log.py gate --branch B --sha S --since X [--tree DIR]            the pre-push check; exit 1 refuses
  walk_log.py record --branch B --sha S [--tree DIR]                    count one allowed push
  walk_log.py --self-test

Exempt from the gate: dependabot branches, and a diff that touches only .github/, docs/ or *.md. The one override is
WALK_SKIP="<reason>" git push; it writes a catch line to pm's log (WALK_PM_LOG names another command, for tests).
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

MAX_PUSHES = 2  # the third push since the last walk is refused


def git(tree: str, *args: str) -> str:
    done = subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def store(tree: str) -> Path:
    common = git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        sys.exit(f"walk-log: {tree} is not a git tree")
    return Path(common) / "walks.log"


def lines(tree: str) -> list[str]:
    path = store(tree)
    try:
        return path.read_text().splitlines() if path.exists() else []
    except (OSError, UnicodeDecodeError):
        sys.exit(f'pre-push: walks.log unreadable at {path}; fix or remove it, or use WALK_SKIP="<reason>" git push')


def append(tree: str, line: str) -> None:
    with store(tree).open("a") as f:
        f.write(line + "\n")


def walked(rows: list[str], sha9: str) -> int:
    """Index of the last clean passing walk line of sha9, or -1."""
    prefix = f"walk {sha9} clean pass"
    hits = [i for i, row in enumerate(rows) if row == prefix or row.startswith(prefix + " ")]
    return hits[-1] if hits else -1


def exempt(branch: str, files: list[str]) -> bool:
    if branch.startswith("dependabot/"):
        return True
    return all(f.startswith((".github/", "docs/")) or f.endswith(".md") for f in files)


def refusal(sha9: str, branch: str, why: str) -> str:
    return (
        f"pre-push: {why}\n"
        f"  Walk this exact commit, then log it, then push once:\n"
        f'    1. make agent-ui-walk ROUTES="<changed routes>" STATES=1   (and the card\'s use cases) on {sha9}\n'
        f"    2. make walk-log SHA={sha9} RESULT=pass JOURNEY=<journey>\n"
        f"    3. git push\n"
        f'  Skipping is logged and counted: WALK_SKIP="<reason>" git push  ({branch})'
    )


def cmd_log(a: argparse.Namespace) -> int:
    tree = a.tree
    sha = git(tree, "rev-parse", a.sha)
    if not sha:
        print(f"walk-log: {a.sha} is not a commit in {tree}", file=sys.stderr)
        return 2
    head = git(tree, "rev-parse", "HEAD")
    if head != sha:
        print(f"walk-log: {tree} is at {head[:9]}, not {sha[:9]}; walk the tree at the commit you log", file=sys.stderr)
        return 2
    dirty = bool(git(tree, "status", "--porcelain", "--untracked-files=no"))
    line = f"walk {sha[:9]} {'dirty' if dirty else 'clean'} {a.result} {a.journey}"
    append(tree, line)
    print(line)
    return 0


def cmd_ci_log(a: argparse.Namespace) -> int:
    tree = a.tree
    sha = git(tree, "rev-parse", a.sha)
    if not sha:
        print(f"ci-log: {a.sha} is not a commit in {tree}", file=sys.stderr)
        return 2
    if a.partial:
        print("ci-local: a partial run (JOB, PLAN, RERUN or SHARDS), not logged")
        return 0
    if git(tree, "rev-parse", "HEAD") != sha or git(tree, "status", "--porcelain", "--untracked-files=no"):
        print(f"ci-local: the tree is not clean at {sha[:9]}, not logged")
        return 0
    line = f"ci-local {sha[:9]} {'pass' if a.rc == 0 else 'fail'}"
    append(tree, line)
    print(line)
    return 0


def ci_passed(rows: list[str], sha9: str) -> bool:
    mine = [row for row in rows if row.startswith(f"ci-local {sha9} ")]
    return bool(mine) and mine[-1] == f"ci-local {sha9} pass"


def cmd_ci_has(a: argparse.Namespace) -> int:
    sha9 = git(a.tree, "rev-parse", a.sha)[:9] or a.sha[:9]
    if ci_passed(lines(a.tree), sha9):
        return 0
    print(
        f"no ci-local pass of {sha9} is logged; run make ci-local in a clean tree at that commit "
        "(a full run, no JOB, PLAN, RERUN or SHARDS), then try again"
    )
    return 1


def cmd_has(a: argparse.Namespace) -> int:
    sha9 = git(a.tree, "rev-parse", a.sha)[:9] or a.sha[:9]
    return 0 if walked(lines(a.tree), sha9) >= 0 else 1


def pm_log(tree: str, text: str) -> bool:
    override = os.environ.get("WALK_PM_LOG")
    if override:
        cmd = [*shlex.split(override), "--product", "ops-ai", "--kind", "catch", text]
    else:
        plat = os.environ.get("LANE_PLATFORM") or git(tree, "config", "--get", "ops.planning")
        script = Path(plat) / "scripts/pm/pm-log.py" if plat else None
        if not script or not script.exists():
            return False
        cmd = ["python3", str(script), "--product", "ops-ai", "--kind", "catch", text]
    return subprocess.run(cmd, capture_output=True, check=False).returncode == 0


def cmd_gate(a: argparse.Namespace) -> int:
    branch = a.branch.removeprefix("refs/heads/")
    sha = a.sha
    sha9 = sha[:9]
    files: list[str] = []
    known_base = bool(a.since) and bool(git(a.tree, "rev-parse", "--verify", "-q", f"{a.since}^{{commit}}"))
    if known_base:
        files = [f for f in git(a.tree, "diff", "--name-only", a.since, sha).splitlines() if f]
    if branch.startswith("dependabot/") or (known_base and exempt(branch, files)):
        return 0
    reason = os.environ.get("WALK_SKIP", "").strip()
    if reason:
        append(a.tree, f"skip {branch} {sha9} {reason}")
        if not pm_log(a.tree, f"walk skipped on {branch} {sha9}: {reason}"):
            print(
                "pre-push: WALK_SKIP went through, but the catch line could not be written to pm's log "
                "(set LANE_PLATFORM or git config ops.planning); tell pm",
                file=sys.stderr,
            )
        print(f"pre-push: walk skipped on {branch} {sha9}: {reason} (logged)")
        return 0
    rows = lines(a.tree)
    at = walked(rows, sha9)
    if at < 0:
        print(refusal(sha9, branch, f"no clean passing walk of {sha9} is logged for {branch}"))
        return 1
    pushes = sum(1 for row in rows[at + 1 :] if row.startswith(f"push {branch} "))
    if pushes >= MAX_PUSHES:
        print(
            refusal(sha9, branch, f"third push of {branch} since its last walk ({pushes} already); the walk is spent")
        )
        return 1
    return 0


def cmd_record(a: argparse.Namespace) -> int:
    append(a.tree, f"push {a.branch.removeprefix('refs/heads/')} {a.sha[:9]}")
    return 0


def self_test() -> int:
    assert exempt("feat/x", [".github/a.yml", "docs/b.html", "README.md"])
    assert not exempt("feat/x", ["docs/a.md", "src/a.py"])
    assert exempt("dependabot/npm/x", ["src/a.py"])
    rows = [
        "walk aaaaaaaaa dirty pass j",
        "walk bbbbbbbbb clean fail j",
        "walk ccccccccc clean pass j1",
        "push b ccccccccc",
    ]
    assert walked(rows, "aaaaaaaaa") == -1 and walked(rows, "bbbbbbbbb") == -1 and walked(rows, "ccccccccc") == 2
    ci = ["ci-local aaaaaaaaa pass", "ci-local bbbbbbbbb pass", "ci-local bbbbbbbbb fail"]
    assert ci_passed(ci, "aaaaaaaaa") and not ci_passed(ci, "bbbbbbbbb") and not ci_passed(ci, "ccccccccc")
    print("walk_log self-test: ok")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    kinds = (
        ("log", cmd_log),
        ("has", cmd_has),
        ("ci-log", cmd_ci_log),
        ("ci-has", cmd_ci_has),
        ("gate", cmd_gate),
        ("record", cmd_record),
    )
    for name, fn in kinds:
        p = sub.add_parser(name)
        p.add_argument("--tree", default=".")
        p.add_argument("--sha", required=True)
        if name == "ci-log":
            p.add_argument("--rc", type=int, required=True)
            p.add_argument("--partial", action="store_true")
        if name == "log":
            p.add_argument("--result", required=True, choices=["pass", "fail"])
            p.add_argument("--journey", required=True)
        if name in ("gate", "record"):
            p.add_argument("--branch", required=True)
        if name == "gate":
            p.add_argument("--since", default="")
        p.set_defaults(fn=fn)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
