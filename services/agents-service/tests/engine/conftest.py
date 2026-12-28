"""Shared by the engine tests."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.conftest import SEED, FakeGraphModels, emptied, empty_engine, started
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


@pytest.fixture(scope="module", params=DATABASES)
def served_url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def served(served_url: str) -> AsyncIterator[Served]:
    """The app on each database, its tables empty, for a test that answers a run through the routes or as they do."""
    engine = create_async_engine(served_url)
    await emptied(engine)
    settings = Settings(database_url=served_url, seed_dir=SEED)
    async with started(engine, settings, FakeGraphModels()) as (app, client):
        yield Served(engine, app.state.runtime, client)
    await engine.dispose()
