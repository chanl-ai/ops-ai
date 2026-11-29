#!/usr/bin/env python3
"""Routines a builder lane repeats, one subcommand each (the make targets in make/git.mk call them).

lane_tools.py brief CARD                 the card's title, description, acceptance, plan and last notes, as text
  lane_tools.py overlap [--hunks] [BRANCH...]   files (and hunk lines) two branches both change against develop
lane_tools.py save [NAME...]             push unpushed commits of each worktree; list what is still uncommitted
lane_tools.py waiters [--pid N] [--kill] a Claude process's child shells that only wait (sleep, until, while+pgrep)
lane_tools.py move OFFSET SHA [--dry-run]  move the preview worktree of an offset to SHA and restart agents and worker
lane_tools.py --self-test
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

PROTECTED = {"develop", "main", "master"}
OLD_SECONDS = 3600


def sh(*cmd: str, cwd: str | Path | None = None, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=check)


def main_checkout() -> Path:
    # The first entry of `git worktree list` is the main checkout from any worktree.
    out = sh("git", "worktree", "list", "--porcelain").stdout
    return Path(out.splitlines()[0].removeprefix("worktree ").strip())


def worktrees() -> list[dict]:
    out, cur, res = sh("git", "-C", str(main_checkout()), "worktree", "list", "--porcelain").stdout, {}, []
    for line in [*out.splitlines(), ""]:
        if not line:
            if cur:
                res.append(cur)
            cur = {}
        else:
            k, _, v = line.partition(" ")
            cur[k] = v
    for w in res:
        w["branch"] = w.get("branch", "").removeprefix("refs/heads/")
    return res


# ---------------------------------------------------------------- brief


def brief(card: str) -> int:
    r = sh("cl", "story", "read", card, cwd=main_checkout())
    try:
        d = json.loads(r.stdout)["data"]
    except (ValueError, KeyError):
        print(f"card-brief: cl story read {card} failed: {(r.stdout + r.stderr).strip()[:300]}", file=sys.stderr)
        return 1
    print(f"{d['id']}  {d.get('title', '')}")
    print("\nDescription")
    for line in (d.get("description") or "").splitlines():
        print(f"  {line}")
    print("\nAcceptance")
    for i, a in enumerate(d.get("acceptance") or [], 1):
        print(f"  {i}. {a}")
    plan = d.get("plan") or {}
    print(f"\nPlan revision {plan.get('revision', 'none')}")
    print(f"  Scope: {plan.get('scope', '-')}")
    print("  Files:")
    for f in plan.get("files") or []:
        print(f"    {f}")
    notes = [e for e in d.get("events", []) if e.get("note")][-5:]
    print("\nLast notes")
    for e in notes:
        print(f"  {e['at'][:16]}  {e['action']}: {e['note']}")
    return 0


# ---------------------------------------------------------------- overlap


def hunk_ranges(diff: str) -> dict[str, list[tuple[int, int]]]:
    """Old-side line ranges per file from `git diff -U0`; an insertion counts as the line it follows."""
    res: dict[str, list[tuple[int, int]]] = {}
    cur = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            cur = line[6:] if line.startswith("+++ b/") else ""
        m = re.match(r"@@ -(\d+)(?:,(\d+))? ", line)
        if m and cur:
            start, n = int(m[1]), int(m[2] if m[2] is not None else 1)
            res.setdefault(cur, []).append((start, start + max(n, 1) - 1))
    return res


def ranges_overlap(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    return [(x0, x1, y0, y1) for (x0, x1), (y0, y1) in itertools.product(a, b) if x0 <= y1 and y0 <= x1]


def ref_for(repo: str, branch: str) -> str | None:
    for ref in (branch, f"origin/{branch}"):
        if sh("git", "-C", repo, "rev-parse", "-q", "--verify", ref).returncode == 0:
            return ref
    return None


def default_branches(repo: str) -> list[str]:
    names = set()
    r = sh("gh", "pr", "list", "--state", "open", "--limit", "100", "--json", "headRefName", cwd=repo)
    if r.returncode == 0:
        names |= {p["headRefName"] for p in json.loads(r.stdout or "[]")}
    for w in worktrees():
        b = w["branch"]
        if (
            b
            and b not in PROTECTED
            and sh("git", "-C", repo, "rev-list", "--count", f"origin/develop..{b}").stdout.strip() not in ("", "0")
        ):
            names.add(b)
    return sorted(names)


def overlap(branches: list[str], hunks: bool) -> int:
    repo = str(main_checkout())
    sh("git", "-C", repo, "fetch", "-q", "origin", "develop")
    branches = branches or default_branches(repo)
    changed: dict[str, set[str]] = {}
    for b in branches:
        ref = ref_for(repo, b)
        if ref is None:
            print(f"lane-overlap: {b}: no such branch, skipped", file=sys.stderr)
            continue
        changed[b] = set(sh("git", "-C", repo, "diff", "--name-only", f"origin/develop...{ref}").stdout.split())
    for a, b in itertools.combinations(sorted(changed), 2):
        shared = sorted(changed[a] & changed[b])
        if not shared:
            continue
        print(f"{a}  <>  {b}: {len(shared)} shared")
        for f in shared:
            print(f"  {f}")
            if hunks:
                rr = []
                for br in (a, b):
                    d = sh("git", "-C", repo, "diff", "-U0", f"origin/develop...{ref_for(repo, br)}", "--", f).stdout
                    rr.append(hunk_ranges(d).get(f, []))
                hits = ranges_overlap(*rr)
                for x0, x1, y0, y1 in hits:
                    print(f"    lines {x0}-{x1} (a) overlap {y0}-{y1} (b)")
                if not hits:
                    print("    same file, no overlapping lines")
    return 0


# ---------------------------------------------------------------- save


def in_progress(wt: str) -> str | None:
    gd = Path(sh("git", "-C", wt, "rev-parse", "--absolute-git-dir").stdout.strip())
    for marker in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        if (gd / marker).exists():
            return marker
    return None


def unpushed(wt: str, branch: str) -> tuple[int, str | None]:
    """(count, upstream the push goes to). An upstream of develop or main is not the branch's own."""
    up = sh("git", "-C", wt, "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}").stdout.strip()
    own = up and up.split("/", 1)[-1] not in PROTECTED
    base = up if own else (f"origin/{branch}" if ref_for(wt, f"origin/{branch}") else "origin/develop")
    n = sh("git", "-C", wt, "rev-list", "--count", f"{base}..HEAD").stdout.strip()
    return int(n or 0), up if own else None


