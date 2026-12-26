"""scripts/stack_guard.py, run before a stack starts: low free memory and a third running stack each load the Mac until
every lane's use cases time out. Memory is faked at the edge (memory_pressure, sysctl); stacks are pid files.
Its `note` command, run before a suite's tests: tests that share the machine with a running stack are slow or stop
with no stated cause, so one line says which stack runs and how much memory is free, and nothing when none runs."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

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


def guard(tree: Path, env: dict[str, str], run_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/stack_guard.py"),
            "check",
            "--tree",
            str(tree),
            "--run-dir",
            str(run_dir or tree / ".run"),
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


def running(main: Path, lane: Path, offset: int = 0, pid: int | None = None) -> subprocess.Popen[bytes] | None:
    """A stack as make/env.mk lays it out: its pids and stamp live in the main checkout's .run, whichever tree runs it.
    By default the pid is a live process whose command line says `next`, as the console's does."""
    d = main / ".run" / (f"offset-{offset}" if offset else "")
    d.mkdir(parents=True, exist_ok=True)
    proc = None
    if pid is None:
        proc = subprocess.Popen(["bash", "-c", "exec -a next-dev sleep 120"])
        pid = proc.pid
    (d / "console.pid").write_text(str(pid))
    (d / "console.rev").write_text(f"{lane} deadbeef\n")
    return proc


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
    if sys.platform == "darwin":  # memory_pressure failing on a Mac is said once, not skipped silently
        (tmp_path / "bin/memory_pressure").write_text("#!/bin/sh\nexit 1\n")
        gone = guard(trees[1], {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"})
        assert gone.returncode == 0 and gone.stderr.count("memory check skipped") == 1, gone.stderr


def test_a_third_stack_is_refused_naming_the_two_running_and_how_to_stop_one(tmp_path: Path) -> None:
    main, a, b, c = repo_with_lanes(tmp_path, ["lane-a", "lane-b", "lane-c"])
    procs = [running(main, a), running(main, b, 36000)]
    try:
        out = guard(c, machine(tmp_path, 60), main / ".run/offset-37000")
        msg = out.stdout + out.stderr
        assert out.returncode == 1 and "lane-a" in msg and "lane-b" in msg, msg
        assert f"make -C {a} down" in msg, msg
        # The stack being started again (a restart) is not a third one.
        assert guard(c, machine(tmp_path, 60), main / ".run/offset-36000").returncode == 0
        # A pid the system gave to another program is not a running stack, and a stopped one frees a slot.
        (main / ".run/offset-36000/console.pid").write_text(str(os.getpid()))
        assert guard(c, machine(tmp_path, 60), main / ".run/offset-37000").returncode == 0
        (main / ".run/offset-36000/console.pid").write_text(str(2**22 + 12345))
        assert guard(c, machine(tmp_path, 60), main / ".run/offset-37000").returncode == 0
    finally:
        for p in procs:
            if p:
                p.kill()
                p.wait()


def note(tree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/stack_guard.py"), "note", "--tree", str(tree)],
        capture_output=True,
        text=True,
        check=False,
    )


def pid_file(tree: Path, folder: str, content: str) -> Path:
    """`tree` is not a git checkout, so it is its own main checkout and its .run is the one read."""
    d = tree / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / "console.pid").write_text(content)
    return tree


@pytest.mark.parametrize(("folder", "named"), [(".run", "default"), (".run/offset-3", "offset 3")])
def test_note_says_in_one_line_which_stack_runs_and_the_free_memory(tmp_path: Path, folder: str, named: str) -> None:
    console = subprocess.Popen(["bash", "-c", "exec -a next-dev sleep 120"])
    try:
        said = note(pid_file(tmp_path, folder, str(console.pid)))
    finally:
        console.kill()
        console.wait()
    assert said.returncode == 0, said.stdout + said.stderr
    lines = said.stdout.splitlines()
    assert len(lines) == 1 and lines[0].startswith("make test: a stack is running"), said.stdout + said.stderr
    assert named in lines[0] and re.search(r"\b\d+ MB free\b", lines[0]), lines[0]
    other = "offset" if named == "default" else "default"
    assert other not in lines[0], "only the stack that runs is named"


@pytest.mark.parametrize(
    "content", [str(2**22 + 12345), "not a pid", pytest.param(str(os.getpid()), id="another process"), None]
)
def test_note_prints_nothing_when_no_console_pid_is_a_live_stack(tmp_path: Path, content: str | None) -> None:
    tree = tmp_path if content is None else pid_file(pid_file(tmp_path, ".run", content), ".run/offset-3", content)
    said = note(tree)
    assert (said.returncode, said.stdout) == (0, ""), said.stdout + said.stderr
