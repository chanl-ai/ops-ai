"""How every Python service starts and stops, in one order: read settings, require the services and keys it needs,
check its schema, seed, build, listen, and on a stop signal tell the open event streams to end, drain the servers,
end the background jobs and close what the build opened. A service's `__main__` describes itself as a `Service` and
calls `main`. A service alone in its process takes as long as it needs to stop, up to the platform's kill; the
services of one process share a stop limit of `stop_wait_s`, so one that hangs does not hold the others.

`prepare` is the synchronous part and `serve` the part that runs in an event loop. `serve` installs no signal handler
and ends when `stop` is set, so one caller can run several services in one loop.

A process that runs several services describes each as a `Member` and calls `main_all`. Each member runs in its own
`scope`: a context that holds the environment its settings are read from and the name on its log lines, so nothing
one member reads or writes is another's."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import signal
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable, Coroutine, Generator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import FrameType
from typing import Any

import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError
from uvicorn.config import STARTUP_FAILURE

from .logging import configure_logging, get_logger, name_service
from .settings import Settings, StartRefused, enter_scope, require_keys
from .telemetry import Collector, exporting

log = get_logger(__name__)

# A background job: runs beside the servers and returns once the event it is given is set.
Job = Callable[[asyncio.Event], Awaitable[None]]


# In a process of several services a stop has one deadline, `stop_wait_s` after it was asked, which is already short of
# the time a platform gives before it kills (Settings.stop_wait_s). Requests in flight have all of it but the last
# `stop_exit_wait_s`, left for the app's own shutdown; a server still shutting down is cancelled at the deadline, a
# service's own work still running at SERVED of it and a job still in its pass at JOBS of it. What swallowed its
# cancellation is left behind at the deadline. The steps overlap, never add up.
SERVED, JOBS = 0.6, 0.8


class _Deadline:
    """The one deadline of a stop: `wait_s` after the first `begin`, or none when the stop is not `limited`."""

    def __init__(self, wait_s: float, closing_s: float, *, limited: bool) -> None:
        self.wait_s = wait_s
        self.limited = limited
        # How long requests in flight have before they are dropped. uvicorn counts whole seconds, and reads 0 and None
        # as no limit.
        self.drain_s = max(1, int(wait_s - closing_s)) if limited else None
        self._began: float | None = None

    def begin(self) -> None:
        if self._began is None:
            self._began = asyncio.get_running_loop().time()

    def left(self, share: float = 1.0) -> float | None:
        """Seconds until `share` of the deadline has passed, None without a limit; the stop begins now when nothing
        began it."""
        if not self.limited:
            return None
        self.begin()
        assert self._began is not None
        return max(0.0, self._began + self.wait_s * share - asyncio.get_running_loop().time())


async def _over[T](name: str, what: str, tasks: Sequence[asyncio.Task[T]], deadline: _Deadline, share: float) -> int:
    """Waits for `tasks` until `share` of the stop's deadline, cancels what still runs and waits for that until the
    deadline itself. Answers how many still run then: each swallowed its cancellation and is left behind."""
    if not tasks:
        return 0
    _, late = await asyncio.wait(tasks, timeout=deadline.left(share))
    if not late:
        return 0
    for task in late:
        task.cancel()
    _, stuck = await asyncio.wait(late, timeout=deadline.left())
    log.error("service_stop_cut_short", process=name, what=what, cancelled=len(late), abandoned=len(stuck))
    return len(stuck)


class StartFailed(RuntimeError):
    """A server could not start (its port is taken, or its app's start-up failed)."""


class EndedByItself(StartRefused, RuntimeError):
    """A part of a service ended though no stop was asked, so the process exits non-zero instead of as stopped. Its
    words are the product's own and are printed (`_said`)."""


def _cancelled_by_us() -> bool:
    """Whether the running task itself was asked to cancel; a CancelledError otherwise came from inside the work."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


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
    # Builds the client the process's spans are posted with. Handed in: this package does not import ops_identity.
    collector: Callable[[Settings], Collector] | None = None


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
    """What an exit message or a log line says of a failed start or an escaped job: a value a model refused by its
    variable alone, a refusal in the product's own words (`StartRefused`: a key not set, a schema behind) as written,
    and any other error by its type alone. An error's text is whatever a library put there (an address with its
    password, a row), so it is never printed."""
    if isinstance(error, ValidationError):
        return _refused(error, prefix="")
    if isinstance(error, StartRefused):
        return str(error)
    return type(error).__name__


def _raised_at(error: BaseException) -> str:
    """The file and line that raised `error`: where to look, with none of the error's text."""
    frames = traceback.extract_tb(error.__traceback__)
    return f"{frames[-1].filename}:{frames[-1].lineno}" if frames else "unknown"


def _log_not_prepared(error: Exception) -> None:
    """Logs a failed `prepare` by what `_said` gives and where it was raised, never its text or its traceback (a
    traceback ends with the text)."""
    log.error("service_not_prepared", error=_said(error), raised_at=_raised_at(error))


def _log_failed(error: Exception) -> None:
    """Logs a failed seed or build as `_log_not_prepared` does a failed `prepare`."""
    log.error("service_failed", error=_said(error), raised_at=_raised_at(error))


