"""How every Python service starts and stops, in one order: read settings, require the services and keys it needs,
check its schema, seed, build, listen, and on a stop signal tell the open event streams to end, drain the servers for
at most `stop_wait_s`, end the background jobs and close what the build opened. A service's `__main__` describes
itself as a `Service` and calls `main`.

`prepare` is the synchronous part and `serve` the part that runs in an event loop. `serve` installs no signal handler
and ends when `stop` is set, so one caller can run several services in one loop.

A process that runs several services describes each as a `Member` and calls `main_all`. Each member runs in its own
`scope`: a context that holds the environment its settings are read from and the name on its log lines, so nothing
one member reads or writes is another's."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import math
import signal
import sys
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import FrameType

import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError
from uvicorn.config import STARTUP_FAILURE

from .logging import configure_logging, get_logger, name_service
from .settings import Settings, enter_scope, require_keys

log = get_logger(__name__)

# A background job: runs beside the servers and returns once the event it is given is set.
Job = Callable[[asyncio.Event], Awaitable[None]]


# How long the tasks still running when the process's work has ended get to finish once cancelled.
LEFT_WAIT_S = 2.0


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
        try:
            service.check(settings)
        except ValidationError as e:
            # `from None`: the error holds the refused value (a key, an address with a password), and nothing that
            # prints this exit may print it.
            raise SystemExit(f"{service.name}: {_refused(e, prefix='')}") from None
    require_keys(settings, *service.keys)
    if service.schema is not None:
        service.schema(settings)
    return settings


def _refused(error: ValidationError, *, prefix: str = "OPS_") -> str:
    """Each refused value by the variable that sets it, never the value; a rule over several settings names them in
    its own message. A service's own settings model names its variables whole, so its `prefix` is empty."""
    return "; ".join(
        f"{prefix}{'__'.join(str(part) for part in e['loc']).upper()}: {e['msg']}" if e["loc"] else e["msg"]
        for e in error.errors()
    )


def _said(error: BaseException) -> str:
    """What an exit message or a log line says of a failed start: a value a model refused by its variable alone."""
    if isinstance(error, ValidationError):
        return _refused(error, prefix="")
    return f"{type(error).__name__}: {error}"


def _log_failed(event: str, error: Exception) -> None:
    """Logs a failed start with its traceback, except a refused value's: pydantic's error text holds the value."""
    if isinstance(error, ValidationError):
        log.error(event, error=_said(error))
    else:
        log.error(event, exc_info=error)


def _cause(error: Exception) -> Exception | None:
    """What an exit made from `error` may carry as its cause: nothing when the error holds a refused value."""
    return None if isinstance(error, ValidationError) else error


async def serve(service: Service, settings: Settings, stop: asyncio.Event) -> None:
    """Seeds, builds and serves `service` until `stop` is set; raises StartFailed when a server cannot start."""
    if service.seed is not None and not await _unless_stopped(service.seed(settings), stop):
        return
    async with service.build(settings) as parts:
        jobs_stop = asyncio.Event()
        # Tasks of their own, not a TaskGroup's: a group waits for every task without a limit, and a job that
        # swallows its cancellation would keep the service from ever stopping.
        jobs = [asyncio.create_task(_kept(service.name, job, jobs_stop)) for job in parts.jobs]
        try:
            started, failed = await _work(parts, settings.bind_host, stop, settings.stop_wait_s)
        finally:
            await _end(service.name, jobs, jobs_stop, settings.stop_wait_s)
        if failed is not None:
            raise failed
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
    """A context in which the process is the service `name` alone: its settings are read from `environment` and its
    log lines carry its name. What runs in it, and every task and thread started from there, stays in it."""
    made = contextvars.copy_context()
    made.run(enter_scope, name, environment)
    made.run(name_service, name)
    return made


@dataclass(frozen=True)
class Member:
    """One service of a process that runs several, with the environment its settings are read from."""

    service: Service
    environment: Mapping[str, str]
    # Awaited in the member's scope before it starts: a member that must wait for a go-ahead.
    hold: Callable[[], Awaitable[None]] | None = None


@dataclass(frozen=True)
class Ready:
    """A prepared member: its settings and the context it runs in."""

    service: Service
    settings: Settings
    context: contextvars.Context
    hold: Callable[[], Awaitable[None]] | None = None


def _named(name: str, text: object) -> str:
    said = str(text)
    return said if said.startswith(f"{name}: ") else f"{name}: {said}"


