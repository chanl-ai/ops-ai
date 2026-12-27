"""scripts/stack.sh's alive(): a service whose pidfile names its own running process counts as up, and a pid the
system handed to something else does not. On a cloud box that was suspended, a process's elapsed time leaves out the
suspended time, so the worker looked younger than its pidfile and `make health` printed it DOWN while it ran.

Each test starts a real process whose command line reads as a service's, from a folder standing in for the stack."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

STACK = (Path(__file__).resolve().parents[2] / "scripts/stack.sh").read_text()
WORKER = "uv run --directory services/agents-service python -m ops_agents.api.worker"


def function(name: str) -> str:
    m = re.search(rf"^{name}\(\) \{{ .*\}}$\n", STACK, flags=re.M) or re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n", STACK, flags=re.M | re.S
    )
    assert m, f"stack.sh has no {name}()"
    return m.group(0)


FUNCTIONS = [
    f
    for f in ("unit_of", "pidfile", "stampfile", "module_of", "cmd_needle", "real_dir", "pid_cwd", "alive")
    if re.search(rf"^{f}\(\)", STACK, flags=re.M)
]


@pytest.fixture
def procs() -> Iterator[list[subprocess.Popen[bytes]]]:
    started: list[subprocess.Popen[bytes]] = []
    yield started
    for p in started:
        p.kill()
        p.wait()


def spawn(procs: list[subprocess.Popen[bytes]], cwd: Path, argv0: str) -> int:
    p = subprocess.Popen(["bash", "-c", f'exec -a "{argv0}" sleep 60'], cwd=cwd)
    procs.append(p)
    time.sleep(0.3)
    return p.pid


def alive(tree: Path, pid: int, written_ago: int, started_from: Path | None = None) -> bool:
    run = tree / ".run"
    run.mkdir(exist_ok=True)
    pidfile = run / "worker.pid"
    pidfile.write_text(f"{pid}\n")
    then = time.time() - written_ago
    os.utime(pidfile, (then, then))
    if started_from:  # every checkout shares one run folder; the stamp names the tree that started the service
        (run / "worker.rev").write_text(f"{started_from} abc123\n")
    script = "set -euo pipefail\nRUN_DIR=.run\n" + "".join(function(f) for f in FUNCTIONS) + "alive worker\n"
    done = subprocess.run(["bash", "-c", script], cwd=tree, capture_output=True, text=True, timeout=30, check=False)
    return done.returncode == 0


def test_a_worker_that_looks_younger_than_its_pidfile_is_up(
    tmp_path: Path, procs: list[subprocess.Popen[bytes]]
) -> None:
    pid = spawn(procs, tmp_path, WORKER)
    # The pidfile written an hour before the process's elapsed time says it started: a box resumed from suspend.
    assert alive(tmp_path, pid, written_ago=3600), "alive() read the stack's own worker as DOWN"


def test_a_worker_another_checkout_started_through_a_link_is_up(
    tmp_path: Path, procs: list[subprocess.Popen[bytes]]
) -> None:
    tree, review = tmp_path / "stack", tmp_path / "review"
    tree.mkdir()
    review.mkdir()
    (tmp_path / "link").symlink_to(review)
    pid = spawn(procs, review, WORKER)
    assert alive(tree, pid, written_ago=0, started_from=tmp_path / "link"), "alive() read make review's worker as DOWN"


@pytest.mark.parametrize(
    "other", ["a reused pid running another command", "the same module from another tree", "agents-service's process"]
)
def test_a_pid_that_is_not_this_stacks_worker_is_down(
    tmp_path: Path, procs: list[subprocess.Popen[bytes]], other: str
) -> None:
    tree, elsewhere = tmp_path / "stack", tmp_path / "other"
    tree.mkdir()
    elsewhere.mkdir()
    if other.startswith("a reused"):
        pid = spawn(procs, tree, "python -m some_other_program")
    elif other.startswith("agents"):
        pid = spawn(procs, tree, "uv run --directory services/agents-service python -m ops_agents.api")
    else:
        pid = spawn(procs, elsewhere, WORKER)
    assert not alive(tree, pid, written_ago=0), f"alive() took {other} for the worker"


def running(procs: list[subprocess.Popen[bytes]], run: Path, svc: str, env: dict[str, str]) -> None:
    """A process recorded as the running `svc`, started with `env`. Python, since macOS hides the environment of the
    system's own binaries."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env={**os.environ, **env})
    procs.append(p)
    time.sleep(0.3)
    (run / f"{svc}.pid").write_text(f"{p.pid}\n")


def stopped_by_up(run: Path, env: dict[str, str]) -> list[str]:
    """What `stop-stale`, the first thing `make up` does, stops when every service runs this checkout's code."""
    stubs = (
        "MONO_SERVICES=(agents files)\nport_of() { echo 0; }\nlistener() { return 1; }\n"
        "stop_moved() { :; }\nstack_cmd_pids() { :; }\nstale_why() { :; }\nours_listener() { return 1; }\n"
        'alive() { [[ -f "$RUN_DIR/$1.pid" ]]; }\nstop() { echo "stopped $1"; }\n'
    )
    found = [
        function(f)
        for f in (
            "unit_of",
            "pidfile",
            "pid_env",
            "migrations_of",
            "setting_of",
            "settings_why",
            "stop_other_mode",
            "lost_mono",
            "stop_stale",
        )
        if re.search(rf"^{f}\(\)", STACK, flags=re.M)
    ]
    script = f"set -euo pipefail\nRUN_DIR={run}\nMONO=0\nCHECKED=(agents files console)\n" + stubs + "".join(found)
    done = subprocess.run(
        ["bash", "-c", script + "stop_stale\n"],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return [line.split()[1] for line in done.stdout.splitlines() if line.startswith("stopped ")]


DB = "postgresql+asyncpg://ops:ops@localhost:5477/"


def test_up_on_another_database_restarts_the_services_that_hold_one(
    tmp_path: Path, procs: list[subprocess.Popen[bytes]]
) -> None:
    """`make up` with another database left every service on the old one, seeded nothing into the new one, ended 0."""
    for svc in ("agents", "files", "console"):  # the console holds no database
        running(procs, tmp_path, svc, {"OPS_DATABASE_URL": f"{DB}ops_runtime", "OPS_FILES_PUBLIC_URL": ""})
    same = {"OPS_DATABASE_URL": f"{DB}ops_runtime", "OPS_FILES_PUBLIC_URL": ""}
    assert stopped_by_up(tmp_path, same) == []
    assert stopped_by_up(tmp_path, {**same, "OPS_DATABASE_URL": f"{DB}ops_qa"}) == ["agents", "files"]


def test_up_with_another_public_files_address_restarts_files_alone(
    tmp_path: Path, procs: list[subprocess.Popen[bytes]]
) -> None:
    """Blanking OPS_FILES_PUBLIC_URL left the running files-service handing out the old address."""
    then = {"OPS_DATABASE_URL": f"{DB}ops_runtime", "OPS_FILES_PUBLIC_URL": "https://box.example/api/files"}
    for svc in ("agents", "files"):
        running(procs, tmp_path, svc, then)
    assert stopped_by_up(tmp_path, then) == []
    assert stopped_by_up(tmp_path, {**then, "OPS_FILES_PUBLIC_URL": ""}) == ["files"]
