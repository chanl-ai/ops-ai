"""The requests this process is still answering, work that ends with its caller, and a streamed reply that always runs
its ending: what lets a service stop, or a caller who leaves, end a model call the same way as its last piece does."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable

from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class OpenRequests:
    """ASGI middleware keeping `still_open`, one future per request until it has ended. A server past its grace cancels
    its requests and stops the app without waiting for them, so the stop waits on these for how each one ends."""

    def __init__(self, app: ASGIApp, still_open: set[asyncio.Future[None]]) -> None:
        self.app, self.still_open = app, still_open

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        ended = asyncio.get_running_loop().create_future()
        self.still_open.add(ended)
        try:
            await self.app(scope, receive, send)
        finally:
            self.still_open.discard(ended)
            ended.set_result(None)


class CallerLeft(Exception):
    """The caller closed the connection before the work it asked for was done."""


async def unless_left[T](caller: Request, work: Awaitable[T], ending: Callable[[], Awaitable[None]]) -> T:
    """`work`'s answer, or `CallerLeft` as soon as the caller of a request read to its end is gone. A server tells of
    that only to who asks, and nobody does before the reply starts. `work` has ended either way: a caller who left, or
    a cancel, cancels it and waits for that. `ending` runs once the caller has left, beside the work's own end and not
    after it, so it does not wait for work that is slow to let go. The request does: it is one of `OpenRequests`'
    `still_open`, which a stop waits on, until that work has ended."""

    answers: list[T] = []
    failed: list[Exception] = []
    away = False
    async with asyncio.TaskGroup() as group:

        async def run() -> None:
            # Kept and raised outside the group, so it reaches the caller as itself and not inside an ExceptionGroup.
            try:
                answers.append(await work)
            except Exception as e:
                failed.append(e)
            finally:
                if not away:
                    leaving.cancel()

        async def left() -> None:
            while (await caller.receive())["type"] != "http.disconnect":
                pass
            nonlocal away
            away = True
            working.cancel()
            try:
                await ending()
            except Exception as e:
                failed.append(e)

        working = group.create_task(run())
        leaving = group.create_task(left())
    if failed:
        raise failed[0]
    if away:
        raise CallerLeft
    if not answers:
        raise asyncio.CancelledError  # the work cancelled itself: nobody left
    return answers[0]


async def side_by_side(first: Awaitable[None], beside: Awaitable[None]) -> None:
    """Both to their own end, `first` started first. One that hangs or fails does not hold back or cancel the other,
    and a failure is raised as itself once both have ended."""
    failed: list[Exception] = []

    async def kept(work: Awaitable[None]) -> None:
        try:
            await work
        except Exception as e:
            failed.append(e)

    async with asyncio.TaskGroup() as group:
        group.create_task(kept(beside))
        await kept(first)
    if failed:
        raise failed[0]


class EndedReply(StreamingResponse):
    """An event stream that awaits `over` however its sending ends: read to its end, its caller gone, or cancelled by
    a service stop, which `over` is told. A background task runs only after the first two, and closing the generator
    runs nothing when the reply's head never left."""

    def __init__(self, pieces: AsyncGenerator[str], over: Callable[[bool], Awaitable[None]]) -> None:
        super().__init__(pieces, media_type="text/event-stream")
        self.over = over

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        stopped = False
        try:
            await super().__call__(scope, receive, send)
        except asyncio.CancelledError:
            stopped = True
            raise
        finally:
            await self.over(stopped)
