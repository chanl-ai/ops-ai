#!/usr/bin/env python3
"""Checks run before a stack starts (make up, so make wt too): enough free memory, and at most two stacks running.

  stack_guard.py check --tree DIR --run-dir DIR [--limit 2]
  stack_guard.py note --tree DIR     # one line for `make test` when a stack runs, with the memory free

A test run beside a running stack shares its memory and its database server, so `make test` says so in one line and
changes nothing: the number of workers stays what was asked. Any live pid file of a stack counts there, not only the
console's.

Memory: the free percentage from macOS `memory_pressure`. Under 15% the start is refused, under 25% it warns. Swap is
printed with the message and never decides: a Mac with a full swap file and free pages is fine, and the reverse is not.
On a Mac where memory_pressure is missing or fails, one line says the check was skipped; other systems skip silently.

Stacks: every stack keeps its pids and stamp in the main checkout's .run/ (offset 0) or .run/offset-N/ (make/env.mk
STACK_HOME), whichever checkout runs it, so those folders are the whole list. A stack runs while the pid in its
console.pid is a live `next` process (stack.sh's own test, so a pid the system reused does not count). Two stacks fill
the Mac's memory whichever offset they use, so the default stack counts too. The stack being started is not counted,
so a restart is not a third stack.
"""

from __future__ import annotations

import argparse
import os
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
    """The pid exists (a process of another user answers EPERM, which still means it exists) and runs `next`."""
    try:
        os.kill(pid, 0)
    except PermissionError:
        pass
    except OSError:
        return False
    return "next" in out(["ps", "-p", str(pid), "-o", "command="])


def free_percent() -> int | None:
    m = re.search(r"free percentage:\s*(\d+)%", out(["memory_pressure", "-Q"]))
    return int(m.group(1)) if m else None


def swap_text() -> str:
    m = re.search(r"used = (\S+)", out(["sysctl", "vm.swapusage"]))
    return f"swap used {m.group(1)}" if m else "swap unknown"


def check_memory() -> int:
    free = free_percent()
    if free is None:
        if sys.platform == "darwin":
            print("stack-guard: memory check skipped: memory_pressure is missing or failed.", file=sys.stderr)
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


def stack_home(tree: Path) -> Path:
    listing = out(["git", "-C", str(tree), "worktree", "list", "--porcelain"])
    first = next((ln.removeprefix("worktree ") for ln in listing.splitlines() if ln.startswith("worktree ")), "")
    return Path(first or tree).resolve()


def running_stacks(home: Path, own: Path) -> list[tuple[str, str]]:
    """(name, offset) of each live stack in the main checkout's .run other than `own`."""
    run = home / ".run"
    found = []
    for pidfile in [run / "console.pid", *sorted(run.glob("offset-*/console.pid"))]:
        if pidfile.parent.resolve() == own:
            continue
        try:
            pid = int(pidfile.read_text().strip())
        except (OSError, ValueError):
            continue
        if not alive(pid):
            continue
        offset = pidfile.parent.name.removeprefix("offset-") if pidfile.parent != run else "0"
        try:
            where = pidfile.with_name("console.rev").read_text().split()[0]
        except (OSError, IndexError):
            where = str(home)
        found.append((where, offset))
    return found


def check_stacks(tree: Path, run_dir: Path, limit: int) -> int:
    live = running_stacks(stack_home(tree), run_dir.resolve())
    if len(live) < limit:
        return 0
    names = ", ".join(f"{Path(w).name}" + (f" (offset {o})" if o != "0" else " (default)") for w, o in live)
    where, o = live[0]
    stop = f"make -C {where} down" + (f" OPS_PORT_OFFSET={o}" if o != "0" else "")
    print(f"stack-guard: refused: {len(live)} stacks already run: {names}. Stop one: {stop}", file=sys.stderr)
    return 1


def free_mb() -> int | None:
    """Memory a new process can still take, in MB: Linux's MemAvailable, or the free share of a Mac's memory."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    percent, total = free_percent(), out(["sysctl", "-n", "hw.memsize"]).strip()
    return int(total) * percent // 100 // 2**20 if percent is not None and total.isdigit() else None


def live_stacks(home: Path) -> list[str]:
    """`default` or `offset N` for each stack folder of the main checkout's .run that holds a live pid."""
    run = home / ".run"
    found: list[str] = []
    for folder in [run, *sorted(run.glob("offset-*"))]:
        for pidfile in sorted(folder.glob("*.pid")):
            try:
                os.kill(int(pidfile.read_text().strip()), 0)
            except PermissionError:
                pass
            except (OSError, ValueError, OverflowError):
                continue
            found.append("default" if folder == run else f"offset {folder.name.removeprefix('offset-')}")
            break
    return found


def note(tree: Path) -> int:
    live = live_stacks(stack_home(tree))
    if live:
        free = free_mb()
        memory = f"{free} MB free" if free is not None else "free memory unknown"
        print(
            f"make test: a stack is running ({', '.join(live)}) and shares this machine's memory and database "
            f"server with the tests: {memory}; the number of workers is unchanged"
        )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["check", "note"])
    ap.add_argument("--tree", default=".")
    ap.add_argument("--run-dir")
    ap.add_argument("--limit", type=int, default=LIMIT)
    a = ap.parse_args()
    if a.cmd == "note":
        return note(Path(a.tree))
    if a.run_dir is None:
        ap.error("check needs --run-dir")
    return check_memory() or check_stacks(Path(a.tree), Path(a.run_dir), a.limit)


if __name__ == "__main__":
    sys.exit(main())
