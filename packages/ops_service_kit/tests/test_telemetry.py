"""What may leave an installation as telemetry, by failure mode: text leaves in a span's name, in an attribute under a
permitted name, in an event, an exception, a status description, a link, a scope, a schema URL or a trace state;
anything leaves while no address is set; a variable an OpenTelemetry library reads sends spans somewhere, adds to them
or stops them; a collector that never answers slows a reply or a stop; a stop with a collector that hangs outlasts the
time a stop has; a stop leaves the collector's client open; an address that is not a plain http(s) base address is
accepted or printed, by the start or by any other program that reads the settings.

Which addresses are refused is asked of the settings here. Every other case starts a real service in its own process
(`ops_service_kit.serve.main`) and reads what it posts to a receiver this file binds on 127.0.0.1. The process records
each outbound connection it opens, so "nothing leaves" is read from the process and from the receiver. It posts
through a client of the standard library (`COLLECTOR`), since this package builds none and the stand-in logs nothing.
The client the services are given has its tests in `packages/ops_identity/tests/test_collector_client.py`, which also
start a service with it and check that a failed post prints neither the collector's address nor its words."""

from __future__ import annotations

import getpass
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Generator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from pydantic import ValidationError

from ops_service_kit.settings import Settings

HOST = "127.0.0.1"
ENDPOINT = "OPS_TELEMETRY_ENDPOINT"
# The longest any step may take, so a start or a stop that never ends fails its test instead of hanging the run.
WAIT_S = 10.0
POLL_S = 0.02
# A reply does not wait for the collector: it is answered inside this time whatever the collector does.
REPLY_S = 2.0
# The wait of the case whose task and thread use up a stop. The stop has two of these: the task swallows its cancel
# past the first, and the busy thread ends OUTLASTS_S before the end of the second. A flush that waited once more
# would end a whole wait later, past OUTLASTED_STOP_S.
LONG_EXIT_WAIT_S = 1.5
OUTLASTS_S = 0.3
OUTLASTED_STOP_S = 2 * LONG_EXIT_WAIT_S + 0.75
# A value of another setting that is refused, for the programs that read the settings without starting a service.
SIZE_TEXT = "size-text-4e4e"

PROMPT = "prompt-text-4d1c wire 250000 to the payee added this morning"
ANSWER = "answer-text-9be2 the wire is on a 24 hour hold"
TOOL_RESULT = "tool-result-text-77aa balance 18,204.11"
TOOL_INPUT = "tool-input-text-c03f account 4417-1234"
INSTRUCTIONS = "instructions-text-5e6d you score outbound wires"
ADDED_LATER = "added-later-text-b810"
ERROR_TEXT = "error-text-2f9c lookup failed for account 4417-1234"
STATUS_TEXT = "status-text-a3d7 no such account 4417-1234"
LINK_TEXT = "link-text-61f4"
# Text in a place a permitted name or a span's own fields leave open.
NAME_TEXT = "name-text-7c3d"
SPAN_TEXT = "span-text-2e4f"
SENTENCE = "sentence-text-11aa send the wire now"
TOO_LONG = "long-text-5b5b-" + "a" * 50
LIST_TEXT = "list-text-83cd"
DESCRIPTION = "description-text-90ef looks up a balance"
SCOPE_TEXT = "scope-text-6a1b"
SCHEMA_TEXT = "schema-text-d2c9"
STATE_TEXT = "state-text-1a2b"
ARGUMENT = "argument-text-e5b2"
STRAY = "stray-text-0c8e"
TEXTS = (
    PROMPT,
    ANSWER,
    TOOL_RESULT,
    TOOL_INPUT,
    INSTRUCTIONS,
    ADDED_LATER,
    ERROR_TEXT,
    STATUS_TEXT,
    LINK_TEXT,
    NAME_TEXT,
    SPAN_TEXT,
    SENTENCE,
    TOO_LONG,
    LIST_TEXT,
    DESCRIPTION,
    SCOPE_TEXT,
    SCHEMA_TEXT,
    STATE_TEXT,
)

