"""Docker containers a test or use-case run starts for itself, removed even when the run is killed.

`--rm` and a `finally` cover a run that ends normally. A run stopped by SIGTERM (a timeout, a parent script's kill) or
SIGKILL runs neither, and its containers were left running: 29 of one fake OAuth server and as many OPAs piled up
across builders' runs, about 4 GB of Docker memory. So every container is labelled with the pid of the process that
started it, and each start first removes the labelled containers whose process is gone.
Used by scripts and tests only, never by a running service.
"""

from __future__ import annotations

import os
import subprocess

OWNER = "ops.harness.owner"
# `docker run -d` returns once the container started. When Docker Desktop's start path is wedged it never returns and
# leaves the container in Created, so a start that takes longer than this fails with a message naming Docker.
# The same 60 s is DOCKER_TIMEOUT_MS in usecase-runner/src/harness.ts and OPS_DOCKER_TIMEOUT_S in scripts/stack.sh.
START_TIMEOUT_S = 60


def _docker(args: list[str], timeout_s: float) -> subprocess.CompletedProcess[str] | None:
    """`docker <args>`, or None when Docker does not answer within `timeout_s`."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, check=False, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return None


def run(args: list[str], start_timeout_s: float = START_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    """`docker run -d --rm <args>` owned by this process, after removing the containers of runs that have ended.

    A start that does not return in time removes the half-started container and fails naming Docker."""
    reap(start_timeout_s)
    cmd = ["run", "-d", "--rm", "--label", f"{OWNER}={os.getpid()}", *args]
    done = _docker(cmd, start_timeout_s)
    if done is not None:
        return done
    own = _docker(["ps", "-aq", "--filter", f"label={OWNER}={os.getpid()}"], start_timeout_s)
    if own is not None and own.stdout.split():
        _docker(["rm", "-f", *own.stdout.split()], start_timeout_s)
    message = f"Docker did not start the container within {start_timeout_s:g} s; restart Docker Desktop"
    return subprocess.CompletedProcess(["docker", *cmd], 124, "", message)


def owned_by(pid: int) -> list[str]:
    """The ids of the running containers `pid` started."""
    found = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"label={OWNER}={pid}"], capture_output=True, text=True, check=False
    )
    return found.stdout.split()


def reap(timeout_s: float = START_TIMEOUT_S) -> None:
    """Removes every labelled container, running or stuck in Created, whose starting process has exited.

    A Docker that does not answer in time is left for the start to report."""
    listed = _docker(
        [
            *("ps", "-a", "--filter", f"label={OWNER}", "--filter", "status=running", "--filter", "status=created"),
            *("--format", f'{{{{.ID}}}} {{{{.Label "{OWNER}"}}}}'),
        ],
        timeout_s,
    )
    if listed is None:
        return
    orphans: list[str] = []
    for line in listed.stdout.splitlines():
        cid, _, pid = line.partition(" ")
        if pid.isdigit() and not _alive(int(pid)):
            orphans.append(cid)
    if orphans:
        _docker(["rm", "-f", *orphans], timeout_s)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
