#!/usr/bin/env python3
"""Run one use case on this checkout and on a throwaway worktree of origin/develop, and say whether a red is new.

    python3 scripts/uc_vs_develop.py <uc-id> [layer]

The worktree is made first and removed in a finally block, so a refusal by the memory gate (scripts/uc_gate.py), a
failed install or an interrupt leaves nothing behind. The two runs go one after the other: each starts a stack.
Exit: 0 green here, 1 red here, 75 the gate refused.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import uc_gate

ROOT = Path(__file__).resolve().parent.parent
BASE = "origin/develop"


def result_line(code: int, output: str) -> str:
    """The runner's own PASS/FAIL line when it printed one, else the exit code."""
    for text in reversed(output.splitlines()):
        if text.startswith(("PASS", "FAIL", "UNAVAILABLE")):
            return text
    return f"{'PASS' if code == 0 else 'FAIL'} (exit {code}, no result line)"


def run(where: Path, uc: str, layer: str | None) -> tuple[int, str]:
    cmd = ["make", "-s", "usecase-test", f"UC={uc}", *([f"LAYER={layer}"] if layer else [])]
    done = subprocess.run(cmd, cwd=where, capture_output=True, text=True, check=False)
    return done.returncode, result_line(done.returncode, done.stdout + done.stderr)


def verdict(here: int, there: int) -> str:
    if here == 0:
        return "green on this branch"
    return "also red on develop" if there != 0 else "new on this branch"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    uc, layer = argv[0], argv[1] if len(argv) > 1 else None
    scratch = Path(tempfile.mkdtemp(prefix="uc-vs-develop."))
    other = scratch / "develop"
    try:
        subprocess.run(["git", "worktree", "add", "--detach", "-q", str(other), BASE], cwd=ROOT, check=True)
        refused = uc_gate.start_refusal()
        if refused:
            print(refused, file=sys.stderr)
            return uc_gate.REFUSED
        here, here_line = run(ROOT, uc, layer)
        print(f"this branch: {here_line}", flush=True)
        # Each `make usecase-test` gates itself again, so a refusal between the two runs reports as that run's line.
        subprocess.run(["pnpm", "install", "--prefer-offline", "--silent"], cwd=other, check=False)
        there, there_line = run(other, uc, layer)
        print(f"develop:     {there_line}")
        print(verdict(here, there))
        return 0 if here == 0 else 1
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(other)], cwd=ROOT, check=False, capture_output=True)
        subprocess.run(["rmdir", str(scratch)], check=False, capture_output=True)
        state = "removed worktree" if not other.exists() else "WARNING: not removed:"
        print(f"{state} {other}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
