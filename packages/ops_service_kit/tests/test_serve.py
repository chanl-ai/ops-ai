"""How a service starts and stops, by failure mode: a process that opens a port without a setting, a key or a current
schema; a listener that answers another listener's routes; a seed that runs while callers can already reach the
service; a stop that leaves a background job or an open resource behind; and a port that is taken leaving the rest
of the service half up."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import tomllib
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, closing, contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import BaseModel, Field, HttpUrl, ValidationError

from ops_service_kit.logging import captured_logging
from ops_service_kit.serve import Listener, Member, Parts, Service, StartFailed, main, prepare, prepare_all, serve
from ops_service_kit.settings import ENDPOINTS, Settings, StartRefused, require_keys

HOST = "127.0.0.1"
# The longest any step may take, so a start or a stop that never ends fails its test instead of hanging the run.
WAIT_S = 10.0
POLL_S = 0.02


@pytest.fixture(autouse=True)
def _own_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENDPOINTS:
        for env in (f"OPS_{name.upper()}_URL", f"OPS_{name.upper()}__URL"):
            monkeypatch.delenv(env, raising=False)
    for env in ("OPS_AUTH_MODE", "OPS_STOP_WAIT_S", "OPS_BIND_HOST"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("OPS_ENVIRONMENT", "dev")


def free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


@contextmanager
def taken_port() -> Generator[int]:
    with closing(socket.socket()) as holder:
        holder.bind((HOST, 0))
        holder.listen()
        yield int(holder.getsockname()[1])


async def answers(port: int) -> bool:
    try:
        _, writer = await asyncio.open_connection(HOST, port)
    except OSError:
        return False
    writer.close()
    await writer.wait_closed()
    return True


def app(route: str, events: list[str], *, fails_to_start: bool = False) -> FastAPI:
    """An app with one route, which records its shutdown."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        if fails_to_start:
            raise RuntimeError(f"{route} cannot start")
        yield
        events.append(f"{route} down")

    async def answer() -> dict[str, str]:
        return {"route": route}

    made = FastAPI(lifespan=lifespan)
    made.add_api_route(route, answer)
    return made


def service(name: str, parts: Parts, events: list[str]) -> Service:
    """A service whose build records when it opens and when it closes."""

    @asynccontextmanager
    async def build(_: Settings) -> AsyncGenerator[Parts]:
        events.append(f"{name} built")
        try:
            yield parts
        finally:
            events.append(f"{name} closed")

    return Service(name=name, build=build)


def unprepared(events: list[str]) -> Service:
    """A service for `prepare`, which records its seed and its build should either be reached."""

    async def seed(_: Settings) -> None:
        events.append("seed")

    return Service(name="ledger-service", build=service("ledger-service", Parts(listeners=()), events).build, seed=seed)


@asynccontextmanager
async def serving(*services: Service, settings: Settings, ports: tuple[int, ...]) -> AsyncGenerator[asyncio.Event]:
    """Serves each service in this loop on one stop event, yields once every port answers, then stops them all."""
    stop = asyncio.Event()
    tasks = [asyncio.create_task(serve(each, settings, stop, limited=True)) for each in services]
    try:
        async with asyncio.timeout(WAIT_S):
            while not all([await answers(port) for port in ports]):
                for task in tasks:
                    if task.done():
                        task.result()
                await asyncio.sleep(POLL_S)
        yield stop
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks), WAIT_S)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize(
    ("env", "value", "named"),
    [
        pytest.param("OPS_KB_URL", "http://kb:8740", ("OPS_AGENTS_URL",), id="an endpoint is unset"),
        pytest.param("OPS_STOP_WAIT_S", "0", ("ledger-service", "OPS_STOP_WAIT_S"), id="a value is refused"),
    ],
)
def test_a_start_without_a_setting_exits_naming_it_before_anything_runs(
    monkeypatch: pytest.MonkeyPatch, env: str, value: str, named: tuple[str, ...]
) -> None:
    monkeypatch.setenv(env, value)
    events: list[str] = []
    base = unprepared(events)
    asked = Service(
        name=base.name,
        build=base.build,
        seed=base.seed,
        endpoints=lambda _: ("agents", "kb"),
        schema=lambda _: events.append("schema"),
    )
    with pytest.raises(SystemExit) as stopped:
        prepare(asked)
    message = str(stopped.value)
    assert all(name in message for name in named), message
    assert "OPS_KB_URL" not in message
    assert events == []


def test_a_public_default_key_outside_dev_is_refused_as_it_is_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="must be set outside dev") as today:
        require_keys(Settings(), "secrets_key")
    events: list[str] = []
    base = unprepared(events)
    keyed = Service(
        name=base.name,
        build=base.build,
        seed=base.seed,
        keys=("secrets_key",),
        schema=lambda _: events.append("schema"),
    )
    with pytest.raises(ValueError) as stopped:
        prepare(keyed)
    assert (type(stopped.value), str(stopped.value)) == (type(today.value), str(today.value))
    assert events == []


def test_a_database_behind_the_build_stops_the_start_before_seed_and_build() -> None:
    class Behind(RuntimeError):
        pass

    behind = Behind("the database is at 0041 and this build needs 0042: run the migrations")
    events: list[str] = []

    def schema(_: Settings) -> None:
        events.append("schema")
        raise behind

    base = unprepared(events)
    checked = Service(
        name=base.name,
        build=base.build,
        seed=base.seed,
        check=lambda _: events.append("check"),
        schema=schema,
    )
    with pytest.raises(Behind) as stopped:
        prepare(checked)
    assert stopped.value is behind
    assert events == ["check", "schema"]


