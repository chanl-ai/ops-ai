"""How every Python service starts and stops, in one order: read settings, require the services and keys it needs,
check its schema, seed, build, listen, and on a stop signal drain the servers, end the background jobs and close
what the build opened. A service's `__main__` describes itself as a `Service` and calls `main`.

`prepare` is the synchronous part and `serve` the part that runs in an event loop. `serve` installs no signal handler
and ends when `stop` is set, so one caller can run several services in one loop."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from fastapi import FastAPI

from .settings import Settings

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
    raise NotImplementedError


async def serve(service: Service, settings: Settings, stop: asyncio.Event) -> None:
    """Seeds, builds and serves `service` until `stop` is set; raises StartFailed when a server cannot start."""
    raise NotImplementedError


def main(service: Service) -> None:
    """The whole start of one service's process: logging, `prepare`, then `serve` until SIGINT or SIGTERM."""
    raise NotImplementedError
