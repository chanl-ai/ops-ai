"""Text with no page to cite, by failure mode: search and query name a page for an item with no pages, so a person is
sent to a page that does not exist; and they name the page before it for a part of a Word file that is on none of its
drawn pages. documents-service is the edge: its reading says nothing of paging and counts no pages, or says which
blocks it could not place."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_ingest.reading.models import Block, FileFacts, Page, page_text
from ops_kb.files import KnowledgeFiles

from .conftest import kb_client, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_readings import base_with
from .test_retrieval import ask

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
        await sync_run(client, src["id"])
        asked = {"question": "domestic wire limit held"}
        searched = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], **asked}))
        queried = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/query", json=asked))
    shown = [*searched["passages"], *queried["passages"], *queried["citations"]]
    assert searched["passages"] and queried["citations"], (searched, queried)
    paged = [(s.get("page"), s.get("location")) for s in shown if s.get("page") or "p." in str(s.get("location"))]
    assert not paged, paged


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# A Word file's sections: heading, text, and the page both are drawn on, None for one drawn on no page.
SECTIONS: tuple[tuple[str, str, int | None], ...] = (
    ("Refunds", "Refunds post within two business days.", 1),
    ("Side note", "Courier parcels need a signature from the branch supervisor.", None),
    ("Disputes", "A dispute pauses the monthly interest charge.", 2),
)


def word_file() -> bytes:
    doc = Document()
    for heading, text, _ in SECTIONS:
        doc.add_heading(heading, 1)
        doc.add_paragraph(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


class DrawnWord(LocalReadings):
    """documents-service with its converter on: the file's blocks laid on its two drawn pages, one it could not place
    kept after the block before it, marked and with no box."""

    async def _made(self, tenant: str, team: str, file_id: str, *, ocr: str) -> dict[str, Any]:
        answer = await super()._made(tenant, team, file_id, ocr=ocr)
        drawn_on = {words: page for heading, text, page in SECTIONS for words in (heading, text)}
        laid: dict[int, list[Block]] = {1: [], 2: []}
        at = unplaced = 0
        for block in (Block.model_validate(b) for p in answer["pages"] for b in p["blocks"]):
            page = drawn_on[block.text]
            at, unplaced = page or at, unplaced + (page is None)
            place = {"box": None if page is None else [0.0, 0.0, 1.0, 1.0], "unplaced": page is None}
            order = len(laid[at])
            laid[at].append(block.model_copy(update={**place, "id": f"p{at}.b{order}", "order": order}))
        pages = [Page(number=n, source="text", text=page_text(on), blocks=on) for n, on in laid.items()]
        facts = FileFacts.model_validate({**answer["facts"], "paged": True, "pageCount": len(pages)})
        facts = facts.model_copy(update={"unplaced_blocks": unplaced})
        answer["facts"] = facts.model_dump(mode="json", by_alias=True)
        answer["pages"] = [p.model_dump(mode="json", by_alias=True) for p in pages]
        return answer


@pytest.mark.usefixtures("sections_apart")
async def test_a_part_of_a_word_file_on_no_drawn_page_is_cited_without_a_page(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A passage drawn on no page was cited at the page of the text before it. It is cited by its section alone, still
    shown where it is read, and the passages around it keep their pages."""
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=DrawnWord(intake)) as client:
        src, kb = await base_with(client)
        stored = await intake.put("t", DEV_TEAM, word_file(), name="branch.docx", mime=DOCX, actor="james")
        data(await client.post(f"/v1/sources/{src['id']}/files", json={"fileIds": [stored.file_id]}))
        await sync_run(client, src["id"])
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        assert item["status"] == "indexed", item
        hits: list[tuple[Any, ...]] = []
        cited: list[tuple[Any, ...]] = []
        for _, text, _ in SECTIONS:
            asked = {"kbIds": [kb["id"]], "question": text}
            hit = data(await client.post("/v1/knowledge-bases/search", json=asked))["passages"][0]
            hits.append((text in hit["text"], hit.get("page"), hit["location"]))
            citation = (await ask(client, kb["id"], text))["citations"][0]
            cited.append((text in citation["snippet"], citation.get("page")))
        shown = [data(await client.get(f"/v1/items/{item['id']}/text", params={"page": n})) for n in (1, 2)]
    assert hits == [(True, 1, "p. 1, Refunds"), (True, None, "Side note"), (True, 2, "p. 2, Disputes")], hits
    assert cited == [(True, 1), (True, None), (True, 2)], cited
    on = [[(b["text"], b["page"]) for s in page["sections"] for b in s["blocks"]] for page in shown]
    refunds, side_note, disputes = ((text, page) for _, text, page in SECTIONS)
    assert on == [[refunds, side_note], [disputes]], on
    headed = [[(s["headingPath"][-1], s.get("page")) for s in page["sections"]] for page in shown]
    assert headed == [[("Refunds", 1), ("Side note", None)], [("Disputes", 2)]], headed