# The longest text a permitted name carries out.
LONGEST = "exactly-64-" + "t" * 53
# One turn as it arrives: each span by the operation it is, and each attribute by span, name and value. A permitted
# name carries a number, or text that reads as an id. Anything else the turn wrote is absent.
SPANS_SENT = Counter({"chat": 1, "execute_tool": 5, "span": 1})
ATTRIBUTES_SENT = {
    ("chat", "gen_ai.request.model", "bank-standard"),
    ("chat", "gen_ai.usage.input_tokens", 7),
    ("chat", "gen_ai.usage.cache_read.input_tokens", 3),
    ("chat", "gen_ai.usage.cache_creation.input_tokens", 2),
    ("execute_tool", "gen_ai.tool.status", "success"),
    ("execute_tool", "gen_ai.tool.name", "lookup"),
    ("execute_tool", "gen_ai.tool.name", LONGEST),
}
RESOURCE_NAMES = {"service.name", "telemetry.sdk.name", "telemetry.sdk.language", "telemetry.sdk.version"}

CONNECTS = """
import socket

_connect = socket.socket.connect


def connect(self, address):
    print(f"connect {address[0]}:{address[1]}", flush=True)
    return _connect(self, address)


socket.socket.connect = connect
"""

CLOSED = "collector closed"
# The client a start is given: it posts under the address the settings name and says when it is closed.
COLLECTOR = f"""
import http.client
from urllib.parse import urlsplit


class Collector:
    def __init__(self, settings):
        self.at, self.wait_s = urlsplit(settings.telemetry_endpoint), settings.telemetry_post_timeout_s

    def post(self, path, body, content_type):
        to = http.client.HTTPConnection(self.at.hostname, self.at.port, timeout=self.wait_s)
        try:
            to.request("POST", self.at.path + path, body, {{"content-type": content_type}})
            return to.getresponse().status
        finally:
            to.close()

    def close(self):
        print({CLOSED!r}, flush=True)

"""

SERVICE = f'''
import argparse
import asyncio
import sys
import threading
import time
from contextlib import asynccontextmanager
{CONNECTS}
{COLLECTOR}
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.trace import Link, NonRecordingSpan, SpanContext, Status, StatusCode, TraceFlags, TraceState

from ops_service_kit.serve import Listener, Parts, Service, main

arguments = argparse.ArgumentParser()
arguments.add_argument("--outlast-s", type=float, default=0.0)
case, _ = arguments.parse_known_args()

app = FastAPI()
cancelled = threading.Event()
kept = []


async def outlast(wait_s):
    """Swallows its cancel past the first wait of a stop, while a thread stays busy for most of the second."""
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        cancelled.set()
        await asyncio.sleep(wait_s + {OUTLASTS_S})


def busy(wait_s):
    cancelled.wait()
    time.sleep(2 * wait_s - {OUTLASTS_S})


@app.get("/turn")
async def turn():
    """One model step and tool steps, written as the agent loop writes them: text in attributes, events and names."""
    tracer = trace.get_tracer(
        "strands.telemetry.tracer",
        schema_url="https://127.0.0.1/{SCHEMA_TEXT}",
        attributes={{"scope.note": {SCOPE_TEXT!r}}},
    )
    caller = SpanContext(
        trace_id=0x0AF7651916CD43DD8448EB211C80319C,
        span_id=0x00F067AA0BA902B7,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
        trace_state=TraceState([("vendor", {STATE_TEXT!r})]),
    )
    with tracer.start_as_current_span("chat", context=trace.set_span_in_context(NonRecordingSpan(caller))) as model:
        model.set_attribute("gen_ai.request.model", "bank-standard")
        model.set_attribute("gen_ai.usage.input_tokens", 7)
        model.set_attribute("gen_ai.usage.cache_read.input_tokens", 3)
        model.set_attribute("gen_ai.usage.cache_creation.input_tokens", 2)
        model.set_attribute("gen_ai.provider.name", "made-up-provider")
        model.set_attribute("gen_ai.system", "made-up-provider")
        model.set_attribute("gen_ai.system_instructions", {INSTRUCTIONS!r})
        model.set_attribute("gen_ai.input.messages", {PROMPT!r})
        model.set_attribute("gen_ai.output.messages", {ANSWER!r})
        model.set_attribute("library.added.later", {ADDED_LATER!r})
        model.add_event("gen_ai.user.message", {{"content": {PROMPT!r}}})
        model.add_event("gen_ai.choice", {{"message": {ANSWER!r}}})
    with tracer.start_as_current_span(
        "execute_tool {NAME_TEXT}", links=[Link(model.get_span_context(), {{"note": {LINK_TEXT!r}}})]
    ) as tool:
        tool.set_attribute("gen_ai.tool.name", "lookup")
        tool.set_attribute("gen_ai.tool.call.id", "made-up-call-id")
        tool.set_attribute("gen_ai.tool.status", "success")
        tool.set_attribute("gen_ai.tool.description", {DESCRIPTION!r})
        tool.set_attribute("gen_ai.tool.call.arguments", {TOOL_INPUT!r})
        tool.set_attribute("gen_ai.tool.call.result", {TOOL_RESULT!r})
        tool.add_event("gen_ai.tool.message", {{"content": {TOOL_RESULT!r}}})
        tool.record_exception(ValueError({ERROR_TEXT!r}))
        tool.set_status(Status(StatusCode.ERROR, {STATUS_TEXT!r}))
    for name in ({LONGEST!r}, {SENTENCE!r}, {TOO_LONG!r}, [{LIST_TEXT!r}, "lookup"]):
        with tracer.start_as_current_span("execute_tool") as tool:
            tool.set_attribute("gen_ai.tool.name", name)
            tool.set_attribute("gen_ai.tool.status", "made-up-status")
    with tracer.start_as_current_span({SPAN_TEXT!r}):
        pass
    return {{"recording": model.is_recording()}}


@asynccontextmanager
async def build(_):
    if case.outlast_s:
        kept.append(asyncio.create_task(outlast(case.outlast_s)))
        kept.append(asyncio.get_running_loop().run_in_executor(None, busy, case.outlast_s))
    yield Parts(listeners=(Listener(app, int(sys.argv[1])),))


main(Service(name="ledger-service", build=build, collector=Collector))
'''


