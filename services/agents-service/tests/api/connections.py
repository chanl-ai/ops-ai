"""How many database connections each request checks out, for the tables that hold a route to one transaction, and how
many it holds at a moment, for the routes that ask another service."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from httpx import AsyncClient
from sqlalchemy import event
from sqlalchemy.pool import Pool

Request = tuple[str, str, dict[str, Any] | None, dict[str, str]]


async def connections(c: AsyncClient, requests: list[Request]) -> list[tuple[str, str, int, int]]:
    """Each request's status and how many connections it checked out. One: the route answers in the request
    transaction. More: it calls another party, so each read takes and returns its own and none is held meanwhile."""
    request_task = asyncio.current_task()
    counted: list[int] = []

    def checked_out(*_: object) -> None:
        # The app's loops check out connections too; only the request's own task counts.
        if asyncio.current_task() is request_task:
            counted[-1] += 1

    event.listen(Pool, "checkout", checked_out)
    seen: list[tuple[str, str, int, int]] = []
    try:
        for method, path, body, who in requests:
            counted.append(0)
            r = await c.request(method, path, json=body, headers=who)
            seen.append((method, path, r.status_code, counted[-1]))
    finally:
        event.remove(Pool, "checkout", checked_out)
    return seen


# Set around the requests of `held_by_request`. The tasks a request starts inherit it; the app's loops, started before,
# do not have it.
_ASKING: ContextVar[object | None] = ContextVar("asking", default=None)


@contextmanager
def held_by_request() -> Generator[Callable[[], int]]:
    """How many connections the request holds right now, in its own task or one it started; the app's loops check out
    connections too."""
    asking = object()
    held: set[int] = set()

    def out(_conn: object, record: object, _proxy: object) -> None:
        if _ASKING.get() is asking:
            held.add(id(record))

    def back(_conn: object, record: object) -> None:
        held.discard(id(record))

    token = _ASKING.set(asking)
    event.listen(Pool, "checkout", out)
    event.listen(Pool, "checkin", back)
    try:
        yield lambda: len(held)
    finally:
        event.remove(Pool, "checkout", out)
        event.remove(Pool, "checkin", back)
        _ASKING.reset(token)
