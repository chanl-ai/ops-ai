"""A private OPA for one test session or use-case run, never the compose OPA on :8181.

Every tools-service that starts writes its review key and gateway policy into the OPA it is given. With one shared
OPA, a dev stack, another session's use case, or a working tree with a different policy rewrote them under a running
suite, and approval tokens the suite had signed were refused ("approval token is not signed by the review service").
Each caller here gets its own container on a free port, serving the same policy directory compose mounts (the
policy and its `data.json`); the gateway under test then writes its own key and policy into it.
Where there is no docker (OPS_INFRA=external) and an `opa` program is on PATH, each caller gets its own OPA process
instead: the workers of a parallel run are callers too, and on one OPA a test that rewrites its data turned the
other workers' approved writes into refusals.
Used by scripts and tests only, never by a running service.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import signal
import socket
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import httpx

from ops_service_kit import harness_containers
from ops_service_kit.settings import Settings

# The directory compose mounts at /policy: gateway.rego and data.json (the registered identities).
POLICY_DIR = Path(__file__).resolve().parents[4] / "services" / "tools-service" / "policy"
IMAGE = "openpolicyagent/opa:1.21.4"


def start() -> tuple[str, str]:
    """Starts a container and returns (its id, its base URL) once OPA answers its health check. In the devcontainer
    (OPS_INFRA=external) there is no docker to start one: with an `opa` program on PATH it starts a process of its
    own, and without one it returns the compose project's own OPA side container with no id, which every worker of a
    parallel run then shares."""
    settings = Settings()
    if settings.infra == "external":
        program = shutil.which("opa")
        return ("", settings.opa_url) if program is None else _own_process(program)
    # OPA 1.x listens on localhost inside the container by default, which a published port cannot reach.
    started = harness_containers.run(
        [
            *("-p", "127.0.0.1::8181", "-v", f"{POLICY_DIR}:/policy:ro", IMAGE),
            *("run", "--server", "--addr", "0.0.0.0:8181", "--log-level", "error", "/policy"),
        ]
    )
    started.check_returncode()
    cid = started.stdout.strip()
    try:
        bound = subprocess.run(["docker", "port", cid, "8181/tcp"], capture_output=True, text=True, check=True).stdout
        url = f"http://127.0.0.1:{bound.splitlines()[0].rsplit(':', 1)[1]}"
        if _healthy(url, within_s=10):
            return cid, url
        raise RuntimeError(f"OPA container {cid[:12]} did not become healthy")
    except BaseException:
        stop(cid)
        raise


def _healthy(url: str, *, within_s: float, running: Callable[[], bool] = lambda: True) -> bool:
    """Whether OPA answers its health check within the time, while it runs."""
    until = time.monotonic() + within_s
    while running() and time.monotonic() < until:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                return True
        time.sleep(0.1)
    return False


# What `start` returns in place of a container id for an OPA process of its own.
PROCESS = "pid:"


# Runs OPA and ends it when the test process ($0) is gone, however that ended: a killed run and a run ended by its
# hang limit leave no time to stop it.
_UNTIL_ITS_PARENT_GOES = '"$@" & opa=$!; while kill -0 "$0" 2>/dev/null; do sleep 1; done; kill "$opa"'


def _own_process(program: str) -> tuple[str, str]:
    """An OPA process on a free local port serving the policy directory; returns (`pid:<n>`, its base URL)."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    # OPA otherwise asks GitHub for its latest version at start.
    opa = [program, "run", "--server", "--addr", f"127.0.0.1:{port}", "--log-level", "error", "--skip-version-check"]
    opa.append(str(POLICY_DIR))
    process = subprocess.Popen(
        ["sh", "-c", _UNTIL_ITS_PARENT_GOES, str(os.getpid()), *opa],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    handle = f"{PROCESS}{process.pid}"
    # Longer than for a container: every worker of a run starts its own at once, and only one that ended is given up on.
    if _healthy(url, within_s=90, running=lambda: process.poll() is None):
        return handle, url
    stop(handle)
    raise RuntimeError(f"OPA process {process.pid} did not become healthy on {url}")


def stop(cid: str) -> None:
    if not cid:
        return
    if cid.startswith(PROCESS):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(int(cid.removeprefix(PROCESS)), signal.SIGTERM)
        return
    subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)


_session: str | None = None


def session_url() -> str:
    """One OPA for this test process, started on first use and removed when the process exits."""
    global _session
    if _session is None:
        cid, _session = start()
        atexit.register(stop, cid)
    return _session


@contextmanager
def opa_server() -> Generator[str]:
    cid, url = start()
    try:
        yield url
    finally:
        stop(cid)