def save(names: list[str]) -> int:
    rc = 0
    for w in worktrees():
        wt, b = w["worktree"], w["branch"]
        if not b or b in PROTECTED or wt == str(main_checkout()):
            continue
        if names and not ({Path(wt).name, b} & set(names)):
            continue
        n, up = unpushed(wt, b)
        status = sh("git", "-C", wt, "status", "--porcelain").stdout.splitlines()
        if not n and not names:
            continue
        print(f"== {Path(wt).name} ({b})")
        if why := in_progress(wt):
            print(f"  skipped: {why} in progress")
        elif n:
            r = sh("git", "-C", wt, "push", *([] if up else ["origin", f"{b}:{b}"]))
            ok = r.returncode == 0
            rc |= not ok
            print(
                f"  pushed {n} commit(s) to {up or 'origin/' + b}"
                if ok
                else f"  push FAILED: {r.stderr.strip()[-200:]}"
            )
        else:
            print("  nothing unpushed")
        now = time.time()
        for line in status:
            f = line[3:].split(" -> ")[-1].strip('"')
            try:
                age = now - (Path(wt) / f).stat().st_mtime
            except OSError:
                age = 0
            print(
                f"  uncommitted {line[:2].strip() or '?'} {f}"
                + (f"  OLD {int(age // 3600)}h" if age > OLD_SECONDS else "")
            )
    return rc


# ---------------------------------------------------------------- waiters

WAIT_RE = re.compile(r"(^|[\s;&(|'\"])(sleep\s+[0-9]|until\s|while\s.*(pgrep|kill\s+-0))")


def is_waiter(cmd: str) -> bool:
    # Only a shell or sleep itself: a tool process whose long argument mentions "sleep" is not a waiting loop.
    exe = os.path.basename(cmd.split(" ", 1)[0])
    return exe in ("zsh", "bash", "sh", "sleep") and bool(WAIT_RE.search(cmd))


def ps_table() -> dict[int, tuple[int, str, str]]:
    out = sh("ps", "-A", "-o", "pid=,ppid=,etime=,command=").stdout
    t = {}
    for line in out.splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)", line)
        if m:
            t[int(m[1])] = (int(m[2]), m[3], m[4])
    return t


def ancestors(t: dict, pid: int) -> list[int]:
    chain = []
    while pid in t and pid > 1 and pid not in chain:
        chain.append(pid)
        pid = t[pid][0]
    return chain


def claude_ancestor(t: dict, pid: int) -> int | None:
    for p in ancestors(t, pid)[1:]:
        if re.search(r"(^|/)claude(\s|$)", t[p][2].split(" -", 1)[0]):
            return p
    return None


def find_waiters(t: dict, root: int, me: int) -> list[tuple[int, str, str]]:
    mine = set(ancestors(t, me))
    kids: dict[int, list[int]] = {}
    for p, (pp, _, _) in t.items():
        kids.setdefault(pp, []).append(p)
    res, stack = [], list(kids.get(root, []))
    while stack:
        p = stack.pop()
        stack += kids.get(p, [])
        if p in mine:
            continue
        _, age, cmd = t[p]
        if is_waiter(cmd):
            res.append((p, age, cmd))
    return sorted(res)


