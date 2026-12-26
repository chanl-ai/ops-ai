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
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import uuid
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
        if _answers(url, "/health"):
            return cid, url
        raise RuntimeError(f"OPA container {cid[:12]} did not become healthy")
    except BaseException:
        stop(cid)
        raise


# How long an OPA may take to answer: under load a cold one, and several started at once, took more than 10 s.
START_S = 90.0


def _answers(url: str, path: str, says: str | None = None, *, running: Callable[[], bool] = lambda: True) -> bool:
    """Whether OPA answers on `path` in time, while it runs: with 200, or with the document `says`."""
    until = time.monotonic() + START_S
    while running() and time.monotonic() < until:
        with contextlib.suppress(httpx.HTTPError, ValueError):
            answer = httpx.get(f"{url}{path}", timeout=1)
            if answer.status_code == 200 and (says is None or answer.json() == {"result": says}):
                return True
        time.sleep(0.1)
    return False


# What `start` returns in place of a container id for an OPA process of its own.
PROCESS = "pid:"


# Ends OPA ($1) when the test process ($0) is gone, however that ended: a killed run and a run ended by its hang limit
# leave no time to stop it. Beside OPA and not around it, so that OPA's own end is seen at once.
_END_WITH_THE_TEST_PROCESS = 'while kill -0 "$0" && kill -0 "$1"; do sleep 1; done 2>/dev/null; kill "$1" 2>/dev/null'


def _own_process(program: str) -> tuple[str, str]:
    """An OPA process on a free local port serving the policy directory; returns (`pid:<n>`, its base URL)."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    # Only this OPA holds the value: with the port taken in between, another server answers there, a health check too.
    started_for = uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as folder, (Path(folder) / "errors").open("w+") as errors:
        own = Path(folder) / "own.json"
        own.write_text(json.dumps({"started_for": started_for}))
        # OPA otherwise asks GitHub for its latest version at start.
        opa = [program, "run", "--server", "--addr", f"127.0.0.1:{port}", "--log-level", "error"]
        process = subprocess.Popen(
            [*opa, "--skip-version-check", str(POLICY_DIR), str(own)],
            stdout=subprocess.DEVNULL,
            stderr=errors,
            start_new_session=True,
        )
        subprocess.Popen(
            ["sh", "-c", _END_WITH_THE_TEST_PROCESS, str(os.getpid()), str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        handle = f"{PROCESS}{process.pid}"
        if _answers(url, "/v1/data/started_for", started_for, running=lambda: process.poll() is None):
            return handle, url
        ended = "" if process.returncode is None else f" and ended with exit code {process.returncode}"
        stop(handle)
        errors.seek(0)
        said = errors.read().strip().splitlines()[-5:]
    raise RuntimeError("\n".join([f"OPA process {process.pid} did not answer on {url}{ended}", *said]))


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
