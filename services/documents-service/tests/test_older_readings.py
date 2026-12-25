"""Readings kept from before the reader changed how it reads a web page, by failure mode: the old marks cleaning a
page's text away in a new place the file is added to; a document showing no text until it is read again, while it
is being read again, or after that reading failed; and a caller that looks first taking the older reading for
today's."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import readings as readings_module
from ops_documents.readings import Readings, settings_of
from ops_documents.store import ReadingsStore
from ops_documents.store.readings import ReadingRow
from ops_ingest.reading import FileFacts, Page, Reading, read, to_parsed_document
from ops_store import isolation

from .conftest import OPS, Make, Service
from .test_extractions import Floor, Models

# The version web pages, Markdown and text were stored under before their reading changed.
BEFORE = "reading-7"
# Three paragraphs of rates in the body and one short article of news beside them.
RATES = b"""<html><head><title>Savings rates</title></head><body>
<h1>Savings rates</h1>
<p>The easy access account pays 3.1 percent a year on any balance.</p>
<p>The one year fixed account pays 4.4 percent a year on balances over 1,000 dollars.</p>
<p>Interest is paid on the last working day of each month.</p>
<article><h2>News</h2><p>The Quay Street branch reopens in March.</p></article>
</body></html>"""


async def read_before(s: Service, engine: AsyncEngine, file_id: str) -> None:
    """The page's reading as the older reader kept it: the short article marked as the page's main content, so
    cleaning to the main content keeps the news and drops the rates."""
    made = read(RATES, filename="rates.html", mime_type="text/html", settings=settings_of("auto"))
    pages = [p.model_dump(mode="json", by_alias=True) for p in made.pages]
    for block in pages[0]["blocks"]:
        block["main"] = "News" in block["text"] or "Quay Street" in block["text"]
    info = await s.files.client(service="documents").get(s.tenant, "team_ops", file_id)
    with isolation.scope(s.tenant, "team_ops"):
        store, now = ReadingsStore(engine), datetime.now(UTC)
        await store.link(file_id, "team_ops", info.digest, now)
        await store.put_done(
            info.digest, BEFORE, "auto:eng", facts=made.facts.model_dump(mode="json", by_alias=True), pages=pages,
            file_id=file_id, team="team_ops", actor="x", duration_ms=1, at=now,
        )  # fmt: skip


def cleaned(reading: dict[str, Any]) -> str:
    """The reading's text as a source with page cleaning on indexes it."""
    made = Reading(
        settings=settings_of("auto"),
        facts=FileFacts.model_validate(reading["facts"]),
        pages=[Page.model_validate(p) for p in reading["pages"]],
    )
    return to_parsed_document(made, furniture=True, main_content=True).model_dump_json()


async def test_a_page_read_by_the_older_reader_is_read_again_when_its_reading_is_asked_for(
    make: Make, engine: AsyncEngine
) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(RATES, name="rates.html", mime="text/html")
        await read_before(s, engine, fid)
        asked = await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
    body = asked.json()["data"]
    assert asked.status_code == 200 and body["status"] == "done", asked.text
    assert body["readerVersion"] != BEFORE, "the reading kept by the older reader was served"
    assert "4.4 percent" in cleaned(body) and "3.1 percent" in cleaned(body), cleaned(body)


async def test_a_document_shows_its_older_reading_until_it_is_read_again(make: Make, engine: AsyncEngine) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(RATES, name="rates.html", mime="text/html")
        await read_before(s, engine, fid)
        shown = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
        after = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert shown["status"] == "done" and shown["readerVersion"] == BEFORE, shown
    assert "4.4 percent" in shown["pages"][0]["text"], shown
    assert after["status"] == "done" and after["readerVersion"] != BEFORE, after


async def test_an_older_reading_says_the_file_has_not_been_read_again(make: Make, engine: AsyncEngine) -> None:
    """A caller that looks before it asks is told the reading it sees is an older reader's, so it asks."""
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(RATES, name="rates.html", mime="text/html")
        await read_before(s, engine, fid)
        shown = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
        after = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert shown["readerVersion"] == BEFORE and shown.get("readAgain") == {"status": "none"}, shown
    assert "readAgain" not in after, after


async def test_a_document_shows_its_older_reading_while_it_is_read_again(
    make: Make, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page too large to read inside the request waits in the queue: the view keeps the older text and says the
    new reading is waiting, and shows the new one once it is done."""
    s = make(Models(), Floor())
    waiting: list[ReadingRow] = []

    async def held(self: Readings, row: ReadingRow) -> None:
        del self
        waiting.append(row)

    monkeypatch.setattr(readings_module, "SYNC_BYTES", 10)
    async with s.client as c:
        fid = await s.stored(RATES, name="rates.html", mime="text/html")
        await read_before(s, engine, fid)
        with monkeypatch.context() as queue:
            queue.setattr(Readings, "_later", held)
            asked = await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
            shown = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        readings = s.extractor.readings
        assert readings is not None and len(waiting) == 1, waiting
        await readings.resume()
        await readings.drain()
        after = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert asked.status_code == 202 and asked.json()["data"]["status"] == "queued", asked.text
    assert shown["status"] == "done" and shown["readerVersion"] == BEFORE, shown
    assert "4.4 percent" in shown["pages"][0]["text"] and shown["readAgain"] == {"status": "queued"}, shown
    assert after["status"] == "done" and after["readerVersion"] != BEFORE and "readAgain" not in after, after


async def test_a_document_keeps_its_older_reading_when_reading_it_again_fails(make: Make, engine: AsyncEngine) -> None:
    """The reader of today refuses the file. The view keeps the text the older reader found and says why the new
    reading failed; the caller that asked is told the failure."""
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(bytes(range(256)) * 20, name="rates.html", mime="text/html")
        await read_before(s, engine, fid)
        asked = (await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)).json()["data"]
        shown = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert asked["status"] == "failed" and asked["error"]["code"] == "unreadable_file", asked
    assert shown["status"] == "done" and "4.4 percent" in shown["pages"][0]["text"], shown
    again = shown["readAgain"]
    assert again["status"] == "failed" and again["error"]["code"] == "unreadable_file", shown