async def test_each_listener_answers_its_own_routes_and_not_the_other_listeners() -> None:
    events: list[str] = []
    public, internal = free_port(), free_port()
    parts = Parts(listeners=(Listener(app("/public", events), public), Listener(app("/internal", events), internal)))
    async with (
        serving(service("platform", parts, events), settings=Settings(bind_host=HOST), ports=(public, internal)),
        httpx.AsyncClient(timeout=WAIT_S) as client,
    ):
        seen = {
            (name, route): (await client.get(f"http://{HOST}:{port}{route}")).status_code
            for name, port in (("public", public), ("internal", internal))
            for route in ("/public", "/internal")
        }
    assert seen == {
        ("public", "/public"): 200,
        ("public", "/internal"): 404,
        ("internal", "/internal"): 200,
        ("internal", "/public"): 404,
    }


async def test_the_seed_finishes_before_the_build_opens_and_the_port_answers() -> None:
    events: list[str] = []
    port = free_port()
    built = service("seeded", Parts(listeners=(Listener(app("/ready", events), port),)), events)

    async def seed(_: Settings) -> None:
        await asyncio.sleep(0)
        events.append("seeded with the port open" if await answers(port) else "seeded with the port closed")

    seeded = Service(name=built.name, build=built.build, seed=seed)
    async with serving(seeded, settings=Settings(bind_host=HOST), ports=(port,)):
        assert events == ["seeded with the port closed", "seeded built"]


async def test_two_services_stop_on_one_event_and_neither_takes_the_signal_handlers() -> None:
    events: list[str] = []
    first, second = free_port(), free_port()
    services = (
        service("first", Parts(listeners=(Listener(app("/first", events), first),)), events),
        service("second", Parts(listeners=(Listener(app("/second", events), second),)), events),
    )
    before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
    async with serving(*services, settings=Settings(bind_host=HOST), ports=(first, second)):
        assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before
    assert {"/first down", "/second down", "first closed", "second closed"} <= set(events)
    assert not await answers(first) and not await answers(second)


async def test_a_job_that_ignores_its_stop_event_is_cancelled_after_the_wait_and_the_build_still_closes() -> None:
    events: list[str] = []
    port = free_port()

    started = asyncio.Event()

    async def deaf(_: asyncio.Event) -> None:
        events.append("job started")
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("job cancelled")
            raise

    parts = Parts(listeners=(Listener(app("/busy", events), port),), jobs=(deaf,))
    # The wait is the whole stop's: long enough for the server's own stop (uvicorn looks every 0.1 s) before the job's.
    settings = Settings(bind_host=HOST, stop_wait_s=1.0)
    async with serving(service("busy", parts, events), settings=settings, ports=(port,)):
        await asyncio.wait_for(started.wait(), WAIT_S)
    assert events == ["busy built", "job started", "/busy down", "job cancelled", "busy closed"]


@pytest.mark.parametrize("cause", ["its port is taken", "its start-up fails"])
async def test_a_listener_that_cannot_start_stops_the_others_closes_the_build_and_fails(cause: str) -> None:
    events: list[str] = []
    good = free_port()
    with taken_port() as taken:
        bad = taken if cause == "its port is taken" else free_port()
        broken = app("/broken", events, fails_to_start=cause == "its start-up fails")
        parts = Parts(listeners=(Listener(app("/good", events), good), Listener(broken, bad)))
        with pytest.raises(StartFailed):
            await asyncio.wait_for(
                serve(service("half", parts, events), Settings(bind_host=HOST), asyncio.Event()), WAIT_S
            )
    assert events[0] == "half built" and events[-1] == "half closed"
    assert not await answers(good)


# One service's whole process: a build, an app and a job, each printing a line as it starts and as it ends.
PROCESS = """
import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ops_service_kit.serve import Listener, Parts, Service, main


def say(what):
    print(f"mark {what}", flush=True)


@asynccontextmanager
async def lifespan(_):
    yield
    say("app down")


async def job(stop):
    say("job started")
    await stop.wait()
    say("job ended")


@asynccontextmanager
async def build(_):
    say("built")
    try:
        yield Parts(listeners=(Listener(FastAPI(lifespan=lifespan), int(sys.argv[1])),), jobs=(job,))
    finally:
        say("closed")


main(Service(name="ledger-service", build=build))
"""