def waiters(pid: int | None, kill: bool) -> int:
    t = ps_table()
    root = pid or claude_ancestor(t, os.getpid())
    if not root or root not in t:
        print("session-waiters: no claude process found; give PID=<claude pid>", file=sys.stderr)
        return 2
    found = find_waiters(t, root, os.getpid())
    print(f"claude pid {root}: {len(found)} waiting shell(s)")
    for p, age, cmd in found:
        print(f"  {p}  age {age}  {cmd[:110]}")
        if kill:
            os.kill(p, signal.SIGTERM)
            print(f"  killed {p}")
    return 0


# ---------------------------------------------------------------- move


def move(offset: str, sha: str, dry: bool) -> int:
    home = main_checkout()
    reg = home / ".run" / "previews"
    entry = None
    for f in sorted(reg.glob("*.json")) if reg.is_dir() else []:
        try:
            e = json.loads(f.read_text())
        except ValueError:
            continue
        if str(e.get("offset")) == str(offset):
            entry = e
    if not entry:
        print(f"preview-move: no preview at offset {offset}; make wt-list shows them", file=sys.stderr)
        return 1
    wt = entry["dir"]
    # The preview's python environment is the shared lane venv unless its uv.lock differs (scripts/lane-env.sh).
    penv = sh("bash", str(home / "scripts/lane-env.sh"), "--print-env", wt).stdout.strip()
    env = {**os.environ, **dict(ln.split("=", 1) for ln in penv.splitlines() if "=" in ln)}
    restarts = [
        f"make -C {wt} restart SVC={svc} OPS_PORT_OFFSET={offset} AUTH=platform" for svc in ("agents", "worker")
    ]
    steps = [f"git -C {wt} checkout --detach {sha}", *restarts]
    if dry:
        print(f"would move {entry['branch']} (offset {offset}, {wt}) to {sha}:")
        print("\n".join(f"  {s}" for s in steps))
        print(f"  with {penv or 'its own .venv'}")
        return 0
    if sh("git", "-C", wt, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        print(f"preview-move: {wt} has uncommitted changes; commit or remove them there", file=sys.stderr)
        return 1
    if sh("git", "-C", wt, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        sh("git", "-C", wt, "fetch", "-q", "origin")
    for s in steps:
        print(f"+ {s}")
        if subprocess.run(s.split(), env=env, check=False).returncode:
            return 1
    return 0


# ---------------------------------------------------------------- self-test


def self_test() -> int:
    bad = []

    def check(name: str, ok: bool) -> None:
        if not ok:
            bad.append(name)

    d = "@@ -10,3 +10,4 @@ x\n@@ -40 +41,2 @@\n"
    r = hunk_ranges("+++ b/a.py\n" + d)
    check("hunk ranges", r == {"a.py": [(10, 12), (40, 40)]})
    check("overlap found", ranges_overlap([(10, 12)], [(12, 20)]) == [(10, 12, 12, 20)])
    check("no overlap", ranges_overlap([(10, 12)], [(13, 20)]) == [])
    for cmd, want in [
        ("/bin/zsh -c until pgrep -f x; do sleep 5; done", True),
        ("/bin/zsh -c while kill -0 123; do sleep 2; done", True),
        ("sleep 300", True),
        ("/bin/zsh -c make test", False),
        ("python3 scripts/untilled.py", False),
        ("/x/claude --prompt run sleep 5 then until done", False),
    ]:
        check(f"waiter {cmd}", is_waiter(cmd) == want)
    t = {
        1: (0, "1", "init"),
        10: (1, "5", "claude"),
        11: (10, "9:00", "zsh -c until pgrep x; do sleep 1; done"),
        12: (10, "1", "zsh -c make"),
        13: (12, "1", "sleep 5"),
    }
    check("claude ancestor", claude_ancestor(t, 13) == 10)
    check("waiters listed, caller's own chain left out", [p for p, *_ in find_waiters(t, 10, 13)] == [11])
    print("lane_tools self-test: " + ("FAILED " + ", ".join(bad) if bad else "ok"))
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("brief").add_argument("card")
    o = sub.add_parser("overlap")
    o.add_argument("branches", nargs="*")
    o.add_argument("--hunks", action="store_true")
    sub.add_parser("save").add_argument("names", nargs="*")
    w = sub.add_parser("waiters")
    w.add_argument("--pid", type=int)
    w.add_argument("--kill", action="store_true")
    m = sub.add_parser("move")
    m.add_argument("offset")
    m.add_argument("sha")
    m.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    return {
        "brief": lambda: brief(a.card),
        "overlap": lambda: overlap(a.branches, a.hunks),
        "save": lambda: save(a.names),
        "waiters": lambda: waiters(a.pid, a.kill),
        "move": lambda: move(a.offset, a.sha, a.dry_run),
    }.get(a.cmd, lambda: (ap.print_help(), 2)[1])()


if __name__ == "__main__":
    sys.exit(main())
