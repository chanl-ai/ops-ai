"""Unused (no search has returned a document in 90 days, said only once counting is that old), and what restoring a
retired document brings back."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb import usage
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import kb_items, kb_usage_since
from ops_store import isolation
from ops_store.team_scope import acting_as

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_rerank_and_rewrite import base_with_pages, query


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_unused_waits_90_days_of_counting_and_a_search_clears_it(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path)) as client:
        kb_id = await base_with_pages(client)
        documents = f"/v1/knowledge-bases/{kb_id}/documents"
        await query(client, kb_id, "domestic wire")
        await usage.settled()
        old = datetime.now(UTC) - timedelta(days=200)

        async def age(*statements: sa.Update) -> None:
            with isolation.tenant_wide("test: age the rows", tenant_id=tenant):
                async with engine.begin() as c:
                    for statement in statements:
                        await c.execute(statement)

        async def unused() -> int:
            return len(data(await client.get(documents, params={"unused": "true"}))["data"])

        items = sa.update(kb_items).where(kb_items.c.tenant_id == tenant)
        await age(items.values(created_at=old, last_used_at=None))
        assert await unused() == 0, "counting started today, so nothing is unused yet"
        since = sa.update(kb_usage_since).where(kb_usage_since.c.tenant_id == tenant)
        await age(since.values(started_at=old))
        total = await unused()
        assert total > 0
        await query(client, kb_id, "domestic wire")
        await usage.settled()
        assert await unused() < total, "the documents the search returned are used"


async def test_restore_brings_back_only_the_attachments_retired_with_the_document(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path)) as client:
        kb_id = await base_with_pages(client)
        documents = f"/v1/knowledge-bases/{kb_id}/documents"
        parent, child = [d["id"] for d in data(await client.get(documents))["data"]][:2]
        with isolation.tenant_wide("test: make an attachment", tenant_id=tenant):
            async with engine.begin() as c:
                mine = (kb_items.c.tenant_id == tenant, kb_items.c.id == child)
                await c.execute(sa.update(kb_items).where(*mine).values(parent_id=parent))

        async def retired_after_the_parent_round_trip() -> set[str]:
            data(await client.put(f"/v1/items/{parent}/retired", json={}))
            data(await client.delete(f"/v1/items/{parent}/retired"))
            return {d["id"] for d in data(await client.get(documents, params={"state": "retired"}))["data"]}

        assert await retired_after_the_parent_round_trip() == set(), "an attachment retired with it comes back"
        data(await client.put(f"/v1/items/{child}/retired", json={}))
        assert await retired_after_the_parent_round_trip() == {child}, "one retired on its own stays retired"


async def test_documents_are_marked_used_in_key_order(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    """A search returns documents by rank. Marked in that order, two marks or a mark and a delete wait for each
    other."""
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path)) as client:
        kb_id = await base_with_pages(client)
        ids = [d["id"] for d in data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))["data"]]
    held: list[str] = []

    def seen(_c: object, _cursor: object, statement: str, parameters: Any, _x: object, many: bool) -> None:
        if many and statement.startswith("UPDATE kb_items SET title="):
            # Positional on both drivers: one sequence of values for each set.
            held.extend(next(str(v) for v in each if str(v) in ids) for each in parameters)

    event.listen(engine.sync_engine, "before_cursor_execute", seen)
    try:
        with acting_as(DEV_TEAM):
            await KnowledgeStore(engine).stamp_used(tenant, sorted(ids, reverse=True))
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", seen)
    assert len(ids) > 1 and held == sorted(ids), (held, ids)
