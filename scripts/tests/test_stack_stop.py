"""How scripts/stack.sh stops what it started, by failure mode: a process that outlives its stop while the script says
it stopped and forgets its pid, so the next start finds its port taken and nothing knows whose it is; and the
environment files of the one process, which hold every service's keys, left on disk after the stack is down.

Each test runs a copy of the script in an empty folder, so the checkout's own run folder is neither read nor written."""

from __future__ import annotations

import contextlib
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ops_service_kit.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
RUNNER = "uv run --directory services/runner-service python -m ops_runner"
TOOLS = "uv run --directory services/tools-service python -m ops_tools"
MONO = "uv run --directory services/mono python -m ops_mono"


@pytest.fixture
def stack(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    return tmp_path


def run(stack: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    base = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    base |= {"OPS_RUN_DIR": str(stack / "run"), "OPS_LOG_DIR": str(stack / "logs")}
    return subprocess.run(
        ["bash", "scripts/stack.sh", *args],
        cwd=stack,
        env=base | env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.fixture
def stubborn(stack: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A process that reads as the stack's runner and ignores the signal a stop sends."""
    process = subprocess.Popen(
        ["bash", "-c", f'trap "" TERM; exec -a "{RUNNER}" sleep 120'], cwd=stack, start_new_session=True
    )
    time.sleep(0.3)
    yield process
    process.kill()
    process.wait()


def test_a_stop_never_says_stopped_or_forgets_the_pid_of_a_process_that_still_runs(
    stack: Path, stubborn: subprocess.Popen[bytes]
) -> None:
    pidfile = stack / "run" / "runner.pid"
    pidfile.parent.mkdir()
    pidfile.write_text(f"{stubborn.pid}\n")
    (stack / "run" / "runner.rev").write_text(f"{stack} abc123\n")
    done = run(stack, "stop", "runner")
    said = done.stdout + done.stderr
    # Reaped if it ended, so a process that was killed does not read as still running.
    with contextlib.suppress(subprocess.TimeoutExpired):
        stubborn.wait(timeout=1)
    running = stubborn.poll() is None
    assert not (running and "runner: stopped" in said), f"the script said stopped while pid {stubborn.pid} ran: {said}"
    assert pidfile.exists() == running, f"running={running}, and the pid file {'stays' if pidfile.exists() else 'went'}"
    assert running == (done.returncode != 0), (done.returncode, said)


def test_stopping_the_one_process_removes_the_environment_files_that_hold_each_services_keys(stack: Path) -> None:
    assert run(stack, "mono-env", OPS_STACK_MONO="1").returncode == 0
    held = sorted(path.name for path in (stack / "run" / "mono").glob("*.env"))
    assert "agents.env" in held, held
    done = run(stack, "stop", "mono", OPS_STACK_MONO="1")
    assert done.returncode == 0, done.stderr
    left = sorted(path.name for path in (stack / "run" / "mono").glob("*.env"))
    assert left == [], f"still on disk after the stop: {left}"


def test_the_one_process_is_handed_no_environment_for_the_runner(stack: Path) -> None:
    """The runner executes code a team wrote, so it stays a process of its own and the one process, which holds every
    key and database login, is given nothing to start it with."""
    assert run(stack, "mono-env", OPS_STACK_MONO="1").returncode == 0
    held = sorted(path.stem for path in (stack / "run" / "mono").glob("*.env"))
    assert held and "runner" not in held, held


# A stop's waits are counted instead of slept: `sleep` is a stub that notes each tenth of a second asked of it.
@pytest.mark.parametrize(("service", "command"), [("runner", RUNNER), ("tools", TOOLS), ("mono", MONO)])
def test_a_stop_waits_longer_than_a_programs_own_longest_stop_before_it_kills(
    stack: Path, service: str, command: str
) -> None:
    """A service still inside its own stop time was killed after 5 s: its requests in flight were cut."""
    shim = stack / "shim"
    shim.mkdir()
    (shim / "sleep").write_text('#!/bin/sh\necho "$1" >>"$SLEPT"\n')
    (shim / "sleep").chmod(0o755)
    process = subprocess.Popen(
        ["bash", "-c", f'trap "" TERM; exec -a "{command}" sleep 120'], cwd=stack, start_new_session=True
    )
    try:
        time.sleep(0.3)
        (stack / "run").mkdir()
        (stack / "run" / f"{service}.pid").write_text(f"{process.pid}\n")
        (stack / "run" / f"{service}.rev").write_text(f"{stack} abc123\n")
        path = f"{shim}:{os.environ['PATH']}"
        done = run(
            stack,
            "stop",
            service,
            PATH=path,
            SLEPT=str(stack / "slept"),
            OPS_STACK_MONO="1" if service == "mono" else "0",
        )
    finally:
        process.kill()
        process.wait()
    waited = (stack / "slept").read_text().split().count("0.1") / 10
    fields = Settings.model_fields
    longest = fields["stop_wait_s"].default + 2 * fields["stop_exit_wait_s"].default
    assert waited > longest, f"{service}: killed after {waited} s of a stop that may take {longest} s: {done.stdout}"
