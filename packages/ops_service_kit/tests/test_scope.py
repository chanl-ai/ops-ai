"""Several services in one process, by failure mode: every service handed the same key and database login because
the process has one environment; a task or a thread that falls back to the process's settings; a log line that names
the wrong service; a service whose whole work is a loop ending at once, or its failure going unseen; one service
starting only after another, so a seed that waits for the other never ends; and a service that cannot start leaving
the rest half up with nothing saying which one it was."""

from __future__ import annotations

import asyncio
import contextvars
import io
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from test_serve import HOST, POLL_S, WAIT_S, answers, app, free_port, service, taken_port

from ops_service_kit import logging as kit_logging
from ops_service_kit import serve as kit_serve
from ops_service_kit import settings as kit_settings
from ops_service_kit.logging import captured_logging, get_logger
from ops_service_kit.serve import Listener, Parts, Service, StartFailed, serve
from ops_service_kit.settings import ENDPOINTS, Settings

PROCESS_URL = "postgresql+asyncpg://process:pw@db.test/ops"
LEDGER_URL = "postgresql+asyncpg://ledger:pw@db.test/ops"
BILLING_URL = "postgresql+asyncpg://billing:pw@db.test/ops"
# How long a seed waits for another service's port before it gives up.
SEED_WAIT_S = 3.0
# How long a service must still be serving for it to count as not having ended by itself.
STILL_S = 0.2


