"""An item written right after a settings save, while the rebuild that save queued is still running."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.service import KnowledgeService

from .conftest import kb_client


async def test_a_write_during_the_rebuild_a_save_queued_is_indexed_not_refused(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rebuild = KnowledgeService.rebuild
    held = asyncio.Event()

    async def slow(self: KnowledgeService, *given: Any) -> None:
        lease = await self.take_lease(given[0].tenant_id, str(given[1].id))
        assert lease is not None
        held.set()
        await asyncio.sleep(0.5)
        await lease.release()
        await rebuild(self, *given)

    monkeypatch.setattr(KnowledgeService, "rebuild", slow)
    async with kb_client(engine, tenant) as client:
        src = (await client.post("/v1/sources", json={"type": "text", "name": "Payment pages"})).json()["data"]
        items = f"/v1/sources/{src['id']}/items"
        first = await client.post(items, json={"name": "wire-fees", "text": "A wire costs 45 dollars."})
        assert first.is_success, first.text
        steps = ["structure", "context_headers", "table_rows"]
        saved = (await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": steps}})).json()["data"]
        assert saved["rebuild"], saved
        await asyncio.wait_for(held.wait(), 10)
        written = await client.post(items, json={"name": "cut-offs", "text": "Wires close at 4 pm."})
        assert written.is_success, written.text
        assert written.json()["data"]["item"]["status"] == "indexed", written.text
