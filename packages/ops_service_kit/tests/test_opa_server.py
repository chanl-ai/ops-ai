"""opa_server where no container runs (OPS_INFRA=external), against a stand-in `opa` program on PATH."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

import httpx
import pytest

from ops_service_kit import opa_server

# The configured OPA every caller shares. Nothing listens there.
SHARED = "http://127.0.0.1:1"

# `opa run --server --addr host:port ...`: a health check and a data document per path, held in memory. It leaves a file
# named after its pid next to itself before it listens, so the fixture can end whatever is still running.
STAND_IN = f"""#!{sys.executable}
import argparse, http.server, json, os, pathlib

parser = argparse.ArgumentParser()
parser.add_argument("--addr", required=True)
host, port = parser.parse_known_args()[0].addr.rsplit(":", 1)
(pathlib.Path(__file__).parent / f"{{os.getpid()}}.pid").touch()
data = {{}}


class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, status, body=None):
        raw = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.answer(200, {{"result": data[self.path]}} if self.path in data else {{}})

    def do_PUT(self):
        data[self.path] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.answer(204)

    def log_message(self, *args):
        pass


http.server.ThreadingHTTPServer((host, int(port)), Handler).serve_forever()
"""

# A run that starts an OPA, prints its URL and waits. It ends by itself when its stdin closes.
RUN = """
import sys
from ops_service_kit import opa_server
print(opa_server.start()[1], flush=True)
sys.stdin.read()
"""


@pytest.fixture(autouse=True)
def opa_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    exe = tmp_path / "opa"
    exe.write_text(STAND_IN)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("OPS_INFRA", "external")
    monkeypatch.setenv("OPS_OPA_URL", SHARED)
    try:
        yield
    finally:
        for started in tmp_path.glob("*.pid"):
            with suppress(ProcessLookupError):
                os.kill(int(started.stem), signal.SIGKILL)


def _answers(url: str) -> bool:
    try:
        return httpx.get(f"{url}/health", timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


def _stops_answering(url: str, within_s: float = 5) -> bool:
    deadline = time.monotonic() + within_s
    while _answers(url):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def test_each_caller_gets_an_opa_of_its_own() -> None:
    first_handle, first = opa_server.start()
    second_handle, second = opa_server.start()
    try:
        assert len({SHARED, first, second}) == 3, f"callers share an OPA: {first} and {second}"

        httpx.put(f"{first}/v1/data/gateway/key", json="first").raise_for_status()
        assert httpx.get(f"{first}/v1/data/gateway/key").json() == {"result": "first"}
        assert httpx.get(f"{second}/v1/data/gateway/key").json() == {}

        opa_server.stop(first_handle)
        assert _stops_answering(first)
        assert _answers(second)
    finally:
        opa_server.stop(second_handle)


def test_an_opa_ends_with_the_run_that_started_it_even_a_killed_one() -> None:
    run = subprocess.Popen([sys.executable, "-c", RUN], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert run.stdout is not None
        url = run.stdout.readline().strip()
        assert url not in ("", SHARED), f"the run has no OPA of its own: {url!r}"
        assert _answers(url)

        run.kill()
        run.wait()
        assert _stops_answering(url), f"{url} still answers after its run was killed"
    finally:
        run.kill()
        run.wait()
        for pipe in (run.stdin, run.stdout):
            if pipe is not None:
                pipe.close()
