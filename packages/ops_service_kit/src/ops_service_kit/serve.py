"""How every Python service starts and stops, in one order: read settings, require the services and keys it needs,
check its schema, seed, build, listen, and on a stop signal drain the servers, end the background jobs and close
what the build opened. A service's `__main__` describes itself as a `Service` and calls `main`.

`prepare` is the synchronous part and `serve` the part that runs in an event loop. `serve` installs no signal handler
and ends when `stop` is set, so one caller can run several services in one loop."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import signal
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import FrameType

import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError
from uvicorn.config import STARTUP_FAILURE

from .logging import configure_logging, get_logger
from .settings import Settings, require_keys

log = get_logger(__name__)

# A background job: runs beside the servers and returns once the event it is given is set.
Job = Callable[[asyncio.Event], Awaitable[None]]


class StartFailed(RuntimeError):
    """A server could not start (its port is taken, or its app's start-up failed)."""


@dataclass(frozen=True)
class Listener:
    """One app served on one port, on settings.bind_host."""

    app: FastAPI
    port: int
    proxy_headers: bool = True


@dataclass(frozen=True)
class Parts:
    """What a built service runs."""

    listeners: Sequence[Listener]
    jobs: Sequence[Job] = ()
    # Work that is the service itself (a worker that listens on no port): the service ends when it does.
    run: Job | None = None


def _no_endpoints(_: Settings) -> Sequence[str]:
    return ()


@dataclass(frozen=True)
class Service:
    """What differs between services. `build` opens what the service runs on and closes it on exit."""

    name: str
    build: Callable[[Settings], AbstractAsyncContextManager[Parts]]
    # Settings attributes of the services this one cannot run without (Settings.require).
    endpoints: Callable[[Settings], Sequence[str]] = _no_endpoints
    # Keys that must not hold their public default outside dev (require_keys).
    keys: Sequence[str] = ()
    # Any other check of the configuration, run before the keys and the schema.
    check: Callable[[Settings], object] | None = None
    # Refuses a database behind this build. Handed in: this package does not import the store.
    schema: Callable[[Settings], None] | None = None
    seed: Callable[[Settings], Awaitable[None]] | None = None


def prepare(service: Service) -> Settings:
    """Reads Settings and runs every check that needs no event loop, before anything opens."""
    try:
        settings = Settings()
    except ValidationError as e:
        raise SystemExit(f"{service.name}: {_refused(e)}") from e
    settings.require(*service.endpoints(settings))
    if service.check is not None:
        service.check(settings)
    require_keys(settings, *service.keys)
    if service.schema is not None:
        service.schema(settings)
    return settings


def _refused(error: ValidationError) -> str:
    """Each refused value by the variable that sets it; a rule over several settings names them in its own message."""
    return "; ".join(
        f"OPS_{'__'.join(str(part) for part in e['loc']).upper()}: {e['msg']}" if e["loc"] else e["msg"]
        for e in error.errors()
    )


async def serve(service: Service, settings: Settings, stop: asyncio.Event) -> None:
    """Seeds, builds and serves `service` until `stop` is set; raises StartFailed when a server cannot start."""
    if service.seed is not None and not await _unless_stopped(service.seed(settings), stop):
        return
    async with service.build(settings) as parts:
        jobs_stop = asyncio.Event()
        async with asyncio.TaskGroup() as group:
            jobs = [group.create_task(_kept(service.name, job, jobs_stop)) for job in parts.jobs]
            try:
                started = await _listen(parts.listeners, settings.bind_host, stop)
            finally:
                await _end(jobs, jobs_stop, settings.stop_wait_s)
    if not started:
        raise StartFailed(f"{service.name}: a server could not start")


async def _unless_stopped(work: Awaitable[None], stop: asyncio.Event) -> bool:
    """Runs `work` to its end and answers True, or cancels it when `stop` is set first and answers False: a seed may
    wait a minute for another service, and a stop signal must not wait with it."""
    failed: list[Exception] = []
    async with asyncio.TaskGroup() as group:
        stopped = group.create_task(stop.wait())

        async def run() -> None:
            # Kept and raised outside the group, so it reaches the caller as itself and not inside an ExceptionGroup.
            try:
                await work
            except Exception as e:
                failed.append(e)
            finally:
                stopped.cancel()

        running = group.create_task(run())
        stopped.add_done_callback(lambda waited: None if waited.cancelled() else running.cancel())
    if failed:
        raise failed[0]
    return not running.cancelled()


def scope(name: str, environment: Mapping[str, str]) -> contextvars.Context:
    """A context in which the process is the service `name` alone: its settings and the name on its log lines."""
    raise NotImplementedError


@dataclass(frozen=True)
class Member:
    """One service of a process that runs several, with the environment its settings are read from."""

    service: Service
    environment: Mapping[str, str]
    # Awaited before the member starts.
    hold: Callable[[], Awaitable[None]] | None = None


@dataclass(frozen=True)
class Ready:
    """A prepared member: its settings and the context it runs in."""

    service: Service
    settings: Settings
    context: contextvars.Context
    hold: Callable[[], Awaitable[None]] | None = None


def prepare_all(members: Sequence[Member]) -> list[Ready]:
    """`prepare` of each member in its own scope, before any loop runs; exits naming the member that cannot start."""
    raise NotImplementedError


async def serve_all(ready: Sequence[Ready], stop: asyncio.Event) -> None:
    """Every member at once, each in its scope, until `stop` is set; raises StartFailed naming the member that failed
    or ended by itself, once the others have stopped."""
    raise NotImplementedError


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signals to its caller. uvicorn's own handlers raise the signal again once the server
    has stopped, which ends the process before its jobs and connections are closed."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


async def _listen(listeners: Sequence[Listener], host: str, stop: asyncio.Event) -> bool:
    """One server per listener until `stop` is set. A server that ends by itself takes the others with it. Answers
    whether every server started."""
    servers = [
        _Server(
            uvicorn.Config(
                each.app,
                host=host,
                port=each.port,
                log_config=None,
                access_log=False,
                proxy_headers=each.proxy_headers,
            )
        )
        for each in listeners
    ]

    def stop_all() -> None:
        for server in servers:
            server.should_exit = True

    async def run(server: _Server) -> None:
        try:
            await server.serve()
        except SystemExit:
            # uvicorn's answer to a port it cannot bind or an app whose start-up failed; it has logged why.
            pass
        finally:
            stop_all()

    async def when_stopped() -> None:
        await stop.wait()
        stop_all()

    async with asyncio.TaskGroup() as group:
        watching = group.create_task(when_stopped())
        async with asyncio.TaskGroup() as serving:
            for server in servers:
                serving.create_task(run(server))
        watching.cancel()
    return all(server.started for server in servers)


async def _kept(name: str, job: Job, stop: asyncio.Event) -> None:
    # A job reports its own failed passes; one that still escapes is logged, and the servers go on.
    try:
        await job(stop)
    except Exception as e:
        log.warning("service_job_stopped", process=name, error=f"{type(e).__name__}: {e}"[:500])


async def _end(jobs: Sequence[asyncio.Task[None]], stop: asyncio.Event, wait_s: float) -> None:
    """Tells the jobs to stop and waits for the pass each is in, then cancels what is still running."""
    stop.set()
    if not jobs:
        return
    _, late = await asyncio.wait(jobs, timeout=wait_s)
    for job in late:
        job.cancel()
    if late:
        await asyncio.wait(late)


async def _until_signalled(service: Service, settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def ask(signum: int, _: FrameType | None) -> None:
        # A second Ctrl+C gets Python's own handler, so it ends a shutdown that is taking too long.
        if signum == signal.SIGINT:
            signal.signal(signal.SIGINT, signal.default_int_handler)
        loop.call_soon_threadsafe(stop.set)

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, ask)
    await serve(service, settings, stop)


def main(service: Service) -> None:
    """The whole start of one service's process: logging, `prepare`, then `serve` until SIGINT or SIGTERM."""
    configure_logging(service=service.name)
    settings = prepare(service)
    # The loop uvicorn picks for its own `run` (uvloop where it is installed).
    loop_factory = uvicorn.Config(app="").get_loop_factory()
    try:
        asyncio.run(_until_signalled(service, settings), loop_factory=loop_factory)
    except StartFailed as e:
        raise SystemExit(STARTUP_FAILURE) from e
    except KeyboardInterrupt:
        pass
