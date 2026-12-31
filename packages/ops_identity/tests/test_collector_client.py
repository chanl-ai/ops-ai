"""The client a service posts its spans with, by failure mode: a proxy variable, a netrc file or a CA variable an HTTP
client reads moves a post, adds a credential to it or stops it; a redirect takes the spans to another host; a CA file
that cannot be read stops a start without naming its variable, or prints the file or the address; a post that fails
prints the address or the collector's words; a collector that never answers holds a post past the wait the setting
gives it."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from ops_identity import collector_client
from ops_service_kit.settings import Settings

HOST = "127.0.0.1"
PATH = "/v1/traces"
KIND = "application/x-protobuf"
BODY = b"spans-3f1a"
STRAY = "stray-text-0c8e"
SECRET_PATH = "/s3cr3t-pass"
REASON = "reason-text-f00d"
# How long a start may take to be refused, and a receiver holds a post it never answers.
WAIT_S = 10.0
# How often a receiver looks whether it is to stop.
POLL_S = 0.02
# The wait the setting gives a post, and the time the post ends inside: far under the setting's own default.
POST_WAIT_S = 0.2
POST_ENDED_S = 2.0

# A start of one service, or of a process that runs two, as each service's entry point makes it.
START = """
import sys

from ops_identity import collector_client
from ops_service_kit.serve import Member, Service, main, main_all
from ops_service_kit.settings import environment


def build(_):
    raise AssertionError("built")


services = [Service(name=n, build=build, collector=collector_client) for n in ("ledger-service", "cards-service")]
if "several" in sys.argv:
    main_all("ledger-process", [Member(each, dict(environment())) for each in services])
else:
    main(services[0])
"""

# A service that writes one span and asks to stop, so the span leaves as the process ends.
ONE_SPAN = """
import os
import signal
from contextlib import asynccontextmanager

from opentelemetry import trace

from ops_identity import collector_client
from ops_service_kit.serve import Parts, Service, main


async def work(stop):
    with trace.get_tracer("strands.telemetry.tracer").start_as_current_span("chat"):
        pass
    os.kill(os.getpid(), signal.SIGTERM)
    await stop.wait()


@asynccontextmanager
async def build(_):
    yield Parts(listeners=(), run=work)


main(Service(name="ledger-service", build=build, collector=collector_client))
"""


@dataclass
class Receiver:
    """What a collector on 127.0.0.1 was sent: the connections it accepted and each request's path, headers, body."""

    port: int
    connections: int = 0
    posts: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list[tuple[str, dict[str, str], bytes]])

    @property
    def address(self) -> str:
        return f"http://{HOST}:{self.port}"


@contextmanager
def receiver(*, status: int | None = 200, location: str = "") -> Generator[Receiver]:
    """A collector on 127.0.0.1 that answers each post with `status`, with REASON as its reason phrase when the status
    is an error; with no status it holds the connection open."""
    held = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            got.posts.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            if status is None:
                held.wait(WAIT_S)
                return
            self.send_response(status, REASON if status >= 400 else None)
            if location:
                self.send_header("location", location)
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self) -> tuple[socket.socket, Any]:
            got.connections += 1
            return super().get_request()

    server = Server((HOST, 0), Handler)
    got = Receiver(port=server.server_address[1])
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": POLL_S}, daemon=True).start()
    try:
        yield got
    finally:
        held.set()
        server.shutdown()
        server.server_close()


def test_a_variable_an_http_client_reads_moves_no_post_and_adds_nothing_to_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    netrc = tmp_path / "netrc"
    netrc.write_text(f"machine {HOST} login exporter password {STRAY}\n")
    monkeypatch.setenv("NETRC", str(netrc))
    # Read for an https address alone: a client for a plain http one is made whatever this names.
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with receiver() as stray, receiver() as ours:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, stray.address)
        with closing(collector_client(Settings(telemetry_endpoint=ours.address))) as client:
            assert client.post(PATH, BODY, KIND) == 200
    assert stray.connections == 0, stray.posts
    ((path, headers, body),) = ours.posts
    assert (path, headers["content-type"], body) == (PATH, KIND, BODY)
    assert "authorization" not in headers, headers


def test_a_redirect_is_answered_as_its_status_and_not_followed() -> None:
    with (
        receiver() as stray,
        receiver(status=307, location=f"{stray.address}{PATH}") as redirecting,
        closing(collector_client(Settings(telemetry_endpoint=redirecting.address))) as client,
    ):
        assert client.post(PATH, BODY, KIND) == 307
    assert (stray.connections, len(redirecting.posts)) == (0, 1), stray.posts


@pytest.mark.parametrize("how", ["one", "several"], ids=["one service", "several services"])
def test_a_ca_file_that_cannot_be_read_stops_the_start_and_no_value_is_printed(tmp_path: Path, how: str) -> None:
    address = "https://127.0.0.1:4318/s3cr3t-pass"
    env = {
        **os.environ,
        "OPS_ENVIRONMENT": "dev",
        "OPS_TELEMETRY_ENDPOINT": address,
        "SSL_CERT_FILE": str(tmp_path / "missing.pem"),
    }
    ran = subprocess.run(
        [sys.executable, "-c", START, how], capture_output=True, text=True, env=env, timeout=WAIT_S, check=False
    )
    printed = ran.stdout + ran.stderr
    assert ran.returncode != 0 and "SSL_CERT_FILE" in printed, printed
    assert all(text not in printed for text in (address, "s3cr3t-pass", "missing.pem", "Traceback")), printed


@pytest.mark.parametrize("collector", ["answers 503", "refuses connections"])
def test_a_failed_post_prints_neither_the_address_nor_the_collectors_words(collector: str) -> None:
    with receiver(status=503) as failing:
        with closing(socket.socket()) as probe:
            probe.bind((HOST, 0))
            refusing = f"http://{HOST}:{probe.getsockname()[1]}"
        address = failing.address if collector == "answers 503" else refusing
        env = {**os.environ, "OPS_ENVIRONMENT": "dev", "OPS_TELEMETRY_ENDPOINT": address + SECRET_PATH}
        ran = subprocess.run(
            [sys.executable, "-c", ONE_SPAN], capture_output=True, text=True, env=env, timeout=WAIT_S, check=False
        )
    printed = ran.stdout + ran.stderr
    assert ran.returncode == 0, printed
    # Every line is the service's own JSON log line, and one of them says that the post failed.
    lines = [json.loads(line) for line in printed.splitlines() if line.strip()]
    said = [(line["level"], line["event"]) for line in lines if line["level"] != "info"]
    assert said == [("warning", "telemetry_export_failing")], printed
    # The post was made, to the whole address: what is absent below was there to be printed.
    assert [path for path, _, _ in failing.posts] == ([SECRET_PATH + PATH] if collector == "answers 503" else [])
    assert all(text not in printed for text in (address, SECRET_PATH, REASON, "refused", "Errno")), printed


def test_a_post_the_collector_never_answers_ends_after_the_wait_the_setting_gives_it() -> None:
    with receiver(status=None) as silent:
        settings = Settings(telemetry_endpoint=silent.address, telemetry_post_timeout_s=POST_WAIT_S)
        with closing(collector_client(settings)) as client:
            asked = time.monotonic()
            with pytest.raises(httpx.ReadTimeout):
                client.post(PATH, BODY, KIND)
            waited = time.monotonic() - asked
    assert (len(silent.posts), POST_WAIT_S <= waited < POST_ENDED_S) == (1, True), waited
