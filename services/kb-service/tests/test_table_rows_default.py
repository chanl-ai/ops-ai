"""Table rows as the default split of a file source, by failure mode: items built before they recorded their settings
that are never rebuilt once the default gains `table_rows`, a base that saved the old default pinning new sources to it,
and the switch back to the old split."""

from __future__ import annotations

from pathlib import Path
from tempfile import mkdtemp

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.store.knowledge import kb_items, kb_sources
from ops_store import isolation

from .conftest import kb_client
from .pdfs import HARDSHIP
from .test_bases_and_sources import data
from .test_sync import file_source, upload
from .test_sync_settings import base

SWITCH = "OPS_KB_TABLE_ROWS_DEFAULT"
LEGACY = ["structure", "context_headers"]
WITH_ROWS = ["structure", "context_headers", "table_rows"]


async def _as_first_built(engine: AsyncEngine, tenant: str, source_id: str) -> None:
    """The source and its item as they were before settings were saved and items recorded what they were built with."""
    with isolation.tenant_wide("test: a source and item from before settings were saved", tenant_id=tenant):
        async with engine.begin() as c:
            await c.execute(
                sa.update(kb_sources)
                .where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
                .values(settings=None)
            )
            await c.execute(
                sa.update(kb_items)
                .where(kb_items.c.tenant_id == tenant, kb_items.c.source_id == source_id)
                .values(indexed_with=None)
            )


async def test_items_with_no_recorded_settings_are_rebuilt_once_the_default_gains_table_rows(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such an item was split with the defaults of its day; read against today's it looks up to date and never
    rebuilds, so its tables stay in one piece."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as before:
        src = await file_source(before)
        await upload(before, src["id"], "hardship.pdf", HARDSHIP)
        data(await before.post(f"/v1/sources/{src['id']}/sync"))
        await _as_first_built(engine, tenant, src["id"])
        assert data(await before.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False
    monkeypatch.delenv(SWITCH)
    async with kb_client(engine, tenant, files=intake) as after:
        assert data(await after.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is True
        data(await after.post(f"/v1/sources/{src['id']}/sync"))
        assert data(await after.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False


async def test_a_base_that_saved_the_old_default_does_not_pin_new_sources_to_it(client: httpx.AsyncClient) -> None:
    """Every base saved the default steps with its settings, so each one held the old list; read as a choice, it would
    keep every new source of an existing base off table rows."""
    kb_id = await base(client, "Fee schedules", sourceDefaults={"strategies": LEGACY})
    shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Fee sheets", "kbIds": [kb_id]}), 201)
    assert shown["sourceDefaults"]["strategies"] == WITH_ROWS
    assert src["ingest"]["strategies"] == [*WITH_ROWS, "card"]


async def test_switching_the_default_off_gives_a_new_source_the_old_split(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way back if row pieces answer worse in production: a setting, with no code change."""
    steps: dict[str, list[str]] = {}
    for flag in ("true", "false"):
        monkeypatch.setenv(SWITCH, flag)
        async with kb_client(engine, tenant) as client:
            made = data(await client.post("/v1/sources", json={"type": "push", "name": f"Fees {flag}"}), 201)
            steps[flag] = made["ingest"]["strategies"]
    assert steps == {"true": [*WITH_ROWS, "card"], "false": [*LEGACY, "card"]}
