"""Uploading files to a source and syncing them, by failure mode: an uploaded PDF never indexed, its
passages losing page or section, a PDF without a text layer failing the whole sync or vanishing without a reason,
the same file indexed twice, and a document page that cannot show what was indexed."""

from __future__ import annotations

import asyncio
import re
import shutil
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM

from .conftest import intakes, kb_client
from .pdfs import DAMAGED_PDF, HARDSHIP, RATES, blank_scan_pdf, partly_scanned_pdf, policy_pdf
from .test_bases_and_sources import data

PDF = {"Content-Type": "application/pdf"}
# Whether this machine reads scans: where it cannot, a scanned page fails with the fixed words below.
OCR = shutil.which("tesseract") is not None
# An internal code such as `no_text_layer`: a word joined by underscores.
CODE = re.compile(r"\b[a-z]+_[a-z_]+\b")
UPLOAD_INSTEAD = "Upload a PDF with selectable text, or the original document."


def shown_reason(item: dict[str, Any], name: str) -> bool:
    """A failed item's reason is fixed plain words, whether or not this server reads scans: no internal code or term
    (OCR), neither the reader's own text nor the file's name or a path, and what to upload instead. Its class is
    `no_text`, which the console labels "No readable text" rather than a parse error."""
    error = str(item.get("error") or "")
    plain = not CODE.search(error) and "OCR" not in error and name not in error and "/" not in error
    return "no text" in error and UPLOAD_INSTEAD in error and plain and item.get("errorClass") == "no_text"


async def file_source(client: httpx.AsyncClient) -> dict[str, Any]:
    body = {"type": "file", "name": "Lending PDFs", "collection": "Lending", "owner": "james@harborpine.example"}
    return data(await client.post("/v1/sources", json=body), 201)


async def upload(client: httpx.AsyncClient, source_id: str, name: str, body: bytes) -> dict[str, Any]:
    """The bytes stored in the client's Files (the dev team's), then added to the source by id, as the console does."""
    stored = await intakes[client].put("t", DEV_TEAM, body, name=name, mime="application/pdf", actor="james")
    added = data(await client.post(f"/v1/sources/{source_id}/files", json={"fileIds": [stored.file_id]}))
    return {**added[0], "deduplicated": stored.deduplicated}


async def test_create_and_sync_starts_the_first_run_in_the_background(client: httpx.AsyncClient) -> None:
    """Add source promises the first sync starts at once; a create that ignored `sync` left the source empty until
    someone pressed Sync."""
    stored = await intakes[client].put(
        "t", DEV_TEAM, HARDSHIP, name="hardship.pdf", mime="application/pdf", actor="james"
    )
    body = {"type": "file", "name": "Hardship", "owner": "james@harborpine.example", "fileIds": [stored.file_id]}
    src = data(await client.post("/v1/sources", json={**body, "sync": True}), 201)
    runs: list[dict[str, Any]] = []
    for _ in range(200):
        runs = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]
        if runs and runs[0]["status"] != "running":
            break
        await asyncio.sleep(0.02)
    assert runs and runs[0]["counts"]["upserted"] == 1, runs


async def test_a_synced_pdf_is_indexed_by_page_and_section(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert (run["status"], run["counts"]["upserted"]) == ("success", 1), run
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    assert (item["status"], item["pageCount"], item["version"]) == ("indexed", 2, "v1")
    detail = data(await client.get(f"/v1/items/{item['id']}"))
    locations = [c["location"] for c in detail["detail"]["chunks"]]
    assert any("p. 1" in loc and "Eligibility" in loc for loc in locations), locations
    assert any("p. 2" in loc and "Interest" in loc for loc in locations), locations
    assert "defer up to three mortgage payments" in detail["detail"]["content"]


async def test_a_pdf_without_text_says_so_and_the_rest_index(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    await upload(client, src["id"], "rates.pdf", RATES)
    await upload(client, src["id"], "scan.pdf", blank_scan_pdf())
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    items = {i["path"]: i for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]}
    assert items["rates.pdf"]["status"] == "indexed"
    scan = items["scan.pdf"]
    if OCR:
        # Read by OCR the blank scan holds no text: a drawing, which is indexed with no passages and says so.
        assert (run["status"], run["counts"]["upserted"], run["counts"]["failed"]) == ("success", 2, 0), run
        assert scan["status"] == "indexed" and scan["warning"].startswith("No text was found"), scan
        return
    # Without Tesseract a page of the scan may hold words that cannot be read, so it fails.
    assert (run["status"], run["counts"]["upserted"], run["counts"]["failed"]) == ("partial", 1, 1), run
    assert scan["status"] == "failed" and shown_reason(scan, "scan.pdf"), scan
    assert run["errors"][0]["itemTitle"] == "scan.pdf"


async def test_a_source_counts_its_documents_from_what_indexed(client: httpx.AsyncClient) -> None:
    """The source's counts are its items' statuses, not every uploaded file reported as pending."""
    src = await file_source(client)
    await upload(client, src["id"], "rates.pdf", RATES)
    await upload(client, src["id"], "broken.pdf", DAMAGED_PDF)
    before = data(await client.get(f"/v1/sources/{src['id']}"))
    assert (before["itemsIndexed"], before["itemsFailed"], before["itemsPending"]) == (0, 0, 2), before
    await client.post(f"/v1/sources/{src['id']}/sync")
    after = data(await client.get(f"/v1/sources/{src['id']}"))
    assert (after["itemsIndexed"], after["itemsFailed"], after["itemsPending"]) == (1, 1, 0), after
    listed = next(r for r in data(await client.get("/v1/sources"))["data"] if r["id"] == src["id"])
    assert (listed["itemsIndexed"], listed["itemsFailed"]) == (1, 1)


async def test_the_same_file_is_indexed_once(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    first = await upload(client, src["id"], "rates.pdf", RATES)
    again = await upload(client, src["id"], "rates-copy.pdf", RATES)
    assert again["fileId"] == first["fileId"] and again["deduplicated"]
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    resynced = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert resynced["counts"]["unchanged"] == 1 and resynced["counts"]["upserted"] == 0, resynced
    assert len(data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]) == 1


async def test_a_knowledge_bases_documents_list_its_sources_items(client: httpx.AsyncClient) -> None:
    src = await file_source(client)
    kb = data(
        await client.post(
            "/v1/knowledge-bases",
            json={"name": "Lending", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]},
        ),
        201,
    )
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    docs = data(await client.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"]
    assert [(d["title"], d["sourceName"]) for d in docs] == [("Mortgage Hardship Policy", "Lending PDFs")]
    assert data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))["health"] == "healthy"