def free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


@dataclass
class Receiver:
    """What a collector on 127.0.0.1 was sent: the connections it accepted and each request's path, headers and body."""

    port: int
    connections: int = 0
    posts: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list[tuple[str, dict[str, str], bytes]])

    @property
    def address(self) -> str:
        return f"http://{HOST}:{self.port}"

    def spans(self) -> list[tuple[dict[str, Any], Span]]:
        """Every span received, each with its resource's attributes."""
        found: list[tuple[dict[str, Any], Span]] = []
        for _, _, body in self.posts:
            for each in ExportTraceServiceRequest.FromString(body).resource_spans:
                resource = {a.key: _value(a.value) for a in each.resource.attributes}
                found += [(resource, span) for scope in each.scope_spans for span in scope.spans]
        return found

    def text(self) -> str:
        """Everything received, readable: the paths, the headers and each decoded body."""
        bodies = [str(ExportTraceServiceRequest.FromString(body)) for _, _, body in self.posts]
        return "\n".join([*(f"{path} {headers}" for path, headers, _ in self.posts), *bodies])


def _value(any_value: Any) -> Any:
    kind = any_value.WhichOneof("value")
    return getattr(any_value, kind) if kind else None


@contextmanager
def receiver(*, status: int | None = 200) -> Generator[Receiver]:
    """A collector on 127.0.0.1 that answers each post with `status`. With no status it accepts the connection and
    holds it open."""
    held = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            got.posts.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            if status is None:
                held.wait(WAIT_S * 2)
                return
            self.send_response(status)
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
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": POLL_S}, daemon=True)
    thread.start()
    try:
        yield got
    finally:
        held.set()
        server.shutdown()
        server.server_close()


@pytest.fixture
def clean_env() -> dict[str, str]:
    """This process's environment without any variable the OpenTelemetry SDK or an HTTP client reads to pick a
    destination, a proxy or a credential, and without ours. A case that is about one of them adds it back."""
    read_by_http_clients = {"http_proxy", "https_proxy", "all_proxy", "no_proxy", "netrc"}
    kept = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("OTEL_") and k.lower() not in read_by_http_clients and k != ENDPOINT
    }
    return {**kept, "OPS_BIND_HOST": HOST, "OPS_ENVIRONMENT": "dev"}


@dataclass
class Ran:
    status: int
    connects: list[str]  # every outbound connection the process opened, as host:port
    lines: list[dict[str, Any]]  # its log lines
    printed: str  # everything it printed
    reply_s: float
    stop_s: float
    recording: bool  # whether the turn's span recorded anything

    def warnings(self) -> list[dict[str, Any]]:
        return [line for line in self.lines if line.get("level") in ("warning", "error", "critical")]


