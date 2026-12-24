"""An item written while the rebuild a settings save queued holds its source."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.service import KnowledgeService

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_durable_jobs import ended


async def test_a_write_during_a_rebuild_is_queued_and_indexed_once_the_rebuild_ends(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rebuild = KnowledgeService._rebuild_items  # pyright: ignore[reportPrivateUsage]
    held, go = asyncio.Event(), asyncio.Event()

    async def hold(self: KnowledgeService, *given: Any) -> None:
        held.set()
        await go.wait()
        await rebuild(self, *given)

    monkeypatch.setattr(KnowledgeService, "_rebuild_items", hold)
    async with kb_client(engine, tenant) as client:
        src = data(await client.post("/v1/sources", json={"type": "text", "name": "Payment pages"}), 201)
        items = f"/v1/sources/{src['id']}/items"
        data(await client.post(items, json={"name": "wire-fees", "text": "A wire costs 45 dollars."}))
        steps = ["structure", "context_headers", "table_rows"]
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": steps}}))
        try:
            await asyncio.wait_for(held.wait(), 10)
            written = data(await client.post(items, json={"name": "cut-offs.md", "text": "Wires close at 4 pm."}), 202)
            assert (written["outcome"], written["item"], written["run"]["status"]) == ("queued", None, "queued"), (
                written
            )
        finally:
            go.set()
        for run_id in (saved["rebuild"]["id"], written["run"]["id"]):
            run = await ended(client, run_id)
            assert run["status"] == "success", run
        found = {i["path"]: i["status"] for i in data(await client.get(items))["data"]}
        assert found["cut-offs.md"] == "indexed", found