def start_process(tmp_path: Path, port: int) -> subprocess.Popen[str]:
    script = tmp_path / "ledger_service.py"
    script.write_text(PROCESS)
    env = {**os.environ, "OPS_BIND_HOST": HOST}
    return subprocess.Popen(
        [sys.executable, str(script), str(port)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env
    )


def end_of(process: subprocess.Popen[str]) -> tuple[int, list[str], str]:
    """The exit status, the marks the process printed and its error output; a process that outlives the wait is
    killed and fails the test."""
    try:
        out, err = process.communicate(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        out, err = process.communicate()
        pytest.fail(f"the process was still running after {WAIT_S} s\n{out}\n{err}")
    marks = [line.removeprefix("mark ") for line in out.splitlines() if line.startswith("mark ")]
    return process.returncode, marks, err


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_a_stop_signal_drains_the_server_ends_the_jobs_closes_the_build_and_exits_clean(
    tmp_path: Path, sent: signal.Signals
) -> None:
    port = free_port()
    process = start_process(tmp_path, port)
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            socket.create_connection((HOST, port), timeout=1).close()
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[1]}")
            time.sleep(POLL_S)
    process.send_signal(sent)
    status, marks, err = end_of(process)
    assert (status, marks) == (0, ["built", "job started", "app down", "job ended", "closed"]), err


def test_a_process_whose_port_is_taken_closes_the_build_and_exits_with_status_3(tmp_path: Path) -> None:
    with taken_port() as port:
        status, marks, err = end_of(start_process(tmp_path, port))
    assert status == 3, err
    assert marks[0] == "built" and marks[-1] == "closed", err


@pytest.mark.parametrize(("proxy_headers", "seen"), [(False, HOST), (True, "203.0.113.7")])
async def test_a_listener_reads_the_forwarded_address_only_when_it_says_so(proxy_headers: bool, seen: str) -> None:
    made = FastAPI()

    @made.get("/caller")
    async def caller(request: Request) -> str:  # pyright: ignore[reportUnusedFunction]
        return request.client.host if request.client else ""

    port = free_port()
    parts = Parts(listeners=(Listener(made, port, proxy_headers=proxy_headers),))
    async with (
        serving(service("probe", parts, []), settings=Settings(bind_host=HOST), ports=(port,)),
        httpx.AsyncClient(timeout=WAIT_S) as client,
    ):
        answer = await client.get(f"http://{HOST}:{port}/caller", headers={"X-Forwarded-For": "203.0.113.7"})
    assert answer.json() == seen


# A service whose lifespan writes one line on uvicorn's own logger, carrying a bearer token.
SPEAKING = """
import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ops_service_kit.serve import Listener, Parts, Service, main


@asynccontextmanager
async def lifespan(_):
    logging.getLogger("uvicorn.error").warning("upstream refused Authorization: Bearer tok-4f9a-ledger")
    yield


@asynccontextmanager
async def build(_):
    yield Parts(listeners=(Listener(FastAPI(lifespan=lifespan), int(sys.argv[1])),))


main(Service(name="ledger-service", build=build))
"""


def run_until_listening(tmp_path: Path, source: str, port: int, **env: str) -> tuple[int, str, str]:
    """Starts `source` as a process, sends SIGTERM once its port answers, and returns its status, output and errors."""
    script = tmp_path / "ledger_service.py"
    script.write_text(source)
    process = subprocess.Popen(
        [sys.executable, str(script), str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "OPS_BIND_HOST": HOST, **env},
    )
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            socket.create_connection((HOST, port), timeout=1).close()
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[1]}")
            time.sleep(POLL_S)
    process.send_signal(signal.SIGTERM)
    try:
        out, err = process.communicate(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        out, err = process.communicate()
        pytest.fail(f"the process was still running {WAIT_S} s after SIGTERM\n{out}\n{err}")
    return process.returncode, out, err


def test_every_line_a_started_service_prints_is_json_naming_it_and_hides_a_bearer_token(tmp_path: Path) -> None:
    status, out, err = run_until_listening(tmp_path, SPEAKING, free_port())
    assert status == 0, err
    printed = [line for line in (out + err).splitlines() if line.strip()]
    lines = [json.loads(line) for line in printed]
    assert {line["service.name"] for line in lines} == {"ledger-service"}
    assert {"uvicorn.error"} <= {line["logger"] for line in lines}, printed
    assert "tok-4f9a-ledger" not in out + err
    assert any("upstream refused" in str(line["event"]) for line in lines), printed


class Connection(BaseModel):
    """A service's own settings model, checked at its start."""

    address: HttpUrl = Field(validation_alias="LEDGER_API_BASE")


def test_a_setting_a_services_own_check_refuses_is_named_and_its_value_is_not_printed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused = "user:pw-7c1e@not a host"

    def check(_: Settings) -> None:
        Connection.model_validate({"LEDGER_API_BASE": refused})

    events: list[str] = []
    ledger = Service(name="ledger-service", build=service("ledger", Parts(listeners=()), events).build, check=check)
    with pytest.raises(SystemExit) as stopped:
        prepare(ledger)
    said = f"{stopped.value}{''.join(capsys.readouterr())}"
    assert str(stopped.value).startswith("ledger-service: ") and "LEDGER_API_BASE" in said, said
    assert "pw-7c1e" not in said and refused not in said, said
    assert not isinstance(stopped.value.__context__, ValidationError) or stopped.value.__suppress_context__, (
        "the refused value still travels with the exit, and a traceback would print it"
    )


async def test_a_job_that_swallows_its_cancellation_does_not_keep_the_service_from_stopping() -> None:
    events: list[str] = []
    started, let_go = asyncio.Event(), asyncio.Event()

    async def stubborn(_: asyncio.Event) -> None:
        started.set()
        while not let_go.is_set():
            try:
                await let_go.wait()
            except asyncio.CancelledError:
                events.append("job ignored its cancellation")

    stop = asyncio.Event()
    busy = service("busy", Parts(listeners=(Listener(app("/busy", events), free_port()),), jobs=(stubborn,)), events)
    serving_it = asyncio.create_task(serve(busy, Settings(bind_host=HOST, stop_wait_s=0.2), stop, limited=True))
    try:
        await asyncio.wait_for(started.wait(), WAIT_S)
        stop.set()
        # The wait for the pass, then the wait after cancelling, each 0.2 s; well inside this.
        ended, _ = await asyncio.wait({serving_it}, timeout=3.0)
    finally:
        let_go.set()
        await asyncio.wait_for(serving_it, WAIT_S)
    assert ended, "the service was still stopping: it waits for the job without a limit"
    assert events[-2:] == ["job ignored its cancellation", "busy closed"], events


# A whole process whose job swallows every cancellation: the loop's own close would wait for it for ever.
STUBBORN = """
import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ops_service_kit.serve import Listener, Member, Parts, Service, main_all
from ops_service_kit.settings import environment


async def job(stop):
    while True:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass


@asynccontextmanager
async def build(_):
    yield Parts(listeners=(Listener(FastAPI(), int(sys.argv[1])),), jobs=(job,))


main_all("shared", [Member(Service(name="ledger-service", build=build), dict(environment()))])
"""


def test_a_process_whose_job_swallows_every_cancellation_still_exits_on_a_stop_signal(tmp_path: Path) -> None:
    status, out, err = run_until_listening(tmp_path, STUBBORN, free_port(), OPS_STOP_WAIT_S="0.2")
    assert status == 0, err
    assert any(json.loads(line)["event"] == "service_job_abandoned" for line in out.splitlines() if line), out


def test_the_package_asks_for_a_uvicorn_that_has_the_loop_factory_the_start_calls() -> None:
    project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text())["project"]
    asked = [spec for spec in project["dependencies"] if spec.startswith("uvicorn")]
    assert len(asked) == 1, asked
    floor = tuple(int(part) for part in asked[0].split(">=")[1].split(",")[0].split("."))
    # Config.get_loop_factory came in 0.36.0; 0.35 has setup_event_loop in its place.
    assert floor >= (0, 36), asked


