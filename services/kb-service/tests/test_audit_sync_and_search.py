"""Adding, syncing and searching, by failure mode: two files of one name in different folders replacing each other and
both counted as added; a duplicate in one base taking the text out of a base that never held the other copy; a long
document's best passage cut before the reranker sees it; an uploaded web page indexed with its menus and footer; and a
"modified after" rule that every file passes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles

from .conftest import intakes, kb_client
from .pdfs import HARDSHIP, RATES, policy_pdf
from .test_bases_and_sources import data
from .test_cleaning import html_file, source_in, texts
from .test_rerank_and_rewrite import FakeQuery, query
from .test_sync import file_source, upload

OWNER = "james@harborpine.example"
NEW_RATES = policy_pdf("Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is 5.19 percent.")])

CLINIC = b"""<html><head><title>Booking a visit</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/clinics">Clinics</a> <a href="/careers">Careers</a></nav>
<div class="cookie-banner"><p>We use cookies to remember your clinic.</p></div>
<main><h1>Booking a visit</h1><p>A first appointment lasts forty minutes and is booked two days ahead.</p></main>
<aside class="advert"><p>Flu vaccines are half price this month.</p></aside>
<footer><p>Northgate Clinics, registered in Leeds.</p></footer></body></html>"""

DEPOT = b"""<html><head><title>Depot opening</title></head><body>
<main><h1>Depot opening</h1><p>The Rotterdam depot takes pallets from six in the morning until ten at night.</p></main>
</body></html>"""


async def _file(client: httpx.AsyncClient, name: str, body: bytes) -> str:
    stored = await intakes[client].put("t", DEV_TEAM, body, name=name, mime="application/pdf", actor="james")
    return stored.file_id


async def _base(client: httpx.AsyncClient, name: str, **more: Any) -> dict[str, Any]:
    return data(await client.post("/v1/knowledge-bases", json={"name": name, "owner": OWNER, **more}), 201)


async def test_files_of_one_name_in_two_folders_are_two_documents_and_a_replacement_is_said(
    client: httpx.AsyncClient,
) -> None:
    """A folder added whole: its files keep the folder in their name, so `east/fees.pdf` and `west/fees.pdf` are two
    documents. A file sent later under a full name the base already holds takes that document's place, and the answer
    says replaced for it."""
    kb = await _base(client, "Branch fees")
    both = [await _file(client, "east/fees.pdf", RATES), await _file(client, "west/fees.pdf", HARDSHIP)]
    first = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/documents", json={"fileIds": both}))
    newer = await _file(client, "east/fees.pdf", NEW_RATES)
    second = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/documents", json={"fileIds": [newer]}))
    items = data(await client.get(f"/v1/sources/{first['sourceId']}/items"))["data"]
    seen = (
        sorted(i["path"] for i in items),
        [f.get("replaced") for f in first["files"]],
        [f.get("replaced") for f in second["files"]],
    )
    assert seen == (["east/fees.pdf", "west/fees.pdf"], [False, False], [True]), (
        f"the documents' names, then whether each file of the first and of the second add replaced one: {seen}"
    )


async def test_a_duplicate_in_one_base_leaves_the_text_in_a_base_that_reads_only_the_other_copy(
    client: httpx.AsyncClient,
) -> None:
    """Two sources hold the same page. One base reads both, so it answers from one copy; a second base reads only the
    older source and still answers from it."""
    both, alone = await _base(client, "Logistics"), await _base(client, "Depot desk")
    old = await source_in(client, [both["id"], alone["id"]], "Depot pages")
    new = await source_in(client, [both["id"]], "Carrier handbook")
    for src in (old, new):
        await html_file(client, src["id"], "depot.html", DEPOT)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
    found: dict[str, int] = {}
    for kb in (both, alone):
        body = {"kbIds": [kb["id"]], "question": "when does the Rotterdam depot take pallets"}
        found[kb["name"]] = len(data(await client.post("/v1/knowledge-bases/search", json=body))["passages"])
    assert found == {"Logistics": 1, "Depot desk": 1}, f"passages each base answers with: {found}"


@pytest.mark.usefixtures("sections_apart")
async def test_a_long_documents_best_passage_reaches_the_reranker(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """One page whose every section matches the question's words, the answering one the weakest match: the reranker
    is shown it and puts it first."""
    sections = [
        ("Sending", "A domestic wire is a domestic wire sent the same day. Domestic wire, domestic wire."),
        ("Receiving", "A domestic wire received is a domestic wire credited at once. Domestic wire, domestic wire."),
        ("Limits", "A domestic wire over the daily limit waits. Domestic wire limits apply per domestic wire."),
        (
            "Recalls",
            "Once money has left the account it can sometimes be brought back by the receiving bank, which is asked "
            "through the branch and answers within ten business days; a domestic wire has recall code R7.",
        ),
    ]
    text = "\n\n".join(f"## {title}\n\n{body}" for title, body in sections)
    fake = FakeQuery({"recall code R7": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb = await _base(client, "Payments", retrieval={"rerank": True})
        data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json={"title": "Wires", "text": text}), 201)
        answer = await query(client, kb["id"], "domestic wire")
    shown = sum("recall code R7" in p for p in fake.pieces)
    top = answer["citations"][0]["section"].split(" > ")[-1] if answer["citations"] else None
    assert (len(fake.pieces) >= 3, shown, top) == (True, 1, "Recalls"), (
        f"pieces the reranker scored: {len(fake.pieces)}; how many were the recall passage; the first citation: {top}"
    )


async def test_an_uploaded_web_page_is_indexed_without_its_menus_banner_and_footer(client: httpx.AsyncClient) -> None:
    """A source made with no cleaning named, as Add files makes one: an HTML file is cleaned as a website's page is."""
    src = await source_in(client, [], "Clinic pages")
    await html_file(client, src["id"], "booking.html", CLINIC)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    indexed = await texts(client, src["id"])
    assert "forty minutes" in indexed, indexed
    kept = [w for w in ("Careers", "cookies", "Flu vaccines", "registered in Leeds") if w in indexed]
    assert kept == [], f"page furniture indexed with the page: {kept}"


