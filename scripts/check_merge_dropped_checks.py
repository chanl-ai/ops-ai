#!/usr/bin/env python3
"""Warn when a merge commit loses a named use case check. A conflict settled by taking one side drops the other side's
checks, and the script that lost them still passes.

For each merge commit of the change, a check (the literal name of a `check(...)` call in a script under docs/usecases,
keyed by the script's file name) is reported when a parent has it, the merge does not, and no other parent removed it
since their common ancestor. A check whose words, without its number, are in the merge and were not in that parent is
a renumbered one and is not reported, nor is a name the change's tip has again. It warns only and always exits 0.

  python3 scripts/check_merge_dropped_checks.py [--base REF] [--root DIR]

--base is the commit the change starts from; without it the one scripts/ci-own-base.sh prints for $BASE_SHA
(origin/develop when unset). Merges from there to HEAD are read.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = "docs/usecases"
PY_CHECKS = ("check", "house_check")
JS_CHECK = re.compile(r"""\bcheck\(\s*(['"`])((?:\\.|(?!\1)[^\\])*)\1""")
# A check's number, which a merge often changes.
NUMBER = re.compile(r"""^(f?['"])?\d+[a-z]?\s+""")

# (script file name, check name)
Checks = set[tuple[str, str]]


class Unreadable(Exception):
    """git could not read what was asked, so the answer is unknown, not empty."""


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    # merge-base answers 1, with nothing on stderr, when there is no common ancestor.
    if done.returncode and done.stderr:
        raise Unreadable(done.stderr.strip().splitlines()[-1])
    return done.stdout


def names(path: str, text: str) -> set[str]:
    """The names a script's checks carry. An f-string name is kept as written, so it compares with itself."""
    if not path.endswith(".py"):
        return {m.group(2) for m in JS_CHECK.finditer(text)}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    out: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and node.args):
            continue
        called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        first = node.args[0]
        if called not in PY_CHECKS:
            continue
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            out.add(first.value)
        elif isinstance(first, ast.JoinedStr):
            out.add(ast.unparse(first))
    return out


def checks_at(root: Path, rev: str, paths: list[str]) -> Checks:
    """The checks of `paths` at `rev`, read with one `git cat-file --batch`; a path `rev` lacks holds none."""
    wanted = "".join(f"{rev}:{p}\n" for p in paths)
    shown = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"], input=wanted.encode(), capture_output=True, check=False
    ).stdout
    out: Checks = set()
    at = 0
    for path in paths:
        end = shown.index(b"\n", at)
        header = shown[at:end].split()
        at = end + 1
        # "<object> missing" has no content to step over.
        if len(header) != 3 or header[1] != b"blob":
            continue
        size = int(header[2])
        text = shown[at : at + size].decode(errors="replace")
        at += size + 1
        out |= {(PurePosixPath(path).name, n) for n in names(path, text)}
    return out


def dropped(root: Path, merge: str, parents: list[str]) -> list[tuple[str, str, str]]:
    """(script file name, check name, the parent that had it) for each check the merge lost."""
    changed: set[str] = set()
    for parent in parents:
        changed.update(git(root, "diff", "--no-renames", "--name-only", parent, merge, "--", SCRIPTS).splitlines())
    paths = sorted(p for p in changed if p.endswith((".py", ".mjs", ".js", ".ts")))
    if not paths:
        return []
    after = checks_at(root, merge, paths)
    base: Checks = set()
    for ancestor in git(root, "merge-base", "--all", "--octopus", *parents).split():
        base |= checks_at(root, ancestor, paths)
    held = {parent: checks_at(root, parent, paths) for parent in parents}
    lost: dict[tuple[str, str], str] = {}
    for parent, had in held.items():
        removed = set[tuple[str, str]]().union(*(base - other for p, other in held.items() if p != parent))
        # The same words under another number, or in a script this parent did not have, are still there.
        moved = {NUMBER.sub("", name) for _, name in after - had}
        for check in had - after - removed:
            if NUMBER.sub("", check[1]) not in moved:
                lost.setdefault(check, parent)
    return sorted((file, name, parent) for (file, name), parent in lost.items())


def tip_checks(root: Path, files: set[str]) -> Checks:
    """The checks HEAD holds in the scripts of these file names, so one a later commit put back is not reported."""
    listed = git(root, "ls-tree", "-r", "--name-only", "HEAD", "--", SCRIPTS).splitlines()
    return checks_at(root, "HEAD", [p for p in listed if PurePosixPath(p).name in files])


def own_base(root: Path) -> str:
    script = ROOT / "scripts" / "ci-own-base.sh"
    ref = os.environ.get("BASE_SHA") or "origin/develop"
    done = subprocess.run(["bash", str(script), ref], cwd=root, capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="warn about use case checks a merge commit lost")
    ap.add_argument("--base")
    ap.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args(argv)
    annotate = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
    base = args.base or own_base(args.root)
    if not base:
        print(f"{annotate}check-merge-dropped-checks: no base to read merges from, so none is checked")
        return 0
    found = []
    try:
        merges = git(args.root, "rev-list", "--merges", "--parents", f"{base}..HEAD").splitlines()
        for line in merges:
            merge, *parents = line.split()
            found += [(merge, *lost) for lost in dropped(args.root, merge, parents)]
        back = tip_checks(args.root, {file for _, file, _, _ in found}) if found else set()
    except Unreadable as err:
        unread = f"the merges since {base[:9]} cannot be read, so none is checked: {err}"
        print(f"{annotate}check-merge-dropped-checks: {unread}")
        return 0
    # One line for a merge and a script: GitHub shows few annotations of a step.
    lines: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for merge, file, name, parent in found:
        if (file, name) not in back:
            lines.setdefault((merge, file), []).append((name, parent))
    for (merge, file), lost in lines.items():
        named = ", ".join(f'"{name}"' for name, _ in lost)
        had = " and ".join(sorted({parent[:9] for _, parent in lost}))
        line = f"merge {merge[:9]} drops from {file}: {named} (had by parent {had})"
        # An annotation reads %25 as a percent sign, and a line break would end it.
        if os.environ.get("GITHUB_ACTIONS"):
            line = line.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(annotate + line)
    print(f"check-merge-dropped-checks: read {len(merges)} merge(s) since {base[:9]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
