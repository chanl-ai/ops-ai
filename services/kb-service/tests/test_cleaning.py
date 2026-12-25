"""A source's cleaning, by failure mode: page furniture indexed and cited, a cleaning change that reads the page
again, and two copies of the same text in one knowledge base both answering."""

from __future__ import annotations

from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_ingest.reading import READER_VERSION, read, to_parsed_document
from ops_kb.files import KnowledgeFiles

from .conftest import intakes, kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rebuild import finished

PAGE = b"""<html><head><title>Telling us late</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/claims">Claims</a> <a href="/contact">Contact</a></nav>
<div class="cookie-banner"><p>We use cookies to remember your claim preferences.</p></div>
<main><h1>Telling us late</h1><p>You can still claim after the 30 day window if the delay did not harm our
assessment of the damage.</p></main>
<footer><p>Harbour Insurance claims line, open every day.</p></footer></body></html>"""


async def html_file(client: httpx.AsyncClient, source_id: str, name: str, body: bytes) -> None:
    stored = await intakes[client].put("t", DEV_TEAM, body, name=name, mime="text/html", actor="james")
    data(await client.post(f"/v1/sources/{source_id}/files", json={"fileIds": [stored.file_id]}))


async def source_in(client: httpx.AsyncClient, kb_ids: list[str], name: str, **settings: Any) -> dict[str, Any]:
    body = {"type": "file", "name": name, "collection": "Claims", "owner": "james@harborpine.example", "kbIds": kb_ids}
    return data(await client.post("/v1/sources", json={**body, **settings}), 201)


async def texts(client: httpx.AsyncClient, source_id: str) -> str:
    [item] = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return " ".join(c["text"] for c in data(await client.get(f"/v1/items/{item['id']}"))["detail"]["chunks"])


async def test_furniture_is_left_out_and_turning_it_back_on_reads_nothing_again(
    engine: AsyncEngine, tenant: str
) -> None:
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await source_in(client, [], "Claims pages", cleaning={"furniture": True, "mainContent": True})
        await html_file(client, src["id"], "late.html", PAGE)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        cleaned = await texts(client, src["id"])
        assert "30 day window" in cleaned
        assert "cookies" not in cleaned and "Contact" not in cleaned and "claims line" not in cleaned, cleaned
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        detail = data(await client.get(f"/v1/items/{item['id']}"))
        [page] = detail["reading"]["pages"]
        assert page["readBy"] == "text" and page["removedChars"] > 40, page
        assert detail["reading"]["readerVersion"] == READER_VERSION and detail["settingsUsed"]["current"] is True
        reads = len(readings.reads)
        saved = data(
            await client.patch(
                f"/v1/sources/{src['id']}", json={"cleaning": {"furniture": False, "mainContent": False}}
            )
        )
        await finished(client, saved["rebuild"]["id"])
        assert "cookies" in await texts(client, src["id"])
        assert len(readings.reads) == reads, "a cleaning change splits the stored reading again"


async def test_the_same_text_in_two_sources_of_a_base_answers_once(client: httpx.AsyncClient) -> None:
    kb = data(
        await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": "james@harborpine.example"}), 201
    )
    old = await source_in(client, [kb["id"]], "Help centre")
    new = await source_in(client, [kb["id"]], "Policy pages")
    await html_file(client, old["id"], "late.html", PAGE)
    data(await client.post(f"/v1/sources/{old['id']}/sync"))
    await html_file(client, new["id"], "late-notice.html", PAGE)
    data(await client.post(f"/v1/sources/{new['id']}/sync"))
    found = data(
        await client.post(
            "/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], "question": "claim after the 30 day window delay"}
        )
    )
    assert {p["itemId"] for p in found["passages"]} == {
        data(await client.get(f"/v1/sources/{new['id']}/items"))["data"][0]["id"]
    }, found
    [older] = data(await client.get(f"/v1/sources/{old['id']}/items"))["data"]
    assert older["duplicateOf"] and "same text" in older["warning"], older
    copy = {"title": "Telling us late", "sourceName": "Policy pages"}
    assert older["duplicateCopy"] == copy, older
    assert data(await client.get(f"/v1/items/{older['id']}"))["duplicateCopy"] == copy
    assert data(await client.get(f"/v1/sources/{old['id']}"))["governance"]["duplicates"] == 1


async def test_skip_keeps_a_second_copy_out_of_search(client: httpx.AsyncClient) -> None:
    kb = data(
        await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": "james@harborpine.example"}), 201
    )
    old = await source_in(client, [kb["id"]], "Help centre")
    new = await source_in(client, [kb["id"]], "Policy pages", cleaning={"duplicates": "skip"})
    await html_file(client, old["id"], "late.html", PAGE)
    data(await client.post(f"/v1/sources/{old['id']}/sync"))
    await html_file(client, new["id"], "late-notice.html", PAGE)
    data(await client.post(f"/v1/sources/{new['id']}/sync"))
    [skipped] = data(await client.get(f"/v1/sources/{new['id']}/items"))["data"]
    assert skipped["status"] == "skipped" and "already in Telling us late" in skipped["warning"], skipped
    [kept] = data(await client.get(f"/v1/sources/{old['id']}/items"))["data"]
    assert kept["status"] == "indexed" and "duplicateOf" not in kept


