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

OWNER = "james@harborpine.example"


async def test_a_write_or_page_during_a_rebuild_is_queued_and_indexed_once_the_rebuild_ends(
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
        base = data(
            await client.post("/v1/knowledge-bases", json={"name": "Payments", "owner": "james@harborpine.example"}),
            201,
        )
        pages = f"/v1/knowledge-bases/{base['id']}/pages"
        first = data(await client.post(pages, json={"title": "Wire fees", "text": "A wire costs 45 dollars."}), 201)
        source = f"/v1/sources/{first['sourceId']}"
        steps = ["structure", "context_headers", "table_rows"]
        saved = data(await client.patch(source, json={"ingest": {"strategies": steps}}))
        try:
            await asyncio.wait_for(held.wait(), 10)
            item = {"name": "cut-offs.md", "text": "Wires close at 4 pm."}
            written = data(await client.post(f"{source}/items", json=item), 202)
            page = {"title": "Holidays", "text": "No wires leave on a bank holiday."}
            added = data(await client.post(pages, json=page), 202)
            for queued in (written, added):
                assert (queued["outcome"], queued["item"], queued["run"]["status"]) == ("queued", None, "queued"), (
                    queued
                )
        finally:
            go.set()
        for run_id in (saved["rebuild"]["id"], written["run"]["id"], added["run"]["id"]):
            run = await ended(client, run_id)
            assert run["status"] == "success", run
        found = {i["path"]: i["status"] for i in data(await client.get(f"{source}/items"))["data"]}
        assert (found.get("cut-offs.md"), found.get("holidays.md")) == ("indexed", "indexed"), found