async def test_a_changed_file_replaces_its_old_passages(client: httpx.AsyncClient) -> None:
    """Reviewer's probe: a file uploaded again under its name with new content becomes v2, and only v2's
    text is served, on the item page and to a question."""
    src = await file_source(client)
    body = {"name": "Rates", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "rates.pdf", RATES)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    changed = policy_pdf("Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 5.19 percent.")])
    await upload(client, src["id"], "rates.pdf", changed)
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert [i["version"] for i in items] == ["v2"], (run, items)
    detail = data(await client.get(f"/v1/items/{items[0]['id']}"))["detail"]
    assert "5.19" in detail["content"] and "4.89" not in detail["content"], detail["content"]
    assert [v["status"] for v in detail["versions"]] == ["current", "superseded"]
    asked = data(
        await client.post(f"/v1/knowledge-bases/{kb['id']}/query", json={"question": "five-year fixed mortgage rate"})
    )
    assert {c["version"] for c in asked["citations"]} == {"v2"}, asked["citations"]


async def test_a_replaced_document_leaves_a_change_row_with_who_and_which_versions(
    engine: AsyncEngine, client: httpx.AsyncClient
) -> None:
    """The Changes page shows who replaced which document, from which version to which, and what the
    section said before and after; another tenant sees none of it."""
    src = await file_source(client)
    body = {"name": "Rates", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "rates.pdf", RATES)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert data(await client.get("/v1/knowledge-changes"))["data"] == [], "a first upload is not a change"
    changed = policy_pdf("Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 5.19 percent.")])
    await upload(client, src["id"], "rates.pdf", changed)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    listed = data(await client.get("/v1/knowledge-changes", params={"view": "resolved", "kbId": kb["id"]}))
    row = listed["data"][0]
    assert (row["fromVersion"], row["toVersion"], row["proposedBy"], row["origin"]) == (
        "v1",
        "v2",
        "james@harborpine.example",
        "source_sync",
    )
    assert "Fixed rates" in row["section"] and "4.89" in row["before"] and "5.19" in row["after"], row
    assert row["kbs"] == [{"id": kb["id"], "name": "Rates"}] and listed["viewCounts"]["resolved"] == 1
    assert data(await client.get(f"/v1/knowledge-changes/{row['id']}"))["id"] == row["id"]
    async with kb_client(engine, "t_other") as other:
        assert data(await other.get("/v1/knowledge-changes"))["data"] == []


async def test_a_reupload_replaces_the_file_so_later_syncs_leave_the_document_alone(client: httpx.AsyncClient) -> None:
    """A re-upload kept both files under one name, so every later sync re-indexed the document twice
    (v4, v6, v8) and the source showed one document pending forever."""
    src = await file_source(client)
    await upload(client, src["id"], "rates.pdf", RATES)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    changed = policy_pdf("Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 5.19 percent.")])
    await upload(client, src["id"], "rates.pdf", changed)
    runs = [data(await client.post(f"/v1/sources/{src['id']}/sync"))["counts"] for _ in range(3)]
    assert [(r["listed"], r["upserted"], r["unchanged"]) for r in runs] == [(1, 1, 0), (1, 0, 1), (1, 0, 1)], runs
    items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert [i["version"] for i in items] == ["v2"], items
    changes = data(await client.get("/v1/knowledge-changes", params={"view": "resolved"}))["data"]
    assert len(changes) == 1, changes
    row = data(await client.get(f"/v1/sources/{src['id']}"))
    assert (row["itemsIndexed"], row["itemsPending"]) == (1, 0), row