@pytest.fixture(autouse=True)
def _process_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process's own environment: what a service reads when it is given no environment of its own."""
    for name in ENDPOINTS:
        for env in (f"OPS_{name.upper()}_URL", f"OPS_{name.upper()}__URL"):
            monkeypatch.delenv(env, raising=False)
    for env in ("OPS_AUTH_MODE", "OPS_STOP_WAIT_S", "OPS_BIND_HOST"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("OPS_ENVIRONMENT", "dev")
    monkeypatch.setenv("OPS_MODELS_KEY", "mk_process")
    monkeypatch.setenv("OPS_DATABASE_URL", PROCESS_URL)


def key() -> str | None:
    """The models key the caller's settings hold."""
    held = Settings().models_key
    return held.get_secret_value() if held else None


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


async def test_two_services_at_once_each_read_their_own_key_and_database_and_the_process_reads_its_own() -> None:

    both = asyncio.Barrier(2)

    async def as_service(name: str, environment: Mapping[str, str]) -> tuple[str | None, str | None, str]:
        kit_settings.enter_scope(name, environment)
        await both.wait()
        return kit_settings.scope(), key(), Settings().database_url

    seen = await asyncio.wait_for(
        asyncio.gather(
            as_service("ledger-service", {"OPS_MODELS_KEY": "mk_ledger", "OPS_DATABASE_URL": LEDGER_URL}),
            # No key of its own: it must not be handed the process's.
            as_service("billing-service", {"OPS_DATABASE_URL": BILLING_URL}),
        ),
        WAIT_S,
    )
    assert seen == [("ledger-service", "mk_ledger", LEDGER_URL), ("billing-service", None, BILLING_URL)]
    assert (kit_settings.scope(), key(), Settings().database_url) == (None, "mk_process", PROCESS_URL)


async def test_each_service_reads_key_files_from_its_own_folder_and_never_from_anothers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders = {name: tmp_path / name for name in ("process", "ledger", "billing")}
    for folder in folders.values():
        folder.mkdir()
    (folders["process"] / "ops_review_key").write_text("rk_process")
    (folders["ledger"] / "ops_review_key").write_text("rk_ledger")
    # The process's folder is set after the settings module was imported: a folder is read when settings are.
    monkeypatch.setenv("OPS_SECRETS_DIR", str(folders["process"]))

    async def as_service(name: str, environment: Mapping[str, str]) -> str:
        kit_settings.enter_scope(name, environment)
        return Settings().review_key.get_secret_value()

    seen = await asyncio.wait_for(
        asyncio.gather(
            as_service("ledger-service", {"OPS_SECRETS_DIR": str(folders["ledger"])}),
            # Its own folder holds no review key: it keeps the default, never the ledger's or the process's file.
            as_service("billing-service", {"OPS_SECRETS_DIR": str(folders["billing"])}),
        ),
        WAIT_S,
    )
    default = Settings.model_fields["review_key"].default.get_secret_value()
    assert seen == ["rk_ledger", default]
    assert Settings().review_key.get_secret_value() == "rk_process"


async def test_a_task_and_a_thread_started_inside_a_service_read_that_services_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEDGER_PROVIDER_KEY", "sk-process")

    async def in_task() -> str | None:
        return key()

    async def inside() -> dict[str, str | None]:
        return {
            "a task": await asyncio.create_task(in_task()),
            "a thread": await asyncio.to_thread(key),
            "a variable a setting names, in a thread": await asyncio.to_thread(
                kit_settings.named_env_value, "LEDGER_PROVIDER_KEY"
            ),
        }

    ledger = kit_serve.scope("ledger-service", {"OPS_MODELS_KEY": "mk_ledger", "LEDGER_PROVIDER_KEY": "sk-ledger"})
    seen = await asyncio.wait_for(asyncio.create_task(inside(), context=ledger), WAIT_S)
    assert seen == {
        "a task": "mk_ledger",
        "a thread": "mk_ledger",
        "a variable a setting names, in a thread": "sk-ledger",
    }


def test_a_line_written_inside_a_service_names_it_and_a_line_outside_names_the_process() -> None:

    def write() -> None:
        get_logger("ops_kit.test").info("kit.saved")
        logging.getLogger("some.library").warning("library said")

    with captured_logging("one-process") as out:
        inside = contextvars.copy_context()
        inside.run(kit_logging.name_service, "ledger-service")
        inside.run(write)
        write()
    assert [(line["event"], line["service.name"]) for line in lines(out)] == [
        ("kit.saved", "ledger-service"),
        ("library said", "ledger-service"),
        ("kit.saved", "one-process"),
        ("library said", "one-process"),
    ]


async def test_a_service_that_is_only_its_own_work_serves_until_stopped_and_its_error_ends_the_start() -> None:
    events: list[str] = []
    running = asyncio.Event()

    async def work(stop: asyncio.Event) -> None:
        running.set()
        await stop.wait()
        events.append("work ended")

    stop = asyncio.Event()
    worker = service("worker", Parts(listeners=(), run=work), events)  # pyright: ignore[reportCallIssue]
    serving = asyncio.create_task(serve(worker, Settings(), stop))
    try:
        await asyncio.wait_for(running.wait(), WAIT_S)
        ended, _ = await asyncio.wait({serving}, timeout=STILL_S)
        assert not ended, "the service ended while its work was still running"
        stop.set()
        await asyncio.wait_for(serving, WAIT_S)
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    assert events == ["worker built", "work ended", "worker closed"]

    class Broken(RuntimeError):
        pass

    async def breaks(_: asyncio.Event) -> None:
        raise Broken("the queue is gone")

    broken = service("worker", Parts(listeners=(), run=breaks), events)  # pyright: ignore[reportCallIssue]
    with pytest.raises(Broken):
        await asyncio.wait_for(serve(broken, Settings(), asyncio.Event()), WAIT_S)
    assert events[-1] == "worker closed"


def asking() -> FastAPI:
    """An app whose one route logs a line and answers with the models key of the settings it reads."""
    made = FastAPI()

    @made.get("/who")
    async def who() -> str | None:  # pyright: ignore[reportUnusedFunction]
        get_logger("ops_kit.test").info("kit.asked")
        return key()

    return made


def listening(
    name: str,
    port: int,
    events: list[str],
    *,
    made: FastAPI | None = None,
    seed: Callable[[Settings], Awaitable[None]] | None = None,
    environment: Mapping[str, str] | None = None,
) -> Any:
    """A member that serves one app on `port`, with its own environment and nothing of the process's."""

    built = service(name, Parts(listeners=(Listener(made or app(f"/{name}", events), port),)), events)
    return kit_serve.Member(
        Service(name=name, build=built.build, seed=seed), {"OPS_BIND_HOST": HOST, **(environment or {})}
    )


@asynccontextmanager
async def serving_all(members: Sequence[Any], ports: tuple[int, ...]) -> AsyncGenerator[None]:
    """Prepares and serves the members in this loop, yields once every port answers, then stops them all."""

    stop = asyncio.Event()
    serving = asyncio.create_task(kit_serve.serve_all(kit_serve.prepare_all(members), stop))
    try:
        async with asyncio.timeout(WAIT_S):
            while not all([await answers(port) for port in ports]):
                if serving.done():
                    serving.result()
                await asyncio.sleep(POLL_S)
        yield
        stop.set()
        await asyncio.wait_for(serving, WAIT_S)
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)