def prepare_all(members: Sequence[Member]) -> list[Ready]:
    """`prepare` of each member in its own scope, in order, before any loop runs (the schema check runs a loop of its
    own); exits naming the member that cannot start, with nothing started."""
    ready: list[Ready] = []
    for member in members:
        name = member.service.name
        context = scope(name, member.environment)
        try:
            settings = context.run(prepare, member.service)
        except SystemExit as e:
            raise SystemExit(_named(name, e.code)) from e
        except Exception as e:
            context.run(_log_failed, "service_not_prepared", e)
            raise SystemExit(_named(name, _said(e))) from _cause(e)
        ready.append(Ready(member.service, settings, context, member.hold))
    return ready


async def serve_all(ready: Sequence[Ready], stop: asyncio.Event) -> None:
    """Every member at once, each in its scope, until `stop` is set: none waits for another to start, so a seed that
    waits for another member's port gets it. Raises StartFailed naming the member that failed or ended by itself,
    once the others have stopped."""
    ending = asyncio.Event()
    failed: list[StartFailed] = []

    async def one(each: Ready) -> None:
        name = each.service.name
        try:
            if each.hold is not None and not await _unless_stopped(each.hold(), ending):
                return
            await serve(each.service, each.settings, ending)
            if not ending.is_set():
                failed.append(StartFailed(f"{name}: ended by itself"))
        except StartFailed as e:
            failed.append(StartFailed(_named(name, e)))
        except SystemExit as e:
            # A build or a seed that ends the process by itself (a file it needs is missing): the exit is this
            # member's, named, and the others stop in order.
            failed.append(StartFailed(_named(name, e.code)))
        except Exception as e:
            _log_failed("service_failed", e)
            failed.append(StartFailed(_named(name, _said(e))))
        finally:
            ending.set()

    async def when_stopped() -> None:
        await stop.wait()
        ending.set()

    async with asyncio.TaskGroup() as group:
        watching = group.create_task(when_stopped())
        async with asyncio.TaskGroup() as serving:
            for each in ready:
                serving.create_task(one(each), context=each.context, name=each.service.name)
        watching.cancel()
    if failed:
        raise failed[0]


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signals to its caller. uvicorn's own handlers raise the signal again once the server
    has stopped, which ends the process before its jobs and connections are closed."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _end_streams(ending: bool = True) -> None:
    """Tells every open event stream of the process to end. sse-starlette learns of a shutdown from uvicorn's signal
    handler, which `_Server` leaves to its caller, so without this a stream stays open and its server never drains.
    The library keeps one flag for the process: a stop of one service of several is a stop of them all. Read from the
    loaded modules, since only a service that streams events installs the library."""
    library = sys.modules.get("sse_starlette.sse")
    if library is not None:
        library.AppStatus.should_exit = ending


async def _listen(listeners: Sequence[Listener], host: str, stop: asyncio.Event, drain_s: float) -> bool:
    """One server per listener until `stop` is set, then at most `drain_s` for the requests in flight: event streams
    are told to end, and whatever is still open after the wait is dropped. A server that ends by itself takes the
    others with it. Answers whether every server started."""
    if not stop.is_set():
        _end_streams(False)  # a flag left by an earlier stop in this process (one test after another)
    servers = [
        _Server(
            uvicorn.Config(
                each.app,
                host=host,
                port=each.port,
                log_config=None,
                access_log=False,
                proxy_headers=each.proxy_headers,
                # uvicorn counts whole seconds; without a limit it waits for an open stream for ever.
                timeout_graceful_shutdown=math.ceil(drain_s),
            )
        )
        for each in listeners
    ]

    def stop_all() -> None:
        _end_streams()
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


async def _work(parts: Parts, host: str, stop: asyncio.Event, drain_s: float) -> tuple[bool, Exception | None]:
    """The servers, and beside them the work that is the service itself: when either ends the other is told to.
    Answers whether every server started, and the error the work ended with."""
    work = parts.run
    if work is None:
        return await _listen(parts.listeners, host, stop, drain_s), None
    ending = asyncio.Event()
    failed: list[Exception] = []

    async def run() -> None:
        try:
            await work(ending)
        except Exception as e:
            failed.append(e)
        finally:
            ending.set()

    async def listen() -> bool:
        try:
            if not parts.listeners:
                await ending.wait()
                return True
            return await _listen(parts.listeners, host, ending, drain_s)
        finally:
            ending.set()

    async def when_stopped() -> None:
        await stop.wait()
        ending.set()

    async with asyncio.TaskGroup() as group:
        watching = group.create_task(when_stopped())
        async with asyncio.TaskGroup() as both:
            both.create_task(run())
            listening = both.create_task(listen())
        watching.cancel()
    return listening.result(), failed[0] if failed else None


