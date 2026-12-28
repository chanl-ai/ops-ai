"""A source's cleaning, by failure mode: page furniture indexed and cited, a cleaning change that reads the page
again, two copies of the same text in one knowledge base both answering, and the copy that stays never answering
again."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_ingest.reading import read, to_parsed_document, version_of
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_store import isolation

from .conftest import intakes, kb_client, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rebuild import finished
from .vectors_fake import ConceptEmbedder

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
        await sync_run(client, src["id"])
        cleaned = await texts(client, src["id"])
        assert "30 day window" in cleaned
        assert "cookies" not in cleaned and "Contact" not in cleaned and "claims line" not in cleaned, cleaned
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        detail = data(await client.get(f"/v1/items/{item['id']}"))
        [page] = detail["reading"]["pages"]
        assert page["readBy"] == "text" and page["removedChars"] > 40, page
        assert (
            detail["reading"]["readerVersion"] == version_of("text/html") and detail["settingsUsed"]["current"] is True
        )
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
    await sync_run(client, old["id"])
    await html_file(client, new["id"], "late-notice.html", PAGE)
    await sync_run(client, new["id"])
    question = "claim after the 30 day window delay"
    found = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], "question": question}))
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
    await sync_run(client, old["id"])
    await html_file(client, new["id"], "late-notice.html", PAGE)
    run = await sync_run(client, new["id"])
    assert (run["counts"]["upserted"], run["counts"]["skipped"]) == (0, 1), run["counts"]
    [skipped] = data(await client.get(f"/v1/sources/{new['id']}/items"))["data"]
    assert skipped["status"] == "skipped" and "already in Telling us late" in skipped["warning"], skipped
    [kept] = data(await client.get(f"/v1/sources/{old['id']}/items"))["data"]
    assert kept["status"] == "indexed" and "duplicateOf" not in kept


async def test_a_document_a_rebuild_leaves_out_as_a_copy_is_counted_skipped_not_failed(
    client: httpx.AsyncClient,
) -> None:
    """The first source skips copies, and its page was indexed before the second source held the same one. A new split
    builds it again and leaves it out for the other: the run counts one skipped, says why and fails nothing."""
    kb = await base_of(client)
    first = await source_in(client, [kb], "Help centre", cleaning={"duplicates": "skip"})
    second = await source_in(client, [kb], "Policy pages")
    for source_id in (first["id"], second["id"]):
        await html_file(client, source_id, "late.html", PAGE)
        await sync_run(client, source_id)
    body = {"ingest": {"strategies": ["fixed"], "size": 150}}
    saved = data(await client.patch(f"/v1/sources/{first['id']}", json=body))
    run = await finished(client, saved["rebuild"]["id"])
    [item] = data(await client.get(f"/v1/sources/{first['id']}/items"))["data"]
    seen = (item["status"], run["status"], run["counts"]["skipped"], run["counts"]["failed"], run["errors"])
    assert seen == ("skipped", "success", 1, 0, []), (seen, run["log"])
    assert any("the same text is already in" in line for line in run["log"]), run["log"]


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


QUESTION = "claim after the 30 day window delay"
OTHER_PAGE = b"""<html><head><title>Paying monthly</title></head><body><main><h1>Paying monthly</h1>
<p>Direct debit is collected on the first working day of each month.</p></main></body></html>"""
LEFT_OUT = "Left out of search"


@pytest.fixture
async def both_lanes(engine: AsyncEngine, tenant: str, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    files = KnowledgeFiles(tmp_path)
    async with kb_client(
        engine, tenant, files=files, readings=LocalReadings(files), embedder=ConceptEmbedder()
    ) as client:
        yield client


async def base_of(client: httpx.AsyncClient, name: str = "Claims") -> str:
    body = {"name": name, "owner": "james@harborpine.example"}
    return data(await client.post("/v1/knowledge-bases", json=body), 201)["id"]


async def synced(client: httpx.AsyncClient, source_id: str, name: str, body: bytes = PAGE) -> None:
    await html_file(client, source_id, name, body)
    data(await client.post(f"/v1/sources/{source_id}/sync"))


async def two_copies(client: httpx.AsyncClient, *kb_ids: str) -> tuple[str, str]:
    """The same page in an older and a newer source, both read by `kb_ids`."""
    old = await source_in(client, [*kb_ids], "Help centre")
    new = await source_in(client, [*kb_ids], "Policy pages")
    await synced(client, old["id"], "late.html")
    await synced(client, new["id"], "late-notice.html")
    return old["id"], new["id"]


async def items_of(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    return data(await client.get(f"/v1/sources/{source_id}/items"))["data"]


def lanes_of(engine: AsyncEngine) -> tuple[str, ...]:
    """SQL Server has no table for the meaning lane's vectors."""
    return ("keyword",) if engine.dialect.name == "mssql" else ("keyword", "meaning")


async def found(engine: AsyncEngine, client: httpx.AsyncClient, kb_id: str) -> dict[str, list[dict[str, Any]]]:
    """The passages about the page from each lane on its own, so that one lane never covers for the other."""
    out: dict[str, list[dict[str, Any]]] = {}
    for lane in lanes_of(engine):
        data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"retrieval": {"searchMode": lane}}))
        reply = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": QUESTION}))
        # A lane with nothing left to score says `no_candidates`; any other skip means it was never tried.
        skipped = [s["reason"] for s in reply["lanes"]["skipped"]]
        assert reply["lanes"]["ran"] == [lane] or skipped == ["no_candidates"], reply["lanes"]
        out[lane] = [p for p in reply["passages"] if "30 day window" in p["text"]]
    return out