# A service with two streams that never end by themselves: an event stream, which can be told to end, and a plain
# streamed body, which cannot. Its job says when it was told to stop, and its build when it closed.
STREAMING = """
import asyncio
import os
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from sse_starlette import EventSourceResponse

from ops_service_kit.serve import Listener, Member, Parts, Service, main, main_all
from ops_service_kit.settings import environment

app = FastAPI()


async def ticks():
    while True:
        yield "tick"
        await asyncio.sleep(0.2)


@app.get("/events")
async def events():
    return EventSourceResponse(ticks())


@app.get("/body")
async def body():
    return StreamingResponse(ticks(), media_type="text/plain")


def say(what):
    print(what, file=sys.stderr, flush=True)


async def job(stop):
    await stop.wait()
    say("streams: job told to stop")


@asynccontextmanager
async def build(_):
    try:
        yield Parts(listeners=(Listener(app, int(sys.argv[1])),), jobs=(job,))
    finally:
        say("streams: closed")


async def fails(_):
    while not os.path.exists(sys.argv[3]):
        await asyncio.sleep(0.05)
    raise RuntimeError("the other member broke")


@asynccontextmanager
async def build_other(_):
    try:
        yield Parts(listeners=(), run=fails)
    finally:
        say("other: closed")


STREAMS = Service(name="streams-service", build=build)
if sys.argv[2] == "one":
    main(STREAMS)
elif sys.argv[2] == "shared":
    main_all("shared", [Member(STREAMS, dict(environment()))])
else:
    main_all(
        "both",
        [Member(each, dict(environment())) for each in (STREAMS, Service(name="other-service", build=build_other))],
    )
"""


