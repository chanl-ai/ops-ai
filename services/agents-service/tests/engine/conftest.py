"""Shared by the engine tests."""

from __future__ import annotations

import asyncio

import pytest

from tests.conftest import empty_engine


@pytest.fixture(autouse=True)
def _empty_queue(request: pytest.FixtureRequest) -> None:
    """A worker claims the oldest queued run of any tenant, including runs that other tests left, and the fakes a test
    hands it record those runs too. So each test on the test database starts from empty tables."""
    if "database_url" not in request.fixturenames:
        return
    url: str = request.getfixturevalue("database_url")

    async def empty() -> None:
        async with empty_engine(url):
            pass

    asyncio.run(empty())