async def test_a_modified_after_rule_reads_the_files_own_date_not_the_time_of_the_sync(
    client: httpx.AsyncClient,
) -> None:
    """A file added before the rule's date is left out by "modified after", though the sync runs after that date."""
    src = await file_source(client)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    after_the_upload = datetime.now(UTC).isoformat()
    rule = {"id": "r1", "kind": "include", "field": "modifiedAfter", "value": after_the_upload}
    data(await client.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]}))
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert (run["counts"]["excluded"], run["counts"]["upserted"]) == (1, 0), run["counts"]


async def test_a_files_source_made_with_same_named_files_from_two_folders_holds_two_documents(
    client: httpx.AsyncClient,
) -> None:
    """Add source > Files with a folder: Files keeps base names only, so the create names each file by its folder
    path. Both `fees.pdf` files stay, each a document under its path, and neither is said to replace the other."""
    kb = await _base(client, "Depot fees")
    east, west = await _file(client, "fees.pdf", RATES), await _file(client, "fees.pdf", HARDSHIP)
    body = {
        "type": "file", "name": "Depot fee sheets", "collection": "Fees", "owner": OWNER, "kbIds": [kb["id"]],
        "fileIds": [east, west], "names": {east: "east/fees.pdf", west: "west/fees.pdf"},
    }  # fmt: skip
    made = await client.post("/v1/sources", json=body)
    paths: list[str] = []
    replaced: list[Any] = []
    if made.status_code == 201:
        src: dict[str, Any] = made.json()["data"]
        files: list[dict[str, Any]] = src.get("files") or []
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        paths = sorted(i["path"] for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"])
        replaced = [f.get("replaced") for f in files]
    seen = (made.status_code, paths, replaced)
    assert seen == (201, ["east/fees.pdf", "west/fees.pdf"], [False, False]), (
        f"the create's status, the documents' names, then whether each file replaced one: {seen} {made.text[:160]}"
    )