def stop_with_an_open_stream(tmp_path: Path, path: str, *, mode: str, stop_wait_s: float) -> tuple[int, str, float]:
    """Starts STREAMING, opens `path` and reads its first bytes, then stops the process: with SIGTERM when it is one
    service, by the other member failing when it is two. Returns its status, what it said and how long the stop
    took; fails when it is still running WAIT_S later."""
    port = free_port()
    script = tmp_path / "streams_service.py"
    script.write_text(STREAMING)
    process = subprocess.Popen(
        [sys.executable, str(script), str(port), mode, str(tmp_path / "break")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "OPS_BIND_HOST": HOST, "OPS_STOP_WAIT_S": str(stop_wait_s)},
    )
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            client = socket.create_connection((HOST, port), timeout=WAIT_S)
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[1]}")
            time.sleep(POLL_S)
    with closing(client):
        client.sendall(f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
        assert b"tick" in client.recv(4096) + client.recv(4096), "the stream never opened"
        began = time.monotonic()
        if mode in ("one", "shared"):
            process.send_signal(signal.SIGTERM)
        else:
            (tmp_path / "break").touch()
        try:
            _, err = process.communicate(timeout=WAIT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            _, err = process.communicate()
            pytest.fail(f"the process was still running {WAIT_S} s after its stop, a stream open on {path}\n{err}")
    return process.returncode, err, time.monotonic() - began


def test_a_stop_signal_ends_an_open_event_stream_at_once_and_the_job_and_build_after_it(tmp_path: Path) -> None:
    # The stop wait is longer than the test allows, so only a stream that was told to end lets the process exit.
    status, said, took = stop_with_an_open_stream(tmp_path, "/events", mode="one", stop_wait_s=WAIT_S * 3)
    assert status == 0, said
    assert took < WAIT_S / 2, f"the stop took {took:.1f} s: the event stream was waited for, not told to end"
    assert "streams: job told to stop" in said and "streams: closed" in said, said


def test_a_stream_that_cannot_be_told_to_end_is_dropped_after_the_stop_wait(tmp_path: Path) -> None:
    status, said, _ = stop_with_an_open_stream(tmp_path, "/body", mode="shared", stop_wait_s=0.5)
    assert status == 0, said
    assert "streams: job told to stop" in said and "streams: closed" in said, said


def test_a_member_that_fails_stops_the_process_while_another_members_stream_is_open(tmp_path: Path) -> None:
    status, said, _ = stop_with_an_open_stream(tmp_path, "/body", mode="all", stop_wait_s=0.5)
    assert status != 0 and "other-service" in said, said
    assert "streams: closed" in said and "other: closed" in said, said


# A service whose seed or build refuses a value that holds a password, or whose build exits by itself, alone or
# beside a second service that says when it closed.
REFUSING = """
import asyncio
import sys
from contextlib import asynccontextmanager

from pydantic import BaseModel, HttpUrl

from ops_service_kit.serve import Member, Parts, Service, main, main_all
from ops_service_kit.settings import environment

mode, where, how = sys.argv[1:4]


class Connection(BaseModel):
    LEDGER_API_BASE: HttpUrl


def refuse():
    if how == "exits":
        raise SystemExit("The ledger's build is missing: run the fetch.")
    if how == "raises":
        raise ConnectionError("cannot reach https://user:pw-7c1e@ledger.example/v1")
    Connection.model_validate({"LEDGER_API_BASE": "user:pw-7c1e@not a host"})


async def seed(_):
    if where == "seed":
        refuse()


@asynccontextmanager
async def build(_):
    if where == "build":
        refuse()
    yield Parts(listeners=())


async def until_stopped(stop):
    await stop.wait()


@asynccontextmanager
async def build_other(_):
    try:
        yield Parts(listeners=(), run=until_stopped)
    finally:
        print("other: closed", file=sys.stderr, flush=True)


LEDGER = Service(name="ledger-service", build=build, seed=seed)
if mode == "one":
    main(LEDGER)
else:
    OTHER = Service(name="other-service", build=build_other)
    main_all("both", [Member(each, dict(environment())) for each in (OTHER, LEDGER)])
"""


def refusing(tmp_path: Path, mode: str, where: str, how: str) -> tuple[int, str]:
    script = tmp_path / "ledger_service.py"
    script.write_text(REFUSING)
    try:
        done = subprocess.run(
            [sys.executable, str(script), mode, where, how], capture_output=True, text=True, timeout=WAIT_S, check=False
        )
    except subprocess.TimeoutExpired as e:
        pytest.fail(f"the process was still running {WAIT_S} s after its service could not start\n{e.stderr}")
    return done.returncode, done.stdout + done.stderr


@pytest.mark.parametrize("mode", ["one", "all"])
@pytest.mark.parametrize("where", ["seed", "build"])
def test_a_value_a_seed_or_a_build_refuses_is_named_and_never_printed(tmp_path: Path, mode: str, where: str) -> None:
    status, said = refusing(tmp_path, mode, where, "refuses")
    assert status != 0, said
    assert "ledger-service: " in said and "LEDGER_API_BASE" in said, said
    assert "pw-7c1e" not in said and "not a host" not in said, said


@pytest.mark.parametrize("mode", ["one", "all"])
@pytest.mark.parametrize("where", ["seed", "build"])
def test_an_error_a_seed_or_a_build_raises_is_named_by_its_type_and_its_text_never_printed(
    tmp_path: Path, mode: str, where: str
) -> None:
    # The text of an error from a seed or a build is whatever a library put there: an address with its password.
    status, said = refusing(tmp_path, mode, where, "raises")
    assert status != 0, said
    assert "ledger-service" in said and "ConnectionError" in said, said
    assert "pw-7c1e" not in said and "ledger.example" not in said, said


def test_a_value_a_schema_check_refuses_in_a_shared_process_is_named_and_never_printed() -> None:
    def schema(_: Settings) -> None:
        Connection.model_validate({"LEDGER_API_BASE": "user:pw-7c1e@not a host"})

    events: list[str] = []
    ledger = Service(name="ledger-service", build=service("ledger", Parts(listeners=()), events).build, schema=schema)
    with pytest.raises(SystemExit) as stopped:
        prepare_all([Member(ledger, {"OPS_ENVIRONMENT": "dev"})])
    said = str(stopped.value)
    assert said.startswith("ledger-service: ") and "LEDGER_API_BASE" in said, said
    assert "pw-7c1e" not in said and "not a host" not in said, said
    assert stopped.value.__suppress_context__, "the refused value still travels with the exit"


def test_a_build_that_exits_by_itself_in_a_shared_process_is_named_and_the_others_close_in_order(
    tmp_path: Path,
) -> None:
    status, said = refusing(tmp_path, "all", "build", "exits")
    assert status != 0, said
    assert "ledger-service: The ledger's build is missing" in said, said
    assert "other: closed" in said, said


# A service whose stop never finishes by itself: its app's lifespan shutdown waits for ever, or the work that is the
# service itself ignores its stop event.
HANGING = """
import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ops_service_kit.serve import Listener, Member, Parts, Service, main_all
from ops_service_kit.settings import environment


@asynccontextmanager
async def lifespan(_):
    yield
    await asyncio.Event().wait()


async def work(stop):
    await asyncio.Event().wait()


@asynccontextmanager
async def build(_):
    hangs = sys.argv[2]
    app = FastAPI(lifespan=lifespan) if hangs == "lifespan" else FastAPI()
    try:
        yield Parts(listeners=(Listener(app, int(sys.argv[1])),), run=work if hangs == "work" else None)
    finally:
        print("hanging: closed", file=sys.stderr, flush=True)


main_all("shared", [Member(Service(name="hanging-service", build=build), dict(environment()))])
"""
STOP_WAIT_S = 2.0


@pytest.mark.parametrize("hangs", ["lifespan", "work"])
def test_a_service_whose_stop_hangs_still_ends_inside_the_one_stop_deadline(tmp_path: Path, hangs: str) -> None:
    port = free_port()
    script = tmp_path / "hanging_service.py"
    script.write_text(HANGING)
    process = subprocess.Popen(
        [sys.executable, str(script), str(port), hangs],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # the log lines go to stdout, the build's own line to stderr
        text=True,
        env={**os.environ, "OPS_BIND_HOST": HOST, "OPS_STOP_WAIT_S": str(STOP_WAIT_S)},
    )
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            socket.create_connection((HOST, port), timeout=1).close()
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[0]}")
            time.sleep(POLL_S)
    began = time.monotonic()
    process.send_signal(signal.SIGTERM)
    try:
        said, _ = process.communicate(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        pytest.fail(
            f"still running {WAIT_S} s after SIGTERM with a stop deadline of {STOP_WAIT_S} s: its {hangs} hangs"
        )
    took = time.monotonic() - began
    # The deadline, and the short wait the closing loop gives what it cancels.
    assert took < STOP_WAIT_S + 3, f"the stop took {took:.1f} s against a deadline of {STOP_WAIT_S} s"
    assert "hanging: closed" in said and "hanging-service" in said, said


# One service's whole process, whose schema check fails: with a library's error, whose text holds the database's
# address and password, or with a refusal in the start's own words.
UNCHECKED = """
import sys
from contextlib import asynccontextmanager

from ops_service_kit.serve import Parts, Service, main

how = sys.argv[1]


def schema(_):
    if how == "exits":
        raise SystemExit("The database is behind this build: run the migrations.")
    raise ConnectionError("cannot reach postgresql://user:pw-7c1e@db.internal:5432/ops")


@asynccontextmanager
async def build(_):
    yield Parts(listeners=())


main(Service(name="ledger-service", build=build, schema=schema))
"""


@pytest.mark.parametrize(
    ("how", "named"),
    [
        pytest.param("raises", ("ledger-service", "ConnectionError"), id="a library's error: its type alone"),
        pytest.param("exits", ("run the migrations",), id="a refusal in the start's own words: kept"),
    ],
)
def test_a_schema_check_that_fails_in_a_one_service_process_is_named_and_its_text_never_printed(
    tmp_path: Path, how: str, named: tuple[str, ...]
) -> None:
    script = tmp_path / "ledger_service.py"
    script.write_text(UNCHECKED)
    try:
        done = subprocess.run(
            [sys.executable, str(script), how], capture_output=True, text=True, timeout=WAIT_S, check=False
        )
    except subprocess.TimeoutExpired as e:
        pytest.fail(f"the process was still running {WAIT_S} s after its schema check failed\n{e.stderr}")
    said = done.stdout + done.stderr
    leaked = [line for line in said.splitlines() if "pw-7c1e" in line or "db.internal" in line]
    assert not leaked, f"the start prints the error's text: {leaked[-1]}"
    assert "Traceback" not in said, "the start ends with a Python traceback"
    assert done.returncode != 0, said
    assert all(name in said for name in named), said
    for line in done.stdout.splitlines():
        if line.strip():
            assert isinstance(json.loads(line), dict), f"a line on stdout is not a JSON log line: {line}"


async def test_a_background_job_that_escapes_is_logged_by_its_type_and_place_and_never_its_text() -> None:
    port = free_port()

    async def job(_: asyncio.Event) -> None:
        # No dot in the host: nothing that hides an address by its shape would hide this one.
        raise ConnectionError("cannot connect to postgresql://user:pw-7c1e@postgres:5432/ops")

    parts = Parts(listeners=(Listener(app("/ledger", []), port),), jobs=(job,))
    with captured_logging("ledger-service") as stream:
        async with serving(service("ledger-service", parts, []), settings=Settings(bind_host=HOST), ports=(port,)):
            pass
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    stopped = [line for line in lines if line["event"] == "service_job_stopped"]
    assert len(stopped) == 1, lines
    line = json.dumps(stopped[0])
    assert "pw-7c1e" not in line and "user:" not in line, (
        f"the job's log line prints the password: {stopped[0]['error']}"
    )
    assert "ConnectionError" in line, line
    assert re.fullmatch(r".+:\d+", str(stopped[0].get("raised_at", ""))), f"the line does not say where: {line}"


# A service whose stop hangs twice over: its app's lifespan shutdown waits for ever, and its job ignores its stop
# event and swallows every cancellation.
HANGING_TWICE = """
import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ops_service_kit.serve import Listener, Member, Parts, Service, main_all
from ops_service_kit.settings import environment


@asynccontextmanager
async def lifespan(_):
    yield
    await asyncio.Event().wait()


async def job(stop):
    while True:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass


@asynccontextmanager
async def build(_):
    try:
        yield Parts(listeners=(Listener(FastAPI(lifespan=lifespan), int(sys.argv[1])),), jobs=(job,))
    finally:
        print("hanging: closed", file=sys.stderr, flush=True)


main_all("shared", [Member(Service(name="hanging-service", build=build), dict(environment()))])
"""
# What the closing loop gives a task that swallowed its cancellation, after the stop deadline.
EXIT_WAIT_S = 0.5


def test_a_lifespan_and_a_job_that_both_hang_share_the_one_stop_deadline(tmp_path: Path) -> None:
    port = free_port()
    script = tmp_path / "hanging_service.py"
    script.write_text(HANGING_TWICE)
    process = subprocess.Popen(
        [sys.executable, str(script), str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={
            **os.environ,
            "OPS_BIND_HOST": HOST,
            "OPS_STOP_WAIT_S": str(STOP_WAIT_S),
            "OPS_STOP_EXIT_WAIT_S": str(EXIT_WAIT_S),
        },
    )
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            socket.create_connection((HOST, port), timeout=1).close()
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[0]}")
            time.sleep(POLL_S)
    began = time.monotonic()
    process.send_signal(signal.SIGTERM)
    try:
        said, _ = process.communicate(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        pytest.fail(f"still running {WAIT_S} s after SIGTERM with a stop deadline of {STOP_WAIT_S} s")
    took = time.monotonic() - began
    # Each step given the whole deadline in turn would take two of them or more; the same allowance as one hang.
    assert took < min(2 * STOP_WAIT_S, STOP_WAIT_S + 3), (
        f"the stop took {took:.1f} s against one deadline of {STOP_WAIT_S} s: each step waited its own"
    )
    assert "hanging: closed" in said and "service_job_abandoned" in said, said


def test_a_schema_check_that_fails_in_a_shared_process_is_logged_without_its_traceback_or_its_text() -> None:
    def connect() -> None:
        raise ConnectionError("cannot reach postgresql://user:pw-7c1e@postgres:5432/ops")

    def schema(_: Settings) -> None:
        connect()

    ledger = Service(name="ledger-service", build=service("ledger", Parts(listeners=()), []).build, schema=schema)
    with captured_logging("both") as stream, pytest.raises(SystemExit):
        prepare_all([Member(ledger, {"OPS_ENVIRONMENT": "dev"})])
    printed = stream.getvalue()
    lines = [json.loads(line) for line in printed.splitlines() if line.strip()]
    logged = [line for line in lines if line["event"] == "service_not_prepared"]
    assert len(logged) == 1, printed
    assert "pw-7c1e" not in printed and "user:" not in printed, f"the log prints the password: {printed}"
    assert "Traceback" not in printed, f"the log prints a traceback: {printed}"
    assert not {"exc_info", "exception", "stack"} & set(logged[0]), f"the line carries the error itself: {logged[0]}"
    assert logged[0]["error"] == "ConnectionError", logged[0]
    assert re.fullmatch(r".+:\d+", str(logged[0].get("raised_at", ""))), f"the line does not say where: {logged[0]}"


def test_a_key_left_at_its_public_default_stops_a_start_in_its_own_words_alone_or_shared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The refusal is the start's own sentence and holds no value, so the operator reads what to set.
    monkeypatch.setenv("OPS_ENVIRONMENT", "production")
    events: list[str] = []
    base = unprepared(events)
    keyed = Service(name=base.name, build=base.build, keys=("secrets_key",))
    with pytest.raises(SystemExit) as shared:
        prepare_all([Member(keyed, {"OPS_ENVIRONMENT": "production"})])
    assert str(shared.value) == "ledger-service: secrets_key must be set outside dev; the default is public"

    # The process's own log set-up is left out: it would replace the test run's.
    def quiet(**_: object) -> None:
        return None

    monkeypatch.setattr("ops_service_kit.serve.configure_logging", quiet)
    with pytest.raises(SystemExit) as alone:
        main(keyed)
    assert str(alone.value) == str(shared.value)
    assert events == []


def test_a_schema_check_that_refuses_in_its_own_words_keeps_them_and_a_librarys_error_does_not() -> None:
    class Behind(StartRefused, RuntimeError):
        pass

    def behind(_: Settings) -> None:
        raise Behind("ledger-service: the database's schema is behind. Apply the upgrade first.")

    def unreachable(_: Settings) -> None:
        raise RuntimeError("cannot reach postgresql://user:pw-7c1e@postgres:5432/ops")

    events: list[str] = []
    build = unprepared(events).build
    said: dict[str, str] = {}
    for name, schema in (("ours", behind), ("theirs", unreachable)):
        with pytest.raises(SystemExit) as stopped:
            prepare_all(
                [Member(Service(name="ledger-service", build=build, schema=schema), {"OPS_ENVIRONMENT": "dev"})]
            )
        said[name] = str(stopped.value)
    assert said["ours"] == "ledger-service: the database's schema is behind. Apply the upgrade first."
    assert said["theirs"] == "ledger-service: RuntimeError"


# A request the platform's stop time has room for, and an app whose own shutdown then waits for its work, as
# kb-service's does.
SLOW = """
import asyncio, sys
from contextlib import asynccontextmanager
from fastapi import FastAPI
from ops_service_kit.serve import Listener, Member, Parts, Service, main_all
from ops_service_kit.settings import environment

REQUEST_S, SHUTDOWN_S = 6, 4

@asynccontextmanager
async def lifespan(app):
    yield
    await asyncio.sleep(SHUTDOWN_S)
    print("slow: shut down", file=sys.stderr, flush=True)

app = FastAPI(lifespan=lifespan)

@app.get("/slow")
async def slow():
    await asyncio.sleep(REQUEST_S)
    return "done"

@asynccontextmanager
async def build(_):
    yield Parts(listeners=(Listener(app, int(sys.argv[1])),))

main_all("shared", [Member(Service(name="slow-service", build=build), dict(environment()))])
"""


def test_a_request_in_flight_at_the_stop_signal_finishes_and_the_apps_own_shutdown_after_it(tmp_path: Path) -> None:
    """In a shared process with the default stop time: a request longer than a third of it was answered 500, and the
    app's shutdown was cut with it."""
    port = free_port()
    script = tmp_path / "slow_service.py"
    script.write_text(SLOW)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPS_STOP_")}
    process = subprocess.Popen(
        [sys.executable, str(script), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env={**env, "OPS_BIND_HOST": HOST},
    )
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            client = socket.create_connection((HOST, port), timeout=30)
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[1]}")
            time.sleep(POLL_S)
    with closing(client):
        client.sendall(f"GET /slow HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
        time.sleep(0.5)
        process.send_signal(signal.SIGTERM)
        answered = client.recv(4096).decode()
    _, said = process.communicate(timeout=30)
    assert answered.startswith("HTTP/1.1 200"), answered + said
    assert process.returncode == 0 and "slow: shut down" in said, said


# A service in which one part ends though no stop was asked: a server that breaks once it serves, its own work
# cancelled, or a cancel nobody asked for in the seed or the build.
ENDS = """
import asyncio, sys
from contextlib import asynccontextmanager
import uvicorn
from fastapi import FastAPI
from ops_service_kit.serve import Listener, Member, Parts, Service, main, main_all
from ops_service_kit.settings import environment

PORT, HOW, MODE = int(sys.argv[1]), sys.argv[2], sys.argv[3]

async def broken(self):
    await asyncio.sleep(0.3)
    raise RuntimeError("broke")

if HOW == "server":
    uvicorn.Server.main_loop = broken

async def cancelled(_=None):
    await asyncio.sleep(0.3)
    raise asyncio.CancelledError

@asynccontextmanager
async def build(_):
    if HOW == "build":
        await cancelled()
    listeners = () if HOW in ("work", "returns") else (Listener(FastAPI(), PORT),)
    async def returns(_):
        await asyncio.sleep(0.3)
    yield Parts(listeners=listeners, run={"work": cancelled, "returns": returns}.get(HOW))

service = Service(name="ending-service", build=build, seed=cancelled if HOW == "seed" else None)
if MODE == "one":
    main(service)
else:
    main_all("both", [Member(service, dict(environment()))])
"""


@pytest.mark.parametrize("mode", ["one", "all"])
@pytest.mark.parametrize("how", ["server", "work", "returns", "seed", "build"])
def test_a_service_in_which_a_part_ends_without_a_stop_exits_non_zero_and_is_named(
    tmp_path: Path, how: str, mode: str
) -> None:
    script = tmp_path / "ending_service.py"
    script.write_text(ENDS)
    done = subprocess.run(
        [sys.executable, str(script), str(free_port()), how, mode],
        capture_output=True,
        text=True,
        env={**os.environ, "OPS_BIND_HOST": HOST},
        timeout=WAIT_S,
        check=False,
    )
    assert done.returncode != 0, f"a stopped {how} exited 0\n{done.stdout}{done.stderr}"
    # The exit names it, in words and once: a traceback names nothing a person looks for.
    assert "ending-service: " in done.stderr and "Traceback" not in done.stderr, done.stderr
    assert "ending-service: ending-service: " not in done.stderr, done.stderr


# One service's own process with every part still busy at the stop signal for longer than the stop time: a request, the
# app's shutdown, the service's own work and a background job. Each says when it got to its end.
UNHURRIED = """
import asyncio, sys
from contextlib import asynccontextmanager
from fastapi import FastAPI
from ops_service_kit.serve import Listener, Parts, Service, main

def say(what):
    print(what, file=sys.stderr, flush=True)

def after_stop(seconds, what):
    async def run(stop):
        await stop.wait()
        await asyncio.sleep(seconds)
        say(what)
    return run

@asynccontextmanager
async def lifespan(app):
    yield
    await asyncio.sleep(1.5)
    say("unhurried: app shut down")

app = FastAPI(lifespan=lifespan)

@app.get("/slow")
async def slow():
    await asyncio.sleep(3)
    return "done"

@asynccontextmanager
async def build(_):
    yield Parts(
        listeners=(Listener(app, int(sys.argv[1])),),
        jobs=(after_stop(3, "unhurried: job done"),),
        run=after_stop(3.5, "unhurried: work done"),
    )

main(Service(name="unhurried-service", build=build))
"""


def test_a_service_in_its_own_process_stops_without_a_limit_of_its_own(tmp_path: Path) -> None:
    """The platform's kill is the only limit, as uvicorn's own run has it: a request was answered 500 at the stop
    time, and the app's shutdown, the work and the jobs were cut."""
    port = free_port()
    script = tmp_path / "unhurried_service.py"
    script.write_text(UNHURRIED)
    process = subprocess.Popen(
        [sys.executable, str(script), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "OPS_BIND_HOST": HOST, "OPS_STOP_WAIT_S": "1"},
    )
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            client = socket.create_connection((HOST, port), timeout=WAIT_S)
            break
        except OSError:
            if process.poll() is not None or time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"the process never listened\n{process.communicate()[1]}")
            time.sleep(POLL_S)
    with closing(client):
        client.sendall(f"GET /slow HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
        time.sleep(0.5)
        process.send_signal(signal.SIGTERM)
        answered = client.recv(4096).decode()
    _, said = process.communicate(timeout=WAIT_S)
    assert answered.startswith("HTTP/1.1 200"), answered + said
    ends = ("unhurried: app shut down", "unhurried: work done", "unhurried: job done")
    assert process.returncode == 0 and [end for end in ends if end not in said] == [], said
