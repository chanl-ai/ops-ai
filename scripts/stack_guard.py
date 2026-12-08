#!/usr/bin/env python3
"""Checks run before a stack starts (make up, so make wt too): enough free memory, and at most two lane stacks running.

  stack_guard.py check --tree DIR --run-dir DIR [--limit 2]

Memory: the free percentage from macOS `memory_pressure`. Under 15% the start is refused, under 25% it warns. Swap is
printed with the message and never decides: a Mac with a full swap file and free pages is fine, and the reverse is not.
A machine with no memory_pressure (Linux, the CI runners) skips the memory check.

Stacks: a stack runs while the pid in its console.pid is alive, in any worktree of this repository except the main
checkout, in .run/ or .run/offset-N/. The stack being started is not counted, so a restart is not a third stack.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REFUSE_BELOW = 15
WARN_BELOW = 25
LIMIT = 2


def out(cmd: list[str]) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError:
        return ""
    return done.stdout if done.returncode == 0 else ""


def alive(pid: int) -> bool:
    try:
        subprocess.run(["kill", "-0", str(pid)], check=True, capture_output=True)
    except (subprocess.CalledProcessError, OSError):
        return False
    return True


def free_percent() -> int | None:
    m = re.search(r"free percentage:\s*(\d+)%", out(["memory_pressure", "-Q"]))
    return int(m.group(1)) if m else None


def swap_text() -> str:
    m = re.search(r"used = (\S+)", out(["sysctl", "vm.swapusage"]))
    return f"swap used {m.group(1)}" if m else "swap unknown"


def check_memory() -> int:
    free = free_percent()
    if free is None:
        return 0
    swap = swap_text()
    if free < REFUSE_BELOW:
        print(
            f"stack-guard: refused: {free}% of memory is free, under {REFUSE_BELOW}% ({swap}). "
            "Stop a stack or a heavy run first (make machine-watch names them), then start again.",
            file=sys.stderr,
        )
        return 1
    if free < WARN_BELOW:
        print(f"stack-guard: warning: {free}% of memory is free, under {WARN_BELOW}% ({swap}).", file=sys.stderr)
    return 0


def running_stacks(tree: Path, own: Path) -> list[tuple[Path, int]]:
    """(worktree, offset) of each running stack outside the main checkout and other than `own`."""
    listing = out(["git", "-C", str(tree), "worktree", "list", "--porcelain"])
    paths = [
        Path(line.removeprefix("worktree ")).resolve() for line in listing.splitlines() if line.startswith("worktree ")
    ]
    found = []
    for wt in paths[1:]:
        run = wt / ".run"
        for pidfile in [run / "console.pid", *sorted(run.glob("offset-*/console.pid"))]:
            if pidfile.parent.resolve() == own:
                continue
            try:
                pid = int(pidfile.read_text().strip())
            except (OSError, ValueError):
                continue
            if alive(pid):
                offset = pidfile.parent.name.removeprefix("offset-") if pidfile.parent != run else "0"
                found.append((wt, int(offset)))
    return found


def check_stacks(tree: Path, run_dir: Path, limit: int) -> int:
    live = running_stacks(tree, run_dir.resolve())
    if len(live) < limit:
        return 0
    names = ", ".join(f"{wt.name}" + (f" (offset {o})" if o else "") for wt, o in live)
    wt, o = live[0]
    stop = f"make -C {wt} down" + (f" OPS_PORT_OFFSET={o}" if o else "")
    print(f"stack-guard: refused: {len(live)} lane stacks already run: {names}. Stop one: {stop}", file=sys.stderr)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["check"])
    ap.add_argument("--tree", default=".")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--limit", type=int, default=LIMIT)
    a = ap.parse_args()
    return check_memory() or check_stacks(Path(a.tree), Path(a.run_dir), a.limit)


if __name__ == "__main__":
    sys.exit(main())