async def test_a_partly_scanned_pdf_indexes_its_text_and_says_which_pages_it_could_not_read(
    client: httpx.AsyncClient,
) -> None:
    """A PDF with some scanned pages indexed the rest silently; the document now names the pages. Without Tesseract
    the scanned page cannot be read, so the document fails with that reason rather than indexing part of itself."""
    src = await file_source(client)
    await upload(client, src["id"], "overdraft.pdf", partly_scanned_pdf())
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    if not OCR:
        assert items[0]["status"] == "failed" and shown_reason(items[0], "overdraft.pdf"), items[0]
        return
    assert run["counts"]["upserted"] == 1 and items[0]["status"] == "indexed", (run, items)
    assert items[0]["warning"].startswith("Page 2 has no text that could be read"), items[0]


async def test_a_bases_counts_and_health_come_from_its_documents(client: httpx.AsyncClient) -> None:
    """The list and the overview counted every base as 0 documents and healthy; a failed document now
    counts as a failure and marks the base degraded, and each source says what it contributes."""
    src = await file_source(client)
    body = {"name": "Teller", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    await upload(client, src["id"], "broken.pdf", DAMAGED_PDF)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    got = data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))
    chunks = sum(i["chunkCount"] for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"])
    assert (got["stats"]["documents"], got["stats"]["failures"], got["stats"]["chunks"]) == (2, 1, chunks), got["stats"]
    table = data(await client.get(f"/v1/knowledge-bases/{kb['id']}/documents"))
    assert got["stats"]["documents"] == table["pagination"]["total"], (got["stats"], table["pagination"])
    assert chunks > 0 and got["health"] == "degraded" and got["healthReasons"], got
    assert [s["itemsContributed"] for s in got["sources"]] == [1], got["sources"]
    listed = next(b for b in data(await client.get("/v1/knowledge-bases"))["data"] if b["id"] == kb["id"])
    assert listed["stats"]["documents"] == 2, listed["stats"]


async def test_a_base_reads_as_synced_when_its_source_last_synced(client: httpx.AsyncClient) -> None:
    """The base's overview showed when its content last changed beside each source's last sync, two clocks for one
    base; the base now says when it was last read, the newest of its sources' syncs."""
    src = await file_source(client)
    body = {"name": "Branch", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    assert "lastSyncAt" not in data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    source = data(await client.get(f"/v1/sources/{src['id']}"))
    got = data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))
    assert got["lastSyncAt"] == source["lastSyncAt"], (got.get("lastSyncAt"), source.get("lastSyncAt"))
    # The second sync changed nothing, so content last changed before the base was last read.
    assert got["lastRefreshedAt"] < got["lastSyncAt"], got


async def test_a_draft_source_becomes_active_on_its_first_sync_that_indexes(engine: AsyncEngine, tenant: str) -> None:
    """knowledge-2: the page says a draft activates on its first sync, but a successful sync left it draft, so the
    banner stayed and a person could not tell the document was live. A sync that indexes nothing keeps it draft."""
    async with kb_client(engine, tenant) as client:
        body = {"type": "file", "name": "Draft fees", "collection": "Ops", "status": "draft"}
        empty = data(await client.post("/v1/sources", json=body), 201)
        data(await client.post(f"/v1/sources/{empty['id']}/sync"))
        assert data(await client.get(f"/v1/sources/{empty['id']}"))["status"] == "draft", "nothing indexed, still draft"
        src = data(await client.post("/v1/sources", json={**body, "name": "Draft fees 2"}), 201)
        await upload(client, src["id"], "rates.pdf", RATES)
        run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
        assert run["status"] == "success", run
        row = data(await client.get(f"/v1/sources/{src['id']}"))
        assert row["status"] == "active"
        assert row["lastRunDurationSec"] == run["durationSec"], "the Last sync tile says how long the run took"


async def test_a_run_an_older_build_stored_with_odd_counts_still_lists(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """Run rows are typed with whole-number counts; a row an older build wrote with a decimal, a string or a null
    count must not turn the source's run list into a 500."""
    src = await file_source(client)
    await upload(client, src["id"], "rates.pdf", RATES)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    odd = '{"listed": 2.0, "upserted": "1", "failed": null, "note": "old"}'
    async with engine.begin() as c:
        await c.execute(
            sa.text("UPDATE kb_runs SET counts = :odd WHERE tenant_id = :t AND source_id = :s"),
            {"odd": odd, "t": tenant, "s": src["id"]},
        )
    runs = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert runs and runs[0]["counts"] == {"listed": 2, "upserted": 1}, runs