def _own_task[T](work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    """A task of its own, not a TaskGroup's: a group waits for every child without a limit, so one server, worker or
    job that swallows its cancellation would keep the service from ever stopping. Every caller cancels what it
    started and leaves it at the stop deadline (`_over`)."""
    return asyncio.create_task(work)


async def serve(service: Service, settings: Settings, stop: asyncio.Event, *, limited: bool = False) -> None:
    """Seeds, builds and serves `service` until `stop` is set; raises StartFailed when a server cannot start and
    EndedByItself when a server or the service's work ends without that stop. A `limited` stop ends by the stop's
    deadline; without it every part is waited for."""
    try:
        await _serve(service, settings, stop, limited)
    except asyncio.CancelledError:
        if stop.is_set() or _cancelled_by_us():
            raise
        raise EndedByItself(f"{service.name}: a cancel nobody asked for ended it") from None


async def _serve(service: Service, settings: Settings, stop: asyncio.Event, limited: bool) -> None:
    if service.seed is not None and not await _unless_stopped(service.seed(settings), stop):
        return
    async with service.build(settings) as parts:
        jobs_stop = asyncio.Event()
        deadline = _Deadline(settings.stop_wait_s, settings.stop_exit_wait_s, limited=limited)
        jobs = [_own_task(_kept(service.name, job, jobs_stop)) for job in parts.jobs]
        try:
            started, failed = await _work(service.name, parts, settings.bind_host, stop, deadline)
        finally:
            jobs_stop.set()
            stuck = await _over(service.name, "jobs", jobs, deadline, JOBS)
            if stuck:
                log.error("service_job_abandoned", process=service.name, jobs=stuck, waited_s=deadline.wait_s)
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
    if running.cancelled() and not stop.is_set():
        raise asyncio.CancelledError  # the work cancelled itself: serve names the service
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
            context.run(_log_not_prepared, e)
            raise SystemExit(_named(name, _said(e))) from None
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
            await serve(each.service, each.settings, ending, limited=True)
            if not ending.is_set():
                failed.append(StartFailed(f"{name}: ended by itself"))
        except StartFailed as e:
            failed.append(StartFailed(_named(name, e)))
        except SystemExit as e:
            # A build or a seed that ends the process by itself (a file it needs is missing): the exit is this
            # member's, named, and the others stop in order.
            failed.append(StartFailed(_named(name, e.code)))
        except Exception as e:
            _log_failed(e)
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


async def _listen(
    name: str, listeners: Sequence[Listener], host: str, stop: asyncio.Event, deadline: _Deadline
) -> tuple[bool, Exception | None]:
    """One server per listener until `stop` is set, then event streams are told to end and the servers drain. Under a
    limited deadline requests still in flight after `deadline.drain_s` are dropped, and a server whose app is still
    shutting down at the deadline is cancelled. A server that ends by itself takes the others with it. Answers whether
    every server started, and the error of one that ended by itself after it had."""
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
                timeout_graceful_shutdown=deadline.drain_s,
            )
        )
        for each in listeners
    ]
    stopping = asyncio.Event()

    def stop_all() -> None:
        deadline.begin()
        stopping.set()
        _end_streams()
        for server in servers:
            server.should_exit = True

    broke: list[Exception] = []

    def ended(server: _Server, how: str) -> None:
        if server.started and not stopping.is_set():
            broke.append(EndedByItself(f"{name}: the server on port {server.config.port} {how}"))

    async def run(server: _Server) -> None:
        try:
            await server.serve()
            ended(server, "ended by itself")
        except SystemExit:
            # uvicorn's answer to a port it cannot bind or an app whose start-up failed; it has logged why.
            pass
        except asyncio.CancelledError:
            if _cancelled_by_us():
                raise
            ended(server, "was cancelled by itself")
        except Exception as e:
            _log_failed(e)
            ended(server, f"broke ({type(e).__name__})")
        finally:
            stop_all()

    async def when_stopped() -> None:
        await stop.wait()
        stop_all()

    watching = _own_task(when_stopped())
    serving = [_own_task(run(server)) for server in servers]
    try:
        await stopping.wait()
        await _over(name, "servers", serving, deadline, 1.0)
    finally:
        watching.cancel()
        for task in serving:
            task.cancel()
    return all(server.started for server in servers), broke[0] if broke else None


async def _work(
    name: str, parts: Parts, host: str, stop: asyncio.Event, deadline: _Deadline
) -> tuple[bool, Exception | None]:
    """The servers, and beside them the work that is the service itself: when either ends the other is told to, and
    under a limited deadline work still running at SERVED of it is cancelled. Answers whether every server started,
    and the error the work ended with."""
    work = parts.run
    if work is None:
        return await _listen(name, parts.listeners, host, stop, deadline)
    ending = asyncio.Event()
    failed: list[Exception] = []

    async def run() -> None:
        try:
            await work(ending)
            if not (ending.is_set() or stop.is_set()):
                failed.append(EndedByItself(f"{name}: its work ended by itself"))
        except asyncio.CancelledError:
            if _cancelled_by_us():
                raise
            failed.append(EndedByItself(f"{name}: its work was cancelled by itself"))
        except Exception as e:
            failed.append(e)
        finally:
            ending.set()

    async def when_stopped() -> None:
        await stop.wait()
        ending.set()

    watching = _own_task(when_stopped())
    running = _own_task(run())
    try:
        if parts.listeners:
            started, broke = await _listen(name, parts.listeners, host, ending, deadline)
            failed += [broke] if broke is not None else []
        else:
            await ending.wait()
            started = True
    finally:
        watching.cancel()
        ending.set()
        await _over(name, "work", [running], deadline, SERVED)
    return started, failed[0] if failed else None


