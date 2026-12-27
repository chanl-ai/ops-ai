"""How scripts/stack.sh stops what it started, by failure mode: a process that outlives its stop while the script says
it stopped and forgets its pid, so the next start finds its port taken and nothing knows whose it is; the
environment files of the one process, which hold every service's keys, left on disk after the stack is down; the one
process left holding every port once its pid file is lost or names a dead pid; a dead pid file that answers for the mode
of the stack that runs; a `down` that does not say what it stopped; and a process of another stack, on a port this one
uses too, taken for this stack's own and stopped.

Each test runs a copy of the script in an empty folder, so the checkout's own run folder is neither read nor written."""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Generator, Iterator
from pathlib import Path

import pytest

from ops_service_kit.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
RUNNER = "uv run --directory services/runner-service python -m ops_runner"
TOOLS = "uv run --directory services/tools-service python -m ops_tools"
PLATFORM = "uv run --directory services/platform-service python -m ops_platform"
MONO = "uv run --directory services/mono python -m ops_mono"


@pytest.fixture
def stack(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/stack.sh").write_text((ROOT / "scripts/stack.sh").read_text())
    return tmp_path


def run(stack: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    base = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    base |= {"OPS_RUN_DIR": str(stack / "run"), "OPS_LOG_DIR": str(stack / "logs")}
    base |= free_ports()  # the script finds a lost process by its port, so it must never look at this machine's stack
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


@contextlib.contextmanager
def started(stack: Path, service: str, command: str) -> Generator[subprocess.Popen[bytes]]:
    """A process that reads as the stack's `service`, recorded in the run folder as a start records it."""
    process = subprocess.Popen(["bash", "-c", f'exec -a "{command}" sleep 120'], cwd=stack, start_new_session=True)
    try:
        time.sleep(0.3)
        (stack / "run").mkdir(exist_ok=True)
        (stack / "run" / f"{service}.pid").write_text(f"{process.pid}\n")
        (stack / "run" / f"{service}.rev").write_text(f"{stack} abc123\n")
        yield process
    finally:
        process.kill()
        process.wait()


def free_ports() -> dict[str, str]:
    """A free port for everything the script looks up by port, so it never meets the stack this machine runs."""
    names = "PLATFORM AGENTS TOOLS KB FILES DOCUMENTS MODELS RUNNER CONSOLE EMBED FAKE_OPENAI FAKE_BANK API_DOCS"
    with contextlib.ExitStack() as held:
        ports: dict[str, str] = {}
        for name in names.split():
            sock = held.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports[f"OPS_{name}_PORT"] = str(sock.getsockname()[1])
        return ports


def test_mono_in_the_environment_does_not_hide_a_separate_process_from_its_stop(stack: Path) -> None:
    with started(stack, "platform", PLATFORM) as process:
        done = run(stack, "stop", "platform", MONO="1")
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        assert process.poll() is not None, f"platform still runs after its stop: {done.stdout + done.stderr!r}"


@contextlib.contextmanager
def serving(
    stack: Path, module: str, port: str, run_dir: Path | None = None, files_port: str = ""
) -> Generator[subprocess.Popen[bytes]]:
    """A real `python -m <module>` that listens on `port`, started as a stack starts it: with its run folder (this
    stack's unless `run_dir` names another's) in its environment and, for the one process, in its command line."""
    owner = run_dir or stack / "run"
    folder = stack
    for part in module.split("."):
        folder /= part
        folder.mkdir(exist_ok=True)
        (folder / "__init__.py").touch()  # a package, so it is found before the installed one of that name
    (folder / "__main__.py").write_text(
        "import os, socket, time\n"
        "held = socket.create_server(('127.0.0.1', int(os.environ['SERVES'])))\n"
        "print('listening', flush=True)\n"
        "time.sleep(120)\n"
    )
    words = [f"{owner}/mono", "--worker-when", f"{owner}/mono/worker.go"] if module == "ops_mono" else []
    env = os.environ | {"SERVES": port, "OPS_RUN_DIR": str(owner), "OPS_FILES_URL": f"http://127.0.0.1:{files_port}"}
    process = subprocess.Popen(
        [sys.executable, "-m", module, *words], cwd=stack, env=env, stdout=subprocess.PIPE, start_new_session=True
    )
    try:
        assert process.stdout and process.stdout.readline() == b"listening\n"
        yield process
    finally:
        process.kill()
        process.communicate()


def record_dead_pid(stack: Path, service: str) -> None:
    ended = subprocess.Popen(["true"])
    ended.wait()
    (stack / "run").mkdir(exist_ok=True)
    (stack / "run" / f"{service}.pid").write_text(f"{ended.pid}\n")
    (stack / "run" / f"{service}.rev").write_text(f"{stack} abc123\n")


@pytest.mark.parametrize("pidfile", ["missing", "naming a dead pid"])
@pytest.mark.parametrize("mono", ["0", "1"])
def test_up_stops_the_one_process_that_lost_its_pid_file_and_no_other_program(
    stack: Path, mono: str, pidfile: str
) -> None:
    ports = free_ports()
    if pidfile != "missing":
        record_dead_pid(stack, "mono")
    with (
        serving(stack, "ops_mono", ports["OPS_KB_PORT"]) as lost,
        serving(stack, "other_program", ports["OPS_FILES_PORT"]) as other,
    ):
        done = run(stack, "stop-stale", OPS_STACK_MONO=mono, **ports)
        with contextlib.suppress(subprocess.TimeoutExpired):
            lost.wait(timeout=1)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        assert lost.poll() is not None, f"the one process still holds kb's port, its pid file {pidfile}: {said!r}"
        assert other.poll() is None, f"a program that is not the stack's was stopped: {said!r}"


# A dead pid file beside a separate process that runs, then each mode's alone once `up` has cleaned up for the other.
@pytest.mark.parametrize(
    ("dead", "live", "up", "mode"),
    [("mono", "platform", "", "0"), ("mono", "", "0", "0"), ("platform", "", "1", "1")],
)
def test_a_dead_pid_file_does_not_answer_for_the_mode(stack: Path, dead: str, live: str, up: str, mode: str) -> None:
    mono = up or "1"  # what MONO says; beside a running process it says the other mode
    record_dead_pid(stack, dead)
    if up:
        cleaned = run(stack, "stop-stale", OPS_STACK_MONO=up)
        assert cleaned.returncode == 0, cleaned.stderr
    with started(stack, live, PLATFORM) if live else contextlib.nullcontext() as process:
        said = run(stack, "mode", MONO=mono).stdout.strip()
        if process:
            run(stack, "stop", live, MONO=mono)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=1)
        ended = process is None or process.poll() is not None
        assert (said, ended) == (mode, True), f"mode {said} (not {mode}) from a dead {dead}.pid; stopped: {ended}"


@pytest.mark.parametrize("tool", ["lsof", "ss"])
def test_the_process_on_a_port_is_found_with_lsof_or_without_it(stack: Path, tool: str) -> None:
    if tool == "ss" and not shutil.which("ss"):
        pytest.skip("no ss on this machine")
    ports = free_ports()
    tools = stack / "bin"
    tools.mkdir()
    if tool == "ss":  # every program of this machine but lsof
        for folder in map(Path, os.environ["PATH"].split(":")):
            for program in folder.iterdir() if folder.is_dir() else ():
                if program.name != "lsof" and not (tools / program.name).is_symlink():
                    (tools / program.name).symlink_to(program.absolute())
    # With lsof the process holds a port that is not the one process's, so only the stand-in's answer finds it.
    port = ports["OPS_KB_PORT" if tool == "ss" else "OPS_CONSOLE_PORT"]
    with serving(stack, "ops_mono", port) as process:
        if tool == "lsof":
            (tools / "lsof").write_text(f"#!/bin/sh\necho {process.pid}\n")
            (tools / "lsof").chmod(0o755)
        path = str(tools) if tool == "ss" else f"{tools}:{os.environ['PATH']}"
        done = run(stack, "mode", PATH=path, **ports)
        assert (done.returncode, done.stdout.strip()) == (0, "1"), f"{tool} did not find it: {done.stderr}"


# What each command stops by its port or its command line, with no pid file: the module, and the port it holds.
@pytest.mark.parametrize(
    ("command", "module", "port"),
    [
        ("down", "ops_mono", "KB"),
        ("stop kb", "ops_mono", "KB"),
        ("stop-stale", "ops_mono", "KB"),
        ("stop-stale", "ops_kb", "KB"),
        ("stop console", "next", "CONSOLE"),
        ("stop embed", "next", "EMBED"),
        ("down", "next", "CONSOLE"),
        ("stop worker", "ops_agents.api.worker", ""),
        ("down", "ops_agents.api.worker", ""),
    ],
)
@pytest.mark.parametrize("owner", ["this stack", "another checkout", "an offset of this checkout"])
def test_a_process_with_no_pid_file_is_stopped_by_its_own_stack_alone(
    stack: Path, command: str, module: str, port: str, owner: str
) -> None:
    ports = free_ports()
    # An offset's run folder lies inside the default stack's, so the one is the start of the other.
    folders = {"this stack": "run", "another checkout": "other/run", "an offset of this checkout": "run/offset-400"}
    held = ports[f"OPS_{port}_PORT"] if port else "0"
    mono = "1" if module == "ops_mono" else "0"
    with serving(stack, module, held, stack / folders[owner], ports["OPS_FILES_PORT"]) as process:
        done = run(stack, *command.split(), OPS_STACK_MONO=mono, **ports)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        said = done.stdout + done.stderr
        stopped = process.poll() is not None
        assert stopped == (owner == "this stack"), f"{command}: {module} of {owner}, stopped: {stopped}; said {said!r}"


def test_a_use_cases_worker_that_inherits_the_run_folder_outlives_the_stop_of_the_stacks(stack: Path) -> None:
    """make hands OPS_RUN_DIR to everything it runs, so a use case's own worker has it too; its files port differs."""
    ports, own = free_ports(), free_ports()
    with serving(stack, "ops_agents.api.worker", "0", files_port=own["OPS_FILES_PORT"]) as worker:
        done = run(stack, "stop", "worker", OPS_STACK_MONO="0", **ports)
        with contextlib.suppress(subprocess.TimeoutExpired):
            worker.wait(timeout=1)
        assert worker.poll() is None, f"a use case's worker was stopped: {done.stdout + done.stderr!r}"


@pytest.mark.parametrize("infra", ["external", ""])
def test_up_leaves_a_fake_bank_it_did_not_start_alone_and_stops_its_own_leftover(stack: Path, infra: str) -> None:
    """With OPS_INFRA=external the fake bank is a sidecar: every `make up` took it for a leftover and stopped it."""
    ports = free_ports()
    with serving(stack, "fake_bank", ports["OPS_FAKE_BANK_PORT"]) as bank:
        done = run(stack, "stop-stale", OPS_INFRA=infra, **ports)
        with contextlib.suppress(subprocess.TimeoutExpired):
            bank.wait(timeout=1)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        left_alone = (bank.poll() is None, "fakebank" not in said)
        assert left_alone == ((True, True) if infra else (False, False)), f"OPS_INFRA={infra!r}: {said!r}"


def test_down_says_in_one_line_which_mode_it_stopped_and_nothing_when_nothing_ran(stack: Path) -> None:
    ports = free_ports()

    def down() -> list[str]:
        """What `down` says besides its line for each process it stopped."""
        done = run(stack, "down", **ports)
        assert done.returncode == 0, done.stderr
        return [line for line in (done.stdout + done.stderr).splitlines() if ": stopped (pid " not in line]

    assert down() == []
    for service, command, mode in (("mono", MONO, "MONO=1"), ("platform", PLATFORM, "MONO=0")):
        with started(stack, service, command):
            said = down()
        assert len(said) == 1 and mode in said[0], f"{service} ran; besides what it stopped, down said {said}"
    assert down() == []
