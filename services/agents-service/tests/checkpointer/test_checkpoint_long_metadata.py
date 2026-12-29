"""A chat's checkpoint with long metadata and a long state is saved, saved again and read back whole, on PostgreSQL and
SQL Server. The failure mode: SQL Server refuses the metadata's JSON text once the driver sends it as NTEXT, so the
turn's state is not kept."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from langgraph.checkpoint.base import empty_checkpoint

from ops_checkpointer import RLS_ROLE, CheckpointSaver
from ops_service_kit.settings import Settings
from ops_store.database import open_database
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield Settings().database_url
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as u:
        if u is None:
            pytest.skip(NO_SQL_SERVER)
        yield u


async def test_a_checkpoint_with_long_metadata_is_kept_whole(url: str) -> None:
    db = open_database(url)
    try:
        saver = CheckpointSaver(db, tenant_id=f"t_{uuid4().hex[:10]}", team_id="team_cards", role=RLS_ROLE)
        thread: Any = {"configurable": {"thread_id": "th_long", "checkpoint_ns": ""}}
        state: Any = {**empty_checkpoint(), "channel_values": {"messages": "Straße " * 9_000}}
        for note in ("Straße " * 500, "Überweisung " * 5_000):
            metadata: Any = {"source": "loop", "step": 1, "note": note}
            await saver.aput(thread, state, metadata, {})
            kept = await saver.aget_tuple(thread)
            assert kept is not None and kept.metadata.get("note") == note
            assert kept.checkpoint["channel_values"] == state["channel_values"]
            assert [t.checkpoint["id"] async for t in saver.alist(thread, filter={"step": 1})] == [state["id"]]
    finally:
        await db.dispose()