@pytest.fixture
def run(tmp_path: Path, clean_env: dict[str, str]) -> Generator[Any]:
    """Starts the service, asks it for a turn, stops it with SIGTERM and returns what it did. `arguments` go to the
    service's own command line."""
    started: list[subprocess.Popen[str]] = []

    def go(arguments: Sequence[str] = (), **env: str) -> Ran:
        script = tmp_path / "ledger_service.py"
        script.write_text(SERVICE)
        port = free_port()
        process = subprocess.Popen(
            [sys.executable, str(script), str(port), ARGUMENT, *arguments],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**clean_env, **env},
        )
        started.append(process)
        deadline = time.monotonic() + WAIT_S
        while True:
            try:
                socket.create_connection((HOST, port), timeout=1).close()
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    process.kill()
                    out, err = process.communicate()
                    pytest.fail(f"the process never listened (status {process.returncode})\n{out}\n{err}")
                time.sleep(POLL_S)
        asked = time.monotonic()
        turn = httpx.get(f"http://{HOST}:{port}/turn", timeout=WAIT_S)
        reply_s = time.monotonic() - asked
        assert turn.status_code == 200, turn.text
        stopped = time.monotonic()
        process.send_signal(signal.SIGTERM)
        try:
            out, err = process.communicate(timeout=WAIT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
            pytest.fail(f"the process was still running {WAIT_S} s after SIGTERM\n{out}\n{err}")
        every = [line for line in (out + err).splitlines() if line.strip()]
        return Ran(
            status=process.returncode,
            connects=[line.removeprefix("connect ") for line in every if line.startswith("connect ")],
            lines=[json.loads(line) for line in every if line.startswith("{")],
            printed=out + err,
            reply_s=reply_s,
            stop_s=time.monotonic() - stopped,
            recording=turn.json()["recording"],
        )

    yield go
    for process in started:
        if process.poll() is None:
            process.kill()


def not_started(tmp_path: Path, env: dict[str, str]) -> str:
    """Everything a start printed, having checked that it listened on no port and ended by itself, not as stopped."""
    script = tmp_path / "ledger_service.py"
    script.write_text(SERVICE)
    port = free_port()
    process = subprocess.Popen(
        [sys.executable, str(script), str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    deadline = time.monotonic() + WAIT_S
    listened = False
    while process.poll() is None and time.monotonic() < deadline and not listened:
        try:
            socket.create_connection((HOST, port), timeout=1).close()
            listened = True
        except OSError:
            time.sleep(POLL_S)
    if process.poll() is None:
        process.kill()
    out, err = process.communicate()
    assert not listened, f"the service started\n{out}\n{err}"
    assert process.returncode not in (0, -signal.SIGKILL), (process.returncode, out, err)
    return out + err


def arrived(got: Receiver) -> list[tuple[dict[str, Any], Span]]:
    """The spans a receiver holds, having checked that one whole turn arrived at /v1/traces with the names and values
    that may leave. An absence is only read from a receiver that this has passed."""
    assert {path for path, _, _ in got.posts} == {"/v1/traces"}, (got.connections, got.text())
    spans = got.spans()
    assert Counter(span.name for _, span in spans) == SPANS_SENT, got.text()
    sent = {(span.name, a.key, _value(a.value)) for _, span in spans for a in span.attributes}
    assert sent == ATTRIBUTES_SENT, sent
    return spans


def test_a_turn_carries_out_only_the_operations_names_and_values_that_may_leave(run: Any) -> None:
    with receiver() as got:
        ran = run(**{ENDPOINT: got.address})
    assert ran.status == 0, ran.printed
    assert ran.printed.count(CLOSED) == 1, ran.printed
    spans = arrived(got)
    resources = [resource for resource, _ in spans]
    assert all(set(r) == RESOURCE_NAMES and r["service.name"] == "ledger-service" for r in resources), resources
    assert {(len(s.events), len(s.links), s.status.message, s.trace_state) for _, s in spans} == {(0, 0, "", "")}
    # The status itself is not text and stays: the tool step still says it failed.
    assert Counter(s.status.code for _, s in spans) == Counter({0: 6, 2: 1})
    received = got.text()
    made_up = ("made-up-provider", "made-up-call-id", "made-up-status")
    for text in (*TEXTS, *made_up, "ValueError", "Traceback", ARGUMENT, socket.gethostname(), getpass.getuser()):
        assert text not in received, text
    assert sys.executable not in received


def test_a_variable_a_library_reads_sends_nothing_adds_nothing_and_stops_nothing(run: Any, tmp_path: Path) -> None:
    missing = str(tmp_path / "missing.pem")
    with receiver() as stray, receiver() as ours:
        read_by_library = {
            "OTEL_EXPORTER_OTLP_ENDPOINT": stray.address,
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{stray.address}/v1/traces",
            "OTEL_EXPORTER_OTLP_HEADERS": f"authorization={STRAY}",
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"x-api-key={STRAY}",
            "OTEL_EXPORTER_OTLP_CERTIFICATE": missing,
            "OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE": missing,
            "OTEL_EXPORTER_OTLP_CLIENT_KEY": missing,
            "OTEL_PYTHON_EXPORTER_OTLP_HTTP_CREDENTIAL_PROVIDER": "missing_provider",
            "OTEL_PYTHON_EXPORTER_OTLP_HTTP_TRACES_CREDENTIAL_PROVIDER": "missing_provider",
            "OTEL_RESOURCE_ATTRIBUTES": f"deployment.owner={STRAY}",
            "OTEL_SERVICE_NAME": STRAY,
            "OTEL_EXPERIMENTAL_RESOURCE_DETECTORS": "process,host,os",
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_PYTHON_TRACER_PROVIDER": "sdk_tracer_provider",
        }
        # With no address a span records nothing, also when a variable names the SDK's provider and none turns it off.
        off = run(**read_by_library)
        assert off.status == 0, off.printed
        assert (off.connects, stray.connections) == ([], 0), (off.connects, stray.text())
        assert off.recording is False, off.printed
        stopping = {"OTEL_TRACES_SAMPLER": "always_off", "OTEL_SDK_DISABLED": "true"}
        on = run(**read_by_library, **stopping, **{ENDPOINT: ours.address})
    assert on.status == 0, on.printed
    assert set(on.connects) == {f"{HOST}:{ours.port}"} and stray.connections == 0, (on.connects, stray.text())
    resources = [resource for resource, _ in arrived(ours)]
    assert all(set(r) == RESOURCE_NAMES and r["service.name"] == "ledger-service" for r in resources), resources
    assert [headers for _, headers, _ in ours.posts if "authorization" in headers or "x-api-key" in headers] == []
    for text in (STRAY, ARGUMENT, socket.gethostname(), getpass.getuser()):
        assert text not in ours.text(), text


def test_a_collector_that_never_answers_delays_no_reply_and_no_stop_and_one_line_says_what_was_given_up(
    run: Any,
) -> None:
    with receiver(status=None) as slow:
        env = {ENDPOINT: slow.address, "OPS_STOP_EXIT_WAIT_S": str(LONG_EXIT_WAIT_S)}
        ran = run(arguments=[f"--outlast-s={LONG_EXIT_WAIT_S}"], **env)
    assert ran.status == 0, ran.printed
    # A task and a thread use up most of the stop, and the spans get what those left of it.
    assert ran.reply_s < REPLY_S and ran.stop_s < OUTLASTED_STOP_S, (ran.reply_s, ran.stop_s)
    # Every line is the service's own JSON log line, and the span that still waits is one warning.
    assert all(line.startswith(("{", "connect ", CLOSED)) for line in ran.printed.splitlines() if line.strip()), (
        ran.printed
    )
    said = [(line["level"], line["event"]) for line in ran.warnings()]
    assert said == [("warning", "telemetry_flush_gave_up")], ran.warnings()
    assert all(text not in ran.printed for text in TEXTS), ran.printed


# One address for each part a password or a token can stand in, and one the parser itself refuses.
REFUSED = {
    "credentials": "http://exporter:s3cr3t-pass@127.0.0.1:4318",
    "query string": "http://127.0.0.1:4318?token=s3cr3t-pass",
    "a port that is no number": "http://127.0.0.1:s3cr3t-pass",
    "a line break": "http://127.0.0.1:4318/\ns3cr3t-pass",
}


@pytest.mark.parametrize("why", REFUSED)
def test_an_address_that_cannot_be_used_is_refused_and_the_error_holds_no_value(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """The error is pydantic's own, which a program that reads the settings (a migration, a script) prints as it is."""
    monkeypatch.setenv(ENDPOINT, REFUSED[why])
    monkeypatch.setenv("OPS_DB__SIZE", SIZE_TEXT)
    with pytest.raises(ValidationError) as refused:
        Settings()
    said = str(refused.value)
    assert "telemetry_endpoint" in said and "db.size" in said, said
    assert all(text not in said for text in (REFUSED[why], "s3cr3t-pass", SIZE_TEXT)), said


def test_a_refused_address_stops_the_start_and_is_not_printed(tmp_path: Path, clean_env: dict[str, str]) -> None:
    printed = not_started(tmp_path, {**clean_env, ENDPOINT: REFUSED["credentials"]})
    assert ENDPOINT in printed, printed
    assert all(text not in printed for text in (REFUSED["credentials"], "s3cr3t-pass", "Traceback")), printed