MENU_ONLY = b"""<html><head><title>Claims menu</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/claims">Claims</a> <a href="/contact">Contact</a></nav>
<div class="cookie-banner"><p>We use cookies to remember your claim preferences.</p></div>
<footer><p>Harbour Insurance claims line, open every day.</p></footer></body></html>"""


async def test_a_page_cleaning_emptied_says_cleaning_removed_its_text_and_how_much(client: httpx.AsyncClient) -> None:
    """A page that is only a menu, a cookie banner and a footer has text, and cleaning removed all of it: told only
    that it has no text, a person looks for a fault in the file and never finds the setting that emptied it."""
    src = await source_in(client, [], "Claims pages", cleaning={"furniture": True, "mainContent": True})
    await html_file(client, src["id"], "menu.html", MENU_ONLY)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    reading = read(MENU_ONLY, filename="menu.html", mime_type="text/html")
    removed = to_parsed_document(reading, furniture=True, main_content=True).removed_chars
    assert removed > 40, "the page has text for cleaning to remove"
    assert item["status"] == "failed", item
    said = item["error"]
    assert said != "The document has no text to index.", said
    assert "clean" in said.lower() and str(removed) in said, said
    assert data(await client.get(f"/v1/items/{item['id']}"))["error"] == said


SIGN_UP_PAGE = b"""<html><head><title>Storm damage</title></head><body>
<main><h1>Storm damage</h1>
<p>Storm damage to a roof is covered when the wind reached 90 kilometres an hour.</p>
<p>Subscribe to our newsletter</p>
<p>Copyright 2026 Harbour Insurance</p></main></body></html>"""


async def test_turning_page_furniture_off_keeps_the_boilerplate_lines_of_a_source_whose_steps_clean(
    client: httpx.AsyncClient,
) -> None:
    """A source whose steps include cleaning, as a website's do, went on dropping sign-up and copyright lines after
    "Remove page furniture" was turned off: the switch said the whole page was indexed and part of it was not."""
    src = await source_in(
        client,
        [],
        "Claims pages",
        ingest={"strategies": ["clean", "structure", "context_headers"]},
        cleaning={"furniture": True, "mainContent": True},
    )
    await html_file(client, src["id"], "storm.html", SIGN_UP_PAGE)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    cleaned = await texts(client, src["id"])
    assert "90 kilometres an hour" in cleaned
    assert "Subscribe to our newsletter" not in cleaned and "Copyright 2026" not in cleaned, cleaned
    saved = data(
        await client.patch(f"/v1/sources/{src['id']}", json={"cleaning": {"furniture": False, "mainContent": False}})
    )
    await finished(client, saved["rebuild"]["id"])
    whole = await texts(client, src["id"])
    assert "Subscribe to our newsletter" in whole and "Copyright 2026 Harbour Insurance" in whole, whole


BOOKING_PAGE = b"""<html><head><title>Booking a visit</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/clinics">Clinics</a> <a href="/careers">Careers</a></nav>
<div class="cookie-banner"><p>We use cookies to remember your clinic.</p></div>
<main><h1>Booking a visit</h1><p>A first appointment lasts forty minutes and is booked two days ahead.</p></main>
<aside class="advert"><p>Flu vaccines are half price this month.</p></aside>
<footer><p>Northgate Clinics, registered in Leeds.</p></footer></body></html>"""
BOOKING_FURNITURE = ("Careers", "cookies", "Flu vaccines", "registered in Leeds")


async def test_the_cleaning_the_add_form_offers_for_files_keeps_page_furniture_out_of_the_index(
    client: httpx.AsyncClient,
) -> None:
    """The add form starts a new source with what each kind offers. Files, pushed items and typed text were offered
    no cleaning, so an uploaded web page was indexed with its menu, cookie banner, advert and footer."""
    offered = {k["type"]: k["defaults"]["cleaning"] for k in data(await client.get("/v1/knowledge/source-kinds"))}
    src = await source_in(client, [], "Clinic pages", cleaning=offered["file"])
    await html_file(client, src["id"], "booking.html", BOOKING_PAGE)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    indexed = await texts(client, src["id"])
    assert "forty minutes" in indexed, indexed
    assert [words for words in BOOKING_FURNITURE if words in indexed] == [], indexed
    for kind in ("push", "text"):
        assert (offered[kind]["furniture"], offered[kind]["mainContent"]) == (True, True), (kind, offered[kind])
    assert offered["file"]["siteRepeats"] is False, "one uploaded file is no site to compare pages across"
