"""`held_by_request` counts what the code that asks holds: a check that counts more is red by chance, one that counts
less never goes red."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_store.testing import held_by_request


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'held.db'}")
    yield e
    await e.dispose()


async def test_a_connection_counts_until_it_goes_back(engine: AsyncEngine) -> None:
    with held_by_request() as holds:
        async with engine.connect():
            async with engine.connect():
                assert holds() == 2
            assert holds() == 1
        assert holds() == 0


async def test_a_task_the_request_starts_counts_what_the_request_holds(engine: AsyncEngine) -> None:
    async def asks() -> int:
        return holds()

    async def takes_one_and_asks() -> int:
        async with engine.connect():
            return holds()

    with held_by_request() as holds:
        async with engine.connect():
            assert await asyncio.gather(asks(), takes_one_and_asks()) == [1, 2]
        assert await asyncio.gather(takes_one_and_asks(), asks()) == [1, 0]


async def test_a_loop_beside_the_request_never_counts(engine: AsyncEngine) -> None:
    """Also when the loop takes the very connection the request has just given back."""
    taken, done = asyncio.Event(), asyncio.Event()

    async def loop() -> None:
        async with engine.connect():
            taken.set()
            await done.wait()

    with held_by_request() as holds:
        async with engine.connect():
            pass
        beside = asyncio.create_task(loop())
        await taken.wait()
        try:
            assert holds() == 0
        finally:
            done.set()
            await beside
