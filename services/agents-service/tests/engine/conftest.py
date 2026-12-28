"""Shared by the engine tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, empty_engine, started
from tests.engine.answer_flows import Served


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


@pytest.fixture
async def served(database_url: str) -> AsyncIterator[Served]:
    """The app on the test database, for a test that answers a run through the routes or as the routes do."""
    engine = create_async_engine(database_url)
    settings = Settings(database_url=database_url, seed_dir=SEED)
    async with started(engine, settings, FakeGraphModels()) as (app, client):
        yield Served(engine, app.state.runtime, client)
    await engine.dispose()