async def _kept(name: str, job: Job, stop: asyncio.Event) -> None:
    # A job reports its own failed passes; one that still escapes is logged, and the servers go on.
    try:
        await job(stop)
    except Exception as e:
        log.warning("service_job_stopped", process=name, error=f"{type(e).__name__}: {e}"[:500])


async def _end(name: str, jobs: Sequence[asyncio.Task[None]], stop: asyncio.Event, wait_s: float) -> None:
    """Tells the jobs to stop and waits `wait_s` for the pass each is in, then cancels what is still running and waits
    as long again. A job still running after that swallowed its cancellation: it is logged and left behind, so the
    service stops without it."""
    stop.set()
    if not jobs:
        return
    _, late = await asyncio.wait(jobs, timeout=wait_s)
    for job in late:
        job.cancel()
    if not late:
        return
    _, stuck = await asyncio.wait(late, timeout=wait_s)
    if stuck:
        log.error("service_job_abandoned", process=name, jobs=len(stuck), waited_s=wait_s)


async def _until_signalled(work: Callable[[asyncio.Event], Awaitable[None]]) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def ask(signum: int, _: FrameType | None) -> None:
        # A second Ctrl+C gets Python's own handler, so it ends a shutdown that is taking too long.
        if signum == signal.SIGINT:
            signal.signal(signal.SIGINT, signal.default_int_handler)
        loop.call_soon_threadsafe(stop.set)

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, ask)
    await work(stop)


def _run(work: Callable[[asyncio.Event], Awaitable[None]]) -> None:
    """`work` in a loop of its own until a stop signal, as `asyncio.run` would, except for how the loop closes:
    `asyncio.run` waits without a limit for every task it cancels, so one task that swallows its cancellation would
    keep the process from exiting."""
    # The loop uvicorn picks for its own `run` (uvloop where it is installed). log_config=None: a Config sets up
    # uvicorn's own log handlers when it is made, and their lines are not JSON, name no service and hide no token.
    factory = uvicorn.Config(app="", log_config=None, access_log=False).get_loop_factory()
    loop = (factory or asyncio.new_event_loop)()
    asyncio.set_event_loop(loop)
    try:
        with contextlib.suppress(KeyboardInterrupt):
            loop.run_until_complete(_until_signalled(work))
    finally:
        try:
            loop.run_until_complete(_close(loop))
        finally:
            asyncio.set_event_loop(None)
            loop.close()


async def _close(loop: asyncio.AbstractEventLoop) -> None:
    left = [task for task in asyncio.all_tasks(loop) if task is not asyncio.current_task()]
    for task in left:
        task.cancel()
    if left:
        await asyncio.wait(left, timeout=LEFT_WAIT_S)
    await loop.shutdown_asyncgens()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(loop.shutdown_default_executor(), LEFT_WAIT_S)


def main(service: Service) -> None:
    """The whole start of one service's process: logging, `prepare`, then `serve` until SIGINT or SIGTERM."""
    configure_logging(service=service.name)
    settings = prepare(service)
    try:
        _run(lambda stop: serve(service, settings, stop))
    except StartFailed as e:
        raise SystemExit(STARTUP_FAILURE) from e
    except ValidationError as e:
        # A seed or a build refused a value: named by its variable, and `from None` as in `prepare`.
        raise SystemExit(f"{service.name}: {_said(e)}") from None


def main_all(
    name: str,
    members: Sequence[Member],
    *,
    within: Callable[[], AbstractAsyncContextManager[None]] | None = None,
) -> None:
    """The whole start of a process that runs several services: logging under the process's `name` for the lines no
    member writes, `prepare_all`, then `serve_all` until SIGINT or SIGTERM, inside `within` when one is given. A member
    that cannot start ends the process, and the exit message names it."""
    configure_logging(service=name)
    ready = prepare_all(members)

    async def work(stop: asyncio.Event) -> None:
        async with within() if within is not None else contextlib.nullcontext():
            await serve_all(ready, stop)

    try:
        _run(work)
    except StartFailed as e:
        raise SystemExit(str(e)) from e