async def test_two_services_in_one_loop_each_answer_with_their_own_key_and_log_under_their_own_name() -> None:
    ledger, billing = free_port(), free_port()
    members = [
        listening("ledger-service", ledger, [], made=asking(), environment={"OPS_MODELS_KEY": "mk_ledger"}),
        listening("billing-service", billing, [], made=asking(), environment={"OPS_MODELS_KEY": "mk_billing"}),
    ]
    with captured_logging("one-process") as out:
        async with serving_all(members, (ledger, billing)), httpx.AsyncClient(timeout=WAIT_S) as client:
            answered = [(await client.get(f"http://{HOST}:{port}/who")).json() for port in (ledger, billing)]
    asked = [line["service.name"] for line in lines(out) if line["event"] == "kit.asked"]
    assert (answered, asked) == (["mk_ledger", "mk_billing"], ["ledger-service", "billing-service"])


async def test_a_service_whose_seed_waits_for_another_services_port_still_starts() -> None:
    events: list[str] = []
    index, store = free_port(), free_port()

    async def seed(_: Settings) -> None:
        async with asyncio.timeout(SEED_WAIT_S):
            while not await answers(store):  # noqa: ASYNC110 - a port has no event to wait on
                await asyncio.sleep(POLL_S)
        events.append("index-service seeded")

    members = [listening("index-service", index, events, seed=seed), listening("store-service", store, events)]
    async with serving_all(members, (index, store)):
        assert events == ["store-service built", "index-service seeded", "index-service built"]


def test_a_service_that_cannot_be_prepared_exits_naming_it_before_any_service_starts() -> None:

    checked: list[tuple[str, str | None]] = []
    started: list[str] = []

    def unstarted(name: str, *needs: str) -> Service:
        async def seed(_: Settings) -> None:
            started.append(f"{name} seeded")

        def check(settings: Settings) -> None:
            checked.append((name, settings.models_key.get_secret_value() if settings.models_key else None))

        build = service(name, Parts(listeners=()), started).build
        return Service(name=name, build=build, seed=seed, check=check, endpoints=lambda _: needs)

    members = [
        kit_serve.Member(unstarted("ledger-service"), {"OPS_MODELS_KEY": "mk_ledger"}),
        kit_serve.Member(unstarted("billing-service", "agents"), {"OPS_MODELS_KEY": "mk_billing"}),
        kit_serve.Member(unstarted("audit-service"), {"OPS_MODELS_KEY": "mk_audit"}),
    ]
    with pytest.raises(SystemExit) as stopped:
        kit_serve.prepare_all(members)
    message = str(stopped.value)
    assert message.startswith("billing-service: ") and "OPS_AGENTS_URL" in message, message
    assert (checked, started) == ([("ledger-service", "mk_ledger")], [])


async def test_a_service_whose_port_is_taken_fails_the_start_by_name_and_stops_the_others() -> None:

    events: list[str] = []
    good = free_port()
    with taken_port() as taken:
        ready = kit_serve.prepare_all(
            [listening("ledger-service", good, events), listening("billing-service", taken, events)],
        )
        with pytest.raises(StartFailed) as failed:
            await asyncio.wait_for(kit_serve.serve_all(ready, asyncio.Event()), WAIT_S)
    assert str(failed.value).startswith("billing-service: "), str(failed.value)
    assert "ledger-service closed" in events, events
    assert not await answers(good)
