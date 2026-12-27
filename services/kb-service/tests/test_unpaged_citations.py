"""An item with no pages, by failure mode: search and query name a page for it, so a person is sent to a page that does
not exist. documents-service is the edge: its reading says nothing of paging and counts no pages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_readings import base_with

HTML = (
    b"<html><head><title>Wire holds</title></head><body><main><h1>Wire holds</h1>"
    b"<p>A domestic wire over the limit is held for review.</p></main></body></html>"
)


class NoPageCount(LocalReadings):
    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        answer = await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)
        facts = {k: v for k, v in answer.get("facts", {}).items() if k != "paged"} | {"pageCount": 0}
        return {**answer, "facts": facts}


async def test_an_item_with_no_pages_is_cited_without_a_page(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=NoPageCount(intake)) as client:
        src, kb = await base_with(client)
        stored = await intake.put("t", DEV_TEAM, HTML, name="holds.html", mime="text/html", actor="james")
        data(await client.post(f"/v1/sources/{src['id']}/files", json={"fileIds": [stored.file_id]}))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        asked = {"question": "domestic wire limit held"}
        searched = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], **asked}))
        queried = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/query", json=asked))
    shown = [*searched["passages"], *queried["passages"], *queried["citations"]]
    assert searched["passages"] and queried["citations"], (searched, queried)
    paged = [(s.get("page"), s.get("location")) for s in shown if s.get("page") or "p." in str(s.get("location"))]
    assert not paged, paged
