"""Refuse a change that gives a migration already on the base another parent.

A database migrated before the change has the revision recorded. Alembic starts from that revision, so it never runs
the revisions the new parent puts before it, and `make up` still reports that migrations landed (a service then fails
on a column that was never added). The revision ids stay valid, so no other check sees it. A revision is compared by
its id, not its file name: renaming the file does not hide the change. A revision on the base that the chain no longer
has (deleted, or given another id) fails the same way: a database that ran it records the id.

  python3 scripts/check_migration_parents.py [--base REF] [--root DIR]

--base is the commit the change starts from. Without it the base is what scripts/ci-own-base.sh prints for
$BASE_SHA (origin/develop when unset), which is what the other steps of the `checks` job use. A run with no base
that can be found (a clone without origin/develop) says so and passes, except on GitHub Actions, where it fails.
Exit 1 when a revision on the base has another down_revision or is gone.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_migration_heads import parse

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = re.compile(r"services/[^/]+/migrations/versions/[^/]+\.py")

# (chain folder, revision) -> (its down_revisions, the file that holds it): two services may both have a "0001".
Parents = dict[tuple[str, str], tuple[frozenset[str], str]]


def _chain(path: str) -> str:
    return path.rsplit("/migrations/versions/", 1)[0]


def _git(root: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, check=False)


def base_parents(root: Path, base: str) -> Parents:
    """Every migration as the base holds it, read with one `git cat-file --batch`."""
    listed = _git(root, "ls-tree", "-r", "-z", "--name-only", base, "--", "services")
    if listed.returncode:
        raise SystemExit(f"check-migration-parents: cannot read {base}: {listed.stderr.decode().strip()}")
    paths = [p for p in listed.stdout.decode().split("\0") if MIGRATION.fullmatch(p)]
    shown = _git(root, "cat-file", "--batch", stdin="".join(f"{base}:{p}\n" for p in paths).encode())
    out: Parents = {}
    data, at = shown.stdout, 0
    for path in paths:
        # A "<object> missing" header has no size and no content, which would put `at` one byte past the next header;
        # every path comes from `ls-tree` of the same ref, so each one is a blob and none is missing.
        end = data.index(b"\n", at)
        header = data[at:end].split()
        size = int(header[2]) if len(header) == 3 and header[1] == b"blob" else 0
        text = data[end + 1 : end + 1 + size].decode()
        at = end + 1 + size + 1
        if (found := parse(text, path)) is not None:
            out[_chain(path), found[0]] = (frozenset(found[1]), path)
    return out


def now_parents(root: Path) -> Parents:
    """Every migration as the working tree holds it."""
    out: Parents = {}
    for path in sorted(root.glob("services/*/migrations/versions/*.py")):
        name = path.relative_to(root).as_posix()
        if (found := parse(path.read_text(), name)) is not None:
            out[_chain(name), found[0]] = (frozenset(found[1]), name)
    return out


def moved(was: Parents, now: Parents) -> list[tuple[str, frozenset[str], frozenset[str], str]]:
    """(revision, parents on the base, parents now, file now) for each revision on both sides that follows another."""
    return [
        (key[1], was[key][0], now[key][0], now[key][1])
        for key in sorted(set(was) & set(now))
        if was[key][0] != now[key][0]
    ]


def gone(was: Parents, now: Parents) -> list[tuple[str, str]]:
    """(revision, file on the base) for each revision on the base that the chain no longer has: deleted, or given
    another id. A database that ran it records the id, so alembic cannot find where that database stands."""
    return [(key[1], was[key][1]) for key in sorted(set(was) - set(now))]


def resolve_base(root: Path, given: str | None) -> str | None:
    """The commit the change starts from, or None when this clone has no base to compare against."""
    if given:
        return given
    start = os.environ.get("BASE_SHA") or "origin/develop"
    done = subprocess.run(
        ["bash", str(Path(__file__).resolve().parent / "ci-own-base.sh"), start],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return (done.stdout.strip() or None) if done.returncode == 0 else None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", help="the commit the change starts from")
    ap.add_argument("--root", type=Path, default=ROOT, help="the repository to read (default: this one)")
    args = ap.parse_args(argv)
    base = resolve_base(args.root, args.base)
    if base is None:
        print("check-migration-parents: no base to compare against (git fetch origin develop)")
        return 1 if os.environ.get("GITHUB_ACTIONS") else 0
    before, after = base_parents(args.root, base), now_parents(args.root)
    found, lost = moved(before, after), gone(before, after)
    short = _git(args.root, "rev-parse", "--short=9", base).stdout.decode().strip() or base
    for rev, path in lost:
        print(f"check-migration-parents: {path}: {rev} is on {short} and is gone from the chain")
        print(
            "  Deleted, or given another revision id. A database that ran it records the id, so alembic cannot find "
            "where that database stands. Restore the file and its id; to undo what it did, add a new revision after "
            "the head."
        )
    for rev, was, now, path in found:
        old, new = ", ".join(sorted(was)) or "none", ", ".join(sorted(now)) or "none"
        print(f"check-migration-parents: {path}: {rev} follows {new}, and followed {old} on {short}")
        print(
            "  A database migrated before this change has the revision recorded, so alembic never runs the revisions "
            "that now come before it."
        )
        print(
            f"  Put down_revision back to {old}. To join or reorder chains, add a new revision after the head, or a "
            'merge revision (alembic merge -m "<why>" <head> <head>); never edit one that is on the base.'
        )
    if not found and not lost:
        print(f"check-migration-parents: no migration on {short} follows a different revision or is gone")
    return 1 if found or lost else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