async def _kept(name: str, job: Job, stop: asyncio.Event) -> None:
    # A job reports its own failed passes; one that still escapes is logged, and the servers go on.
    try:
        await job(stop)
    except Exception as e:
        log.warning("service_job_stopped", process=name, error=_said(e), raised_at=_raised_at(e))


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


def _run(
    work: Callable[[asyncio.Event], Awaitable[None]], exit_wait_s: float, flush: Callable[[float], None] | None = None
) -> None:
    """`work` in a loop of its own until a stop signal, as `asyncio.run` would, except for how the loop closes:
    `asyncio.run` waits without a limit for every task it cancels, so one task that swallows its cancellation would
    keep the process from exiting. Here the tasks left, and then the loop's threads, get `exit_wait_s` each. `flush`
    is called last with what is left of those two waits, so it adds nothing to the longest stop."""
    # The stop handlers call into the loop. Before it closes a signal gets the handlers that were there before.
    before = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    # The loop uvicorn picks for its own `run` (uvloop where it is installed). log_config=None: a Config sets up
    # uvicorn's own log handlers when it is made, and their lines are not JSON, name no service and hide no token.
    factory = uvicorn.Config(app="", log_config=None, access_log=False).get_loop_factory()
    loop = (factory or asyncio.new_event_loop)()
    asyncio.set_event_loop(loop)
    try:
        with contextlib.suppress(KeyboardInterrupt):
            loop.run_until_complete(_until_signalled(work))
    finally:
        closing = time.monotonic()
        try:
            loop.run_until_complete(_close(loop, exit_wait_s))
        finally:
            if threading.current_thread() is threading.main_thread():
                for signum, handler in before.items():
                    signal.signal(signum, signal.SIG_DFL if handler is None else handler)
            asyncio.set_event_loop(None)
            loop.close()
            if flush is not None:
                flush(max(0.0, closing + 2 * exit_wait_s - time.monotonic()))


async def _close(loop: asyncio.AbstractEventLoop, wait_s: float) -> None:
    left = [task for task in asyncio.all_tasks(loop) if task is not asyncio.current_task()]
    for task in left:
        task.cancel()
    if left:
        await asyncio.wait(left, timeout=wait_s)
    await loop.shutdown_asyncgens()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(loop.shutdown_default_executor(), wait_s)


def main(service: Service) -> None:
    """The whole start of one service's process: logging, `prepare`, then `serve` until SIGINT or SIGTERM."""
    configure_logging(service=service.name)
    try:
        settings = prepare(service)
    except Exception as e:
        # A check failed (a schema check that cannot reach its database): logged and named as `prepare_all` does, so
        # no traceback prints the error's text. An exit `prepare` raised already says what to set.
        _log_not_prepared(e)
        raise SystemExit(_named(service.name, _said(e))) from None
    try:
        flush = exporting(service.name, settings, service.collector)
        _run(lambda stop: serve(service, settings, stop), settings.stop_exit_wait_s, flush)
    except StartFailed as e:
        raise SystemExit(STARTUP_FAILURE) from e
    except Exception as e:
        # A seed or a build failed: a refused value named by its variable, any other error by its type, and `from
        # None` as in `prepare`, so nothing prints the error's own text.
        _log_failed(e)
        raise SystemExit(_named(service.name, _said(e))) from None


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

    # Each member reads an environment of its own, and the process posts to one collector with one client.
    services = ", ".join(each.service.name for each in ready)
    if len({each.settings.telemetry_endpoint for each in ready}) > 1:
        raise SystemExit(
            f"{name}: OPS_TELEMETRY_ENDPOINT is not the same for every service of the process ({services}). The "
            "process posts to one collector: set the one address for all of them, or for none"
        )
    if len({each.settings.telemetry_post_timeout_s for each in ready if each.settings.telemetry_endpoint}) > 1:
        raise SystemExit(
            f"{name}: OPS_TELEMETRY_POST_TIMEOUT_S is not the same for every service of the process ({services}). The "
            "process posts to one collector: set the one wait for all of them, or for none"
        )
    try:
        flush = exporting(name, ready[0].settings, ready[0].service.collector) if ready else None
    except Exception as e:
        _log_failed(e)
        raise SystemExit(_named(name, _said(e))) from None
    try:
        _run(work, max((each.settings.stop_exit_wait_s for each in ready), default=0.0), flush)
    except StartFailed as e:
        raise SystemExit(str(e)) from e
