"""ops_store.dialect.upsert with long values and no returned column, on each database, by failure mode: a text, a JSON
document or bytes past the length SQL Server's driver sends as a plain string refused by the database or stored
changed, when the row is new and when it is there already."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.settings import Settings
from ops_store.backends import backends
from ops_store.conformance import engine_for, sql_server_database
from ops_store.database import open_database
from ops_store.dialect import upsert
from ops_store.testing import DATABASES, NO_SQL_SERVER

meta = sa.MetaData()
kept = sa.Table(
    "store_test_upsert_long",
    meta,
    sa.Column("id", sa.String(16), primary_key=True),
    sa.Column("body", sa.Text, nullable=False),
    sa.Column("doc", sa.JSON, nullable=False),
    sa.Column("blob", sa.LargeBinary, nullable=False),
)


@pytest.fixture(params=DATABASES)
async def engine(request: pytest.FixtureRequest) -> AsyncIterator[AsyncEngine]:
    server = (os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD"))
    if request.param == "postgresql":
        (b,) = backends(Settings().database_url)
        e = await engine_for(b)
        async with e.begin() as c:
            await c.run_sync(meta.drop_all)
            await c.run_sync(meta.create_all)
        yield e
        async with e.begin() as c:
            await c.run_sync(meta.drop_all)
        await e.dispose()
        return
    # `batches`, even with none: the database then has a deployment's collation, under which the driver's NTEXT fails.
    with sql_server_database("ops_upsert_long", *server, batches=[]) as url:
        if url is None:
            pytest.skip(NO_SQL_SERVER)
        e = open_database(url)
        async with e.begin() as c:
            await c.run_sync(meta.create_all)
        yield e
        await e.dispose()


@pytest.mark.parametrize("length", [3_000, 60_000])
async def test_an_upsert_keeps_a_long_value_whole(engine: AsyncEngine, length: int) -> None:
    def row(word: str) -> dict[str, object]:
        numbers = [round(n * 0.001, 3) for n in range(length // 8)]
        return {
            "id": "long",
            "body": (word * length)[:length],
            "doc": {"note": (word * length)[:length], "vector": numbers},
            "blob": bytes(n % 256 for n in range(length)),
        }

    for word in ("Straße ", "Überweisung "):
        async with engine.begin() as c:
            await c.execute(upsert(c, kept, row(word), keys=["id"]))
        async with engine.connect() as c:
            [stored] = (await c.execute(sa.select(kept))).mappings().all()
        assert dict(stored) == row(word), f"{len(stored['body'])} characters came back"
