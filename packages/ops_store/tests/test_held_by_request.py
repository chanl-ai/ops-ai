"""`held_by_request` counts what the request that asks holds, in every task it started: a check that counts more is red
by chance, one that counts less never goes red."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_store import background
from ops_store.testing import held_by_request


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'held.db'}")
    yield e
    await e.dispose()


async def request(work: Callable[[], Awaitable[None]]) -> None:
    """One HTTP request to an app that does `work` before it answers."""

    async def app(_scope: Any, _receive: Any, send: Any) -> None:
        await work()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/")).status_code == 200


async def test_a_connection_counts_until_it_goes_back(engine: AsyncEngine) -> None:
    seen: list[int] = []

    async def work() -> None:
        async with engine.connect():
            async with engine.connect():
                seen.append(holds())
            seen.append(holds())
        seen.append(holds())

    with held_by_request(httpx.ASGITransport) as holds:
        await request(work)
    assert seen == [2, 1, 0]


async def test_what_a_task_of_the_request_holds_counts_in_all_of_it(engine: AsyncEngine) -> None:
    """The request asks from its own task while one it started holds a connection, and the other way round."""
    seen: dict[str, int] = {}
    taken, asked = asyncio.Event(), asyncio.Event()

    async def takes_one() -> None:
        async with engine.connect():
            taken.set()
            await asked.wait()

    async def asks(name: str) -> None:
        seen[name] = holds()

    async def work() -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(takes_one())
            await taken.wait()
            await asks("the request, of its task")
            await group.create_task(asks("a task, of the one beside it"))
            asked.set()
        async with engine.connect():
            await asyncio.create_task(asks("a task, of its request"))
        await asks("after")

    with held_by_request(httpx.ASGITransport) as holds:
        await request(work)
    assert seen == {
        "the request, of its task": 1,
        "a task, of the one beside it": 1,
        "a task, of its request": 1,
        "after": 0,
    }


async def test_a_request_sent_on_to_another_app_is_the_same_one(engine: AsyncEngine) -> None:
    seen: list[int] = []

    async def asks() -> None:
        seen.append(holds())

    async def work() -> None:
        async with engine.connect():
            await request(asks)

    with held_by_request(httpx.ASGITransport) as holds:
        await request(work)
    assert seen == [1]


async def test_nothing_beside_the_request_counts(engine: AsyncEngine) -> None:
    """Another request, a loop that ran before, and a process the request starts that outlives it."""
    seen: list[int] = []
    done = asyncio.Event()

    async def holds_one(taken: asyncio.Event) -> None:
        async with engine.connect():
            taken.set()
            await done.wait()

    other, loop, lasting = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def work() -> None:
        await background.start(holds_one(lasting), key=background.PROCESSES[0].key)
        for taken in (other, loop, lasting):
            await taken.wait()
        seen.append(holds())
        done.set()

    with held_by_request(httpx.ASGITransport) as holds:
        async with background.supervisor(), asyncio.TaskGroup() as beside:
            beside.create_task(holds_one(loop))
            beside.create_task(request(lambda: holds_one(other)))
            await request(work)
    assert seen == [0]


async def test_asked_outside_a_request_it_refuses(engine: AsyncEngine) -> None:
    """A count that belongs to nobody would read 0 and never go red."""
    with held_by_request(httpx.ASGITransport) as holds, pytest.raises(RuntimeError, match="outside a request"):
        holds()
