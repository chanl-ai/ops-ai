#!/usr/bin/env python3
"""`make checks-push`: before a push, the checks that turn most pull requests red, on what the branch changed.

Each name is run as `make checks STAGED=1` on the files changed since BASE (committed, uncommitted and untracked),
so make/checks.mk alone decides whether a change can affect it. JOBS of them run side by side (default 3: the Mac is
shared). The generated pages are rewritten first; one that changed stops the push until it is committed.

Two warnings change no exit status: files BASE and HEAD both changed that no longer merge (DL2), and files that were
checked here but are not in a commit, so CI will not see them as they are. Neither is looked for when the list comes
from a file.

CHECKS_PUSH_FILES names a file of changed paths, one per line, and replaces the list from version control: the hook
that guards a branch runs this in an export of the pushed commit, which has no git folder (scripts/hook-checks.sh).
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Written from code: run in writing mode, one after another.
GENERATED = {
    "store-inventory": "docs/architecture/data.md",
    "roles-matrix": "docs/architecture/roles-and-permissions.md",
    "api-changelog": "docs/sdk/changelog-next-major.md",
}
SERVICES = ["agents", "documents", "files", "kb", "models", "platform", "runner", "tools"]
NAMES = [
    *GENERATED,
    "typed-boundaries",
    "portable-store",
    "access-exceptions",
    "isolation-markings",
    "team-reads",
    "known-traps",
    "usecase-lint",
    "ci-steps",
    "ci-steps-self-test",
    "cross-service",
    "list-routes",
    "api-changes-gap",
    "changelog-entries",
    "pr-flow-tests",
    "migration-heads",
    "migration-parents",
    "merge-dropped-checks",
    "downgrades",
    "owner-fills",
    "typecheck-packages",
    *(f"typecheck-{s}-service" for s in SERVICES),
]


def git(*args: str, errors: str = "strict") -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, errors=errors, check=True).stdout


def changed(base: str) -> list[str]:
    since = git("merge-base", base, "HEAD").strip()
    names = git("diff", "--name-only", "--no-renames", since).split("\n")
    names += git("ls-files", "--others", "--exclude-standard").split("\n")
    return sorted({n for n in names if n})


def uncommitted() -> list[str]:
    names = git("diff", "--name-only", "--no-renames", "HEAD").split("\n")
    names += git("ls-files", "--others", "--exclude-standard").split("\n")
    return sorted({n for n in names if n})


def conflicts(base: str) -> list[str]:
    """The files a merge of `base` into HEAD may leave conflicted. The old three-tree form of merge-tree, which the
    oldest git in use has; it prints each file's three versions, then a diff that holds the conflict markers."""
    since = git("merge-base", base, "HEAD").strip()
    found: list[str] = []
    name = ""
    # merge-tree prints the files' own bytes, and a picture or a PDF is not UTF-8.
    for line in git("merge-tree", since, "HEAD", base, errors="replace").split("\n"):
        entry = re.match(r"  (?:base|our|their|result) +\d{6} [0-9a-f]+ (.+)", line)
        if entry:
            name = entry[1]
        elif line.startswith("+<<<<<<< ") and name not in found:
            found.append(name)
    return found


def check(name: str, staged: str, *extra: str) -> tuple[str, int, str]:
    # An outer make's flags (-i, or a CHECKS= override) must not reach the inner one.
    env = {k: v for k, v in os.environ.items() if k not in {"MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES", "MAKELEVEL"}}
    cmd = ["make", "-s", "checks", "STAGED=1", f"STAGED_FILES={staged}", f"CHECKS={name}", *extra]
    out = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    return name, out.returncode, out.stdout + out.stderr


def lint(files: list[str]) -> tuple[str, int, str]:
    """The `checks` job's "Lint and format the changed Python" step, which is not on the make list."""
    python = [f for f in files if f.endswith(".py") and Path(f).is_file()]
    if not python:
        return "python-lint", 0, ""
    ruff = shlex.split(os.environ.get("RUFF") or "uv run ruff")
    runs = [
        subprocess.run([*ruff, *args, *python], capture_output=True, text=True, check=False)
        for args in (["format", "--check"], ["check"])
    ]
    return (
        "python-lint",
        # Any failure: a killed ruff returns a negative code, which max() would rank below the other run's 0.
        int(any(r.returncode for r in runs)),
        "== python-lint\n" + "".join(r.stdout + r.stderr for r in runs),
    )


def main() -> int:
    pushed = os.environ.get("CHECKS_PUSH_FILES")
    base = os.environ.get("BASE") or "origin/develop"
    if pushed:
        files = [f for f in Path(pushed).read_text().splitlines() if f]
    else:
        os.chdir(git("rev-parse", "--show-toplevel").strip())
        files = changed(base)
    if not files:
        print(f"checks-push: nothing changed since {base}")
        return 0
    before = {p: Path(p).read_bytes() for p in GENERATED.values() if Path(p).exists()}
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as listed:
        listed.write("\n".join(files) + "\n")
        listed.flush()
        results = [check(name, listed.name, "CHECKS_WRITE=1") for name in GENERATED]
        with ThreadPoolExecutor(int(os.environ.get("JOBS") or 3)) as pool:
            results.append(lint(files))
            results += pool.map(lambda name: check(name, listed.name), [n for n in NAMES if n not in GENERATED])
    ran = [name for name, _, out in results if f"== {name}" in out]
    failed = [(name, out) for name, code, out in results if code]
    for name, out in failed:
        print(f"--- {name}\n" + "\n".join(out.rstrip().split("\n")[-40:]))
    print(f"checks-push: ran {', '.join(ran) or 'nothing'}")
    pages = [p for p in GENERATED.values() if Path(p).exists()]
    if pushed:
        stale = "\n".join(p for p in pages if Path(p).read_bytes() != before.get(p))
    else:
        stale = git("status", "--porcelain", "--", *pages).rstrip() if pages else ""
    if stale and pushed:
        # Rewritten in the copy only: the person's own tree has nothing to commit yet.
        names = " ".join(name for name, page in GENERATED.items() if page in stale.split("\n"))
        print(
            f"checks-push: out of date in the pushed commit: {', '.join(stale.split())}. In your tree run "
            f'`make checks CHECKS="{names}" CHECKS_WRITE=1`, commit the result and try again.'
        )
    elif stale:
        print(f"checks-push: these were regenerated or left uncommitted; commit these files:\n{stale}")
    if failed:
        alone = "; ".join(
            "uv run ruff check <file>" if name == "python-lint" else f"make checks CHECKS={name}" for name, _ in failed
        )
        print(f"checks-push: failed: {', '.join(name for name, _ in failed)} (run alone: {alone})")
    if not pushed and (unmerged := conflicts(base)):
        print(
            f"checks-push: warning: this branch may conflict with {base}: {', '.join(unmerged)}; merge it before review"
        )
    if not pushed and (dirty := uncommitted()):
        print(f"checks-push: warning: checked but uncommitted, so CI will not see it: {', '.join(dirty)}")
    return 1 if failed or stale else 0


if __name__ == "__main__":
    sys.exit(main())
