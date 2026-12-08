"""scripts/stack_guard.py, run before a stack starts: low free memory and a third running stack each load the Mac until
every lane's use cases time out. Memory is faked at the edge (memory_pressure, sysctl); stacks are pid files."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True, env=GIT_ENV)


def machine(tmp: Path, free: int, swap: str = "total = 1024.00M  used = 100.00M  free = 924.00M") -> dict[str, str]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "memory_pressure").write_text(f"#!/bin/sh\necho 'System-wide memory free percentage: {free}%'\n")
    (bin_dir / "sysctl").write_text(f"#!/bin/sh\necho 'vm.swapusage: {swap}'\n")
    for f in ("memory_pressure", "sysctl"):
        (bin_dir / f).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def guard(tree: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/stack_guard.py"),
            "check",
            "--tree",
            str(tree),
            "--run-dir",
            str(tree / ".run"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def repo_with_lanes(tmp: Path, names: list[str]) -> list[Path]:
    main = tmp / "main"
    subprocess.run(["git", "init", "-q", str(main)], check=True, env={**os.environ, **GIT_ENV})
    (main / "a").write_text("1")
    git(main, "add", ".")
    git(main, "commit", "-qm", "base")
    trees = [main]
    for n in names:
        wt = tmp / n
        git(main, "worktree", "add", "-q", "--detach", str(wt))
        trees.append(wt)
    return trees


def running(tree: Path, offset: int = 0) -> None:
    d = tree / ".run" / (f"offset-{offset}" if offset else "")
    d.mkdir(parents=True, exist_ok=True)
    (d / "console.pid").write_text(str(os.getpid()))


def test_under_15_percent_free_refuses_and_names_the_percentage(tmp_path: Path) -> None:
    trees = repo_with_lanes(tmp_path, ["lane-a"])
    out = guard(trees[1], machine(tmp_path, 12))
    assert out.returncode == 1 and "12%" in out.stdout + out.stderr and "15%" in out.stdout + out.stderr


def test_under_25_percent_warns_shows_swap_and_swap_alone_never_decides(tmp_path: Path) -> None:
    trees = repo_with_lanes(tmp_path, ["lane-a"])
    out = guard(trees[1], machine(tmp_path, 20, "total = 9000.00M  used = 8900.00M  free = 100.00M"))
    assert out.returncode == 0 and "warning" in out.stderr and "20%" in out.stderr and "8900" in out.stderr, out.stderr
    ok = guard(trees[1], machine(tmp_path, 60, "total = 9000.00M  used = 8900.00M  free = 100.00M"))
    assert ok.returncode == 0 and "warning" not in ok.stderr


def test_a_third_stack_is_refused_naming_the_two_running_and_how_to_stop_one(tmp_path: Path) -> None:
    a, b, c = repo_with_lanes(tmp_path, ["lane-a", "lane-b", "lane-c"])[1:]
    running(a)
    running(b, 36000)
    out = guard(c, machine(tmp_path, 60))
    msg = out.stdout + out.stderr
    assert out.returncode == 1 and "lane-a" in msg and "lane-b" in msg and "make -C" in msg and "down" in msg, msg
    # The stack being started again (a restart) is not a third one, and a stopped stack frees its slot.
    assert guard(a, machine(tmp_path, 60)).returncode == 0
    (b / ".run/offset-36000/console.pid").write_text(str(2**22 + 12345))
    assert guard(c, machine(tmp_path, 60)).returncode == 0