def counts(passages: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    return {lane: len(found_) for lane, found_ in passages.items()}


def once(engine: AsyncEngine) -> dict[str, int]:
    return dict.fromkeys(lanes_of(engine), 1)


@pytest.mark.parametrize(
    "step",
    [
        "delete_newer_document",
        "replace_newer_document",
        "delete_newer_source",
        "detach_newer_source",
        "same_piece_size_newer_then_older",
        "full_sync_older_source",
        "delete_newest_of_three_copies",
    ],
)
async def test_the_copy_that_stays_is_found_once_and_is_not_said_to_be_left_out(
    both_lanes: httpx.AsyncClient, engine: AsyncEngine, step: str
) -> None:
    client = both_lanes
    kb = await base_of(client)
    old, new = await two_copies(client, kb)
    assert counts(await found(engine, client, kb)) == once(engine), "before the step the pair answers once"
    [newer] = await items_of(client, new)
    holding = [old]
    if step == "delete_newer_document":
        assert (await client.delete(f"/v1/items/{newer['id']}")).status_code == 204
    elif step == "replace_newer_document":
        # Files keeps one copy of equal bytes under its first name, so a replacement goes under the item's own path.
        await synced(client, new, newer["path"], OTHER_PAGE)
        assert [i["version"] for i in await items_of(client, new)] == ["v2"]
    elif step == "delete_newer_source":
        assert (await client.delete(f"/v1/sources/{new}")).status_code == 204
    elif step == "detach_newer_source":
        data(await client.delete(f"/v1/knowledge-bases/{kb}/sources/{new}"))
    elif step == "same_piece_size_newer_then_older":
        for source_id in (new, old):
            body = {"ingest": {"strategies": ["fixed"], "size": 150}}
            saved = data(await client.patch(f"/v1/sources/{source_id}", json=body))
            assert (await finished(client, saved["rebuild"]["id"]))["status"] == "success"
        holding = [old, new]
    elif step == "full_sync_older_source":
        data(await client.post(f"/v1/sources/{old}/sync", json={"full": True}))
        holding = [old, new]
    else:
        newest = (await source_in(client, [kb], "Branch pages"))["id"]
        await synced(client, newest, "late-copy.html")
        [item] = await items_of(client, newest)
        assert (await client.delete(f"/v1/items/{item['id']}")).status_code == 204
        holding = [old, new]
    after = await found(engine, client, kb)
    warnings = {i["id"]: i.get("warning", "") for source_id in holding for i in await items_of(client, source_id)}
    said_left_out = [p["itemId"] for lane in after.values() for p in lane if warnings[p["itemId"]].startswith(LEFT_OUT)]
    assert (counts(after), said_left_out) == (once(engine), []), warnings


async def test_a_live_pair_of_copies_still_answers_once_after_both_sources_sync_again(
    both_lanes: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    client = both_lanes
    kb = await base_of(client)
    old, new = await two_copies(client, kb)
    for source_id in (old, new, old):
        data(await client.post(f"/v1/sources/{source_id}/sync"))
    assert counts(await found(engine, client, kb)) == once(engine)


async def test_a_base_that_reads_only_one_of_two_copies_finds_its_text(
    both_lanes: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    client = both_lanes
    shared, only_old, only_new = [await base_of(client, n) for n in ("Claims", "Branch", "Phone")]
    old = await source_in(client, [shared, only_old], "Help centre")
    new = await source_in(client, [shared, only_new], "Policy pages")
    await synced(client, old["id"], "late.html")
    await synced(client, new["id"], "late-notice.html")
    seen = {name: counts(await found(engine, client, kb)) for name, kb in
            (("both", shared), ("older only", only_old), ("newer only", only_new))}  # fmt: skip
    assert seen == dict.fromkeys(("both", "older only", "newer only"), once(engine))


@pytest.mark.parametrize("left", ["by_a_deleted_copy", "by_a_copy_with_new_text", "by_two_copies_on_each_other"])
async def test_a_document_hidden_earlier_is_found_again_after_a_plain_sync(
    both_lanes: httpx.AsyncClient, engine: AsyncEngine, tenant: str, left: str
) -> None:
    client = both_lanes
    kb = await base_of(client)
    old = (await source_in(client, [kb], "Help centre"))["id"]
    await synced(client, old, "late.html")
    [item] = await items_of(client, old)
    marks = {item["id"]: "itm_deleted_before"}
    sources = [old]
    if left != "by_a_deleted_copy":
        new = (await source_in(client, [kb], "Policy pages"))["id"]
        await synced(client, new, "late-notice.html", OTHER_PAGE if left == "by_a_copy_with_new_text" else PAGE)
        [other] = await items_of(client, new)
        marks = {item["id"]: other["id"]}
        sources.append(new)
        if left == "by_two_copies_on_each_other":
            marks[other["id"]] = item["id"]
    # Written through the store: these are rows an earlier release left behind, and no request is meant to make them.
    with isolation.tenant_wide("test: rows as an earlier release left them", tenant_id=tenant):
        for item_id, copy_id in marks.items():
            await KnowledgeStore(engine).update_item(
                tenant, item_id, {"duplicate_of": copy_id, "warning": f"{LEFT_OUT}: a copy has the same text."}
            )
    for source_id in sources:
        data(await client.post(f"/v1/sources/{source_id}/sync"))
    assert counts(await found(engine, client, kb)) == once(engine)
