"""A base whose only document failed, by failure mode: the base header saying "Never indexed" beside a failed document,
the Documents badge counting 0 while the table lists the failed document, and a reading that fails in the background
leaving the base header and counts out of step with the document row that shows the reason, and the source page
judging the base's health without its counts; and the same rules misfiring on a document that has not failed (one still
reading, one skipped as a copy). The reason itself is held by test_sync.py and test_readings.py; these tests hold that
the base says the same thing as the document.

A reading that ends after its sync ended is held the same way by the source row and the index job: the source reading
Healthy beside a failed document, the job keeping the sync's own counts (Failed 0, the document still Reading), the same
failure counted twice, a failure that lands before the sync's run is recorded or while a newer sync is in flight, two
failures at once, a failure counted on a run that did not read the document, a settings rebuild still running when its
read fails, a read that ends indexed left as Reading, an event that describes an indexed document again moving the
count a second time, and a fetched (tool) source or the schedule settling a read the file sync's path does not reach.
Each test ends with no document left reading: the schedule tests in test_readings.py ask every tenant's waiting items
for their file in their own file store, so a document left reading here fails them with FileMissing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_contracts import readings as readings_contract
from ops_identity import Auth
from ops_identity.fastapi import DEV_TEAM
from ops_ingest.reading import READER_VERSION
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.schedule import finish_readings
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import ItemRow
from ops_service_kit.settings import Settings
from ops_store import isolation

from .conftest import kb_client
from .pdfs import DAMAGED_PDF, HARDSHIP, RATES, blank_scan_pdf
from .readings_fake import LocalReadings, NoWords
from .test_bases_and_sources import data
from .test_cleaning import PAGE, html_file, source_in
from .test_item_text import DIAGRAM, _NoWords, review_pdf  # pyright: ignore[reportPrivateUsage]
from .test_readings import OCR_MISSING, base_with, documents, waiting_scan
from .test_rebuild import finished
from .test_sync import file_source, upload
from .test_tool_sources import FakeTools
from .test_tool_sources import source as tool_source
from .test_tool_sources import sync as tool_sync


async def base_with_a_failed_document(client: httpx.AsyncClient) -> str:
    src = await file_source(client)
    body = {"name": "Teller", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "broken.pdf", DAMAGED_PDF)
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert run["counts"]["failed"] == 1, run
    return str(kb["id"])


async def test_a_base_whose_only_document_failed_does_not_say_never_indexed(client: httpx.AsyncClient) -> None:
    """fails-when: the base header says "Never indexed" (health "never") while its one document is failed."""
    kb = data(await client.get(f"/v1/knowledge-bases/{await base_with_a_failed_document(client)}"))
    assert kb["health"] != "never" and "Never indexed" not in kb["healthReasons"], kb["healthReasons"]
    assert any("failed" in reason for reason in kb["healthReasons"]), kb["healthReasons"]


async def test_a_base_whose_only_document_is_a_drawing_is_not_degraded(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: a document with no text on any page (a floor plan) counts as a failure, so its base says degraded
    beside a document the person has nothing to fix in."""
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake, engine=NoWords())) as client:
        src = await file_source(client)
        body = {"name": "Plans", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
        kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
        await upload(client, src["id"], "floor-plan.pdf", blank_scan_pdf())
        run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
        got = data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))
        again = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert run["counts"]["failed"] == 0, run
    assert got["health"] == "healthy" and got["stats"]["failures"] == 0, (got["health"], got["stats"])
    # Indexed like any document: a second sync leaves it alone rather than reading it again every time.
    assert (again["counts"]["unchanged"], again["counts"]["upserted"], again["counts"]["failed"]) == (1, 0, 0), again


async def test_a_scan_nobody_looked_at_is_not_a_drawing(engine: AsyncEngine, tenant: str, tmp_path: Any) -> None:
    """fails-when: a scanned page the reader was told not to look at (text recognition off for the source) is indexed
    as a drawing, so its words are lost with no sign a person can act on."""
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake, engine=NoWords())) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "off"}}))
        await upload(client, src["id"], "scan.pdf", blank_scan_pdf())
        run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
        items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert run["counts"]["failed"] == 1, run
    assert items[0]["status"] == "failed" and "no text that could be read" in items[0]["error"], items[0]
    assert items[0]["errorClass"] == "no_text", items[0]


async def test_the_documents_badge_counts_what_the_documents_table_lists(client: httpx.AsyncClient) -> None:
    """fails-when: the base's stats.documents is 0 while the documents list holds the failed document."""
    kb_id = await base_with_a_failed_document(client)
    table = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))
    kb = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    assert kb["stats"]["documents"] == table["pagination"]["total"] == 1, (kb["stats"], table["pagination"])


async def test_the_source_page_gives_a_base_with_a_failed_document_the_health_the_base_gives(
    client: httpx.AsyncClient,
) -> None:
    """fails-when: the source page's Used by row judges the base without its counts and says "never" for a base
    whose only document failed, while the base itself says "degraded"."""
    kb = data(await client.get(f"/v1/knowledge-bases/{await base_with_a_failed_document(client)}"))
    source = data(await client.get(f"/v1/sources/{kb['sources'][0]['sourceId']}"))
    assert kb["health"] == "degraded", kb["health"]
    assert [(r["id"], r["health"]) for r in source["readers"]] == [(kb["id"], "degraded")], source["readers"]


async def test_a_reading_that_fails_later_shows_one_reason_in_the_row_the_header_and_the_counts(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: after documents-service reports the reading failed, the row shows its reason but the base header
    still says "Never indexed" or its counts do not include the failed document."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        _, fid = await waiting_scan(client, readings)
        kb_id = data(await client.get("/v1/knowledge-bases"))["data"][0]["id"]
        event = {
            "name": "reading.failed",
            "key": f"reading.failed:{fid}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": fid},
        }
        settled = await client.post("/v1/events", json=event, headers=documents(tenant))
        table = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))
        kb = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    assert settled.json()["data"]["items"] == 1, settled.text
    row = table["data"][0]
    assert row["status"] == "failed" and "no text" in row["error"], row
    assert kb["health"] != "never" and any("failed" in r for r in kb["healthReasons"]), kb["healthReasons"]
    assert kb["stats"]["documents"] == table["pagination"]["total"] == 1, (kb["stats"], table["pagination"])


async def test_a_document_still_reading_or_skipped_is_counted_but_does_not_degrade_the_base(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: a document still being read, or skipped as a copy of another, makes its base Degraded as a failed
    one does, or is left out of the document count. The count is every document the table lists, whatever its
    status; only a failed document counts as a failure and degrades the base."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        rates, reading = await base_with(client, ("rates.pdf", RATES))
        fid = next(iter(data(await client.get(f"/v1/sources/{rates['id']}"))["config"]["fileIds"]))
        readings.pending[fid] = 1
        data(await client.post(f"/v1/sources/{rates['id']}/sync"))

        claims = data(
            await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": "james@harborpine.example"}), 201
        )
        first = await source_in(client, [claims["id"]], "Help centre")
        copy = await source_in(client, [claims["id"]], "Policy pages", cleaning={"duplicates": "skip"})
        for source, name in ((first, "late.html"), (copy, "late-notice.html")):
            await html_file(client, source["id"], name, PAGE)
            data(await client.post(f"/v1/sources/{source['id']}/sync"))

        seen: dict[str, Any] = {}
        for label, kb_id in (("reading", reading["id"]), ("skipped", claims["id"])):
            kb = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
            table = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))
            seen[label] = {
                "health": kb["health"],
                "documents": kb["stats"]["documents"],
                "failures": kb["stats"]["failures"],
                "listed": table["pagination"]["total"],
                "statuses": sorted(d["status"] for d in table["data"]),
            }
        # Settle the reading: the schedule tests in test_readings.py ask every tenant's waiting items for their file in
        # their own file store, so a document left reading here fails them with FileMissing.
        event = {
            "name": "reading.finished",
            "key": f"reading.finished:{fid}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": fid},
        }
        settled = await client.post("/v1/events", json=event, headers=documents(tenant))
    assert settled.json()["data"]["items"] == 1, settled.text
    # Not yet refreshed, so the reading base says never; the rule held here is that nothing but a failure says degraded.
    assert seen["reading"].pop("health") != "degraded", seen
    assert seen["reading"] == {"documents": 1, "failures": 0, "listed": 1, "statuses": ["processing"]}
    assert seen["skipped"] == {
        "health": "healthy",
        "documents": 2,
        "failures": 0,
        "listed": 2,
        "statuses": ["indexed", "skipped"],
    }


async def reading_event(client: httpx.AsyncClient, tenant: str, name: str, file_id: str) -> int:
    """documents-service's reading.failed or reading.finished event for a file; the number of items it settled."""
    event = {"name": name, "key": f"{name}:{file_id}", "teamId": DEV_TEAM, "payload": {"fileId": file_id}}
    return int(data(await client.post("/v1/events", json=event, headers=documents(tenant)), 202)["items"])


async def reading_failed(client: httpx.AsyncClient, tenant: str, file_id: str) -> int:
    return await reading_event(client, tenant, "reading.failed", file_id)


async def overview(client: httpx.AsyncClient) -> dict[str, Any]:
    """The one base's overview: its health, its Recent index jobs and the source row beside them."""
    [row] = data(await client.get("/v1/knowledge-bases"))["data"]
    return data(await client.get(f"/v1/knowledge-bases/{row['id']}"))


async def newest_runs(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    """The source's runs, newest first; a run's counts are the numbers Reading, Failed and Upserted come from."""
    return data(await client.get(f"/v1/sources/{source_id}/runs"))["data"]


def file_ids(source: dict[str, Any]) -> list[str]:
    return sorted(source["config"]["fileIds"])


async def test_a_reading_that_fails_after_the_sync_is_held_by_the_job_and_the_source_until_it_is_read(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: after documents-service reports a reading failed, Recent index jobs still shows the sync's own
    counts (Failed 0, the document still Reading) beside the document's failed row; or the source says Healthy with no
    degraded flag on the base overview, the source page or the sources list while its base says Degraded; or it says
    Failing, though its sync ran (a late failure never raises the failing alert: no failing since, no failed runs); or
    it stays Degraded once a clean copy is indexed. Reading is not failing: the row holds Healthy until the reading
    ends. The state word stays healthy, so an older client keeps parsing it."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, fid = await waiting_scan(client, readings)
        waiting = (await overview(client))["attached"][0]["source"]
        assert await reading_failed(client, tenant, fid) == 1
        failed = await overview(client)
        [run, *_] = await newest_runs(client, src["id"])
        detail = data(await client.get(f"/v1/sources/{src['id']}"))
        listed = data(await client.get("/v1/sources"))["data"]
        # The fix the failed row asks for: a clean copy under the same name, read by the next sync.
        await upload(client, src["id"], "scan.pdf", HARDSHIP)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        fixed = await overview(client)
    [job, *_] = failed["jobs"]
    row = failed["attached"][0]["source"]
    assert (job["failed"], job["status"]) == (1, "failed"), job
    assert (run["counts"]["failed"], run["counts"]["reading"]) == (1, 0), run["counts"]
    assert waiting["health"]["state"] == "healthy" and not waiting["health"].get("degraded"), waiting["health"]
    shown = (row["health"]["state"], row["health"].get("degraded"), row["itemsFailed"], row["health"]["failedRuns"])
    assert shown == ("healthy", True, 1, 0), row
    assert "failingSince" not in row["health"] and failed["health"] == "degraded", (row["health"], failed["health"])
    assert detail["health"].get("degraded") is True, detail["health"]
    assert [s["health"].get("degraded") for s in listed] == [True], listed
    assert (fixed["attached"][0]["source"]["health"].get("degraded"), fixed["health"]) == (False, "healthy"), fixed


async def test_the_same_failed_reading_settled_by_two_workers_counts_once(
    engine: AsyncEngine, tenant: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fails-when: two workers list the same waiting item before either settles it, and the second moves the count
    again (Failed 2, Reading -1). A second event posted after the first settles lists no waiting item and never reaches
    the count, so it cannot show this; the second worker has to be made to hold the stale listing (the pattern of
    test_readings.py)."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, fid = await waiting_scan(client, readings)
    store = KnowledgeStore(engine)
    service = KnowledgeService(store, intake, HybridRetriever(engine), StaticAgents(), readings=readings)
    listed: list[ItemRow] = []
    real = store.reading_items

    async def as_first_listed(tenant_id: str, *, file_id: str | None = None, **kept: Any) -> list[ItemRow]:
        # The second worker listed the item while it still waited, before the first one settled it.
        if not listed:
            listed.extend(await real(tenant_id, file_id=file_id, **kept))
        return list(listed)

    monkeypatch.setattr(store, "reading_items", as_first_listed)
    who = Who(tenant, "knowledge schedule", DEV_TEAM)
    with isolation.scope(tenant, DEV_TEAM):
        settled = [await service.finish_reading(who, fid), await service.finish_reading(who, fid)]
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        [run, *_] = await newest_runs(client, src["id"])
    assert settled == [1, 0], settled
    assert (run["counts"]["failed"], run["counts"]["reading"]) == (1, 0), run["counts"]


class HoldsTheSecondFile(LocalReadings):
    """Once `armed`, the first file asked for is still reading and the second file's answer is held until `release`,
    so a test can end the first reading failed while a sync or rebuild is still going, before its run is final."""

    def __init__(self, intake: KnowledgeFiles, *, armed: bool = True) -> None:
        super().__init__(intake)
        self.armed = armed
        self.first: str | None = None
        self.second_asked = asyncio.Event()
        self.release = asyncio.Event()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if not self.armed:
            return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)
        if self.first is None:
            self.first = file_id
            self.pending[file_id] = 1
        elif file_id != self.first:
            self.second_asked.set()
            await self.release.wait()
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_a_reading_that_fails_while_a_newer_sync_is_in_flight_is_counted_on_that_sync_only(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: the failure lands while a second sync is still reading its other files, so its run row does not
    exist yet, and an older run also holds the document as Reading 1: the failure is moved on that older run, then
    counted again when the second sync records its own (one document, Failed 2). Without an older run the same
    ordering shows a run recorded a moment later that still says Reading 1, Failed 0."""
    intake = KnowledgeFiles(tmp_path)
    readings = HoldsTheSecondFile(intake, armed=False)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        [fid] = file_ids(data(await client.get(f"/v1/sources/{src['id']}")))
        readings.pending[fid] = 2
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        readings.armed = True
        sync = asyncio.create_task(client.post(f"/v1/sources/{src['id']}/sync"))
        try:
            await asyncio.wait_for(readings.second_asked.wait(), 30)
            assert readings.first == fid, "the second sync asks for the scan first, then holds on the other file"
            readings.fail_in_background(fid, *OCR_MISSING)
            assert await reading_failed(client, tenant, fid) == 1
        finally:
            readings.release.set()
        data(await asyncio.wait_for(sync, 30))
        newer, older = (await newest_runs(client, src["id"]))[:2]
    assert [(r["counts"]["failed"], r["counts"]["reading"]) for r in (newer, older)] == [(1, 0), (0, 1)], (newer, older)
    assert newer["counts"]["upserted"] == 1, newer["counts"]


class MeetsAtTheReading(LocalReadings):
    """`reading_now` answers only once two callers are asking, so two settles are both past listing their item before
    either writes: counting by reading a run's counts and writing them back loses an update unless the writes are
    serialised."""

    def __init__(self, intake: KnowledgeFiles) -> None:
        super().__init__(intake)
        self.meet = asyncio.Barrier(2)

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        await asyncio.wait_for(self.meet.wait(), 30)
        return await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_two_readings_of_one_sync_failing_at_once_are_both_counted(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: two events settle two items of one run together and each moves the count from the number it read,
    so one failure is lost (Failed 1, Reading 1)."""
    intake = KnowledgeFiles(tmp_path)
    readings = MeetsAtTheReading(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        fids = file_ids(data(await client.get(f"/v1/sources/{src['id']}")))
        for fid in fids:
            readings.pending[fid] = 1
        synced = data(await client.post(f"/v1/sources/{src['id']}/sync"))
        for fid in fids:
            readings.fail_in_background(fid, *OCR_MISSING)
        settled = await asyncio.gather(*(reading_failed(client, tenant, fid) for fid in fids))
        [run, *_] = await newest_runs(client, src["id"])
    assert synced["counts"]["reading"] == 2, synced["counts"]
    assert settled == [1, 1], settled
    assert (run["counts"]["failed"], run["counts"]["reading"]) == (2, 0), run["counts"]


async def test_a_reading_a_newer_sync_asked_for_again_is_counted_on_the_newer_run_and_the_older_keeps_reading_one(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: the document waits on two runs' Reading 1 and the failure is counted on the older one, on both
    (Failed 2 for one document), or on neither. The older run keeps Reading 1 for good: it did not read the document
    last, and a count never moves between runs."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        [fid] = file_ids(data(await client.get(f"/v1/sources/{src['id']}")))
        readings.pending[fid] = 2
        synced = [data(await client.post(f"/v1/sources/{src['id']}/sync")) for _ in range(2)]
        readings.fail_in_background(fid, *OCR_MISSING)
        assert await reading_failed(client, tenant, fid) == 1
        runs = await newest_runs(client, src["id"])
    assert [r["counts"]["reading"] for r in synced] == [1, 1], synced
    assert [(r["counts"]["failed"], r["counts"]["reading"]) for r in runs[:2]] == [(1, 0), (0, 1)], runs[:2]


async def test_a_reading_that_fails_while_a_settings_rebuild_is_still_running_is_counted_in_its_final_run(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: the rebuild counted the document as reading and then writes its own counts after every item, so a
    failure that lands in between is lost and the finished run says Reading 1, Failed 0; or the settings run is made
    failed by a document that failed to read (a rebuild that read some documents is at worst partial)."""
    intake = KnowledgeFiles(tmp_path)
    readings = HoldsTheSecondFile(intake, armed=False)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "off"}}))
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        readings.armed = True
        # "auto", not "always": both read these text PDFs again, and only "always" needs a tesseract binary to succeed.
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "auto"}}))
        try:
            await asyncio.wait_for(readings.second_asked.wait(), 30)
            assert readings.first is not None
            readings.fail_in_background(readings.first, *OCR_MISSING)
            assert await reading_failed(client, tenant, readings.first) == 1
        finally:
            readings.release.set()
        run = await finished(client, saved["rebuild"]["id"])
    counts = run["counts"]
    assert (counts["failed"], counts["reading"], counts["rebuilt"]) == (1, 0, 1), counts
    assert run["status"] != "failed", run["status"]


async def test_a_reading_that_ends_indexed_after_the_sync_moves_to_upserted_and_a_redescribed_event_moves_nothing(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """fails-when: a document whose reading ends indexed after its sync stays Reading 1 on its job for good; or the
    event that describes one more page of the now indexed document, which indexes it again, moves the count a second
    time (Upserted 2, Reading -1). The document is read in the background first: an item indexed straight in its sync
    has no read to settle, so it could not show the second."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake, engine=_NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("review.pdf", review_pdf()))
        [fid] = file_ids(data(await client.get(f"/v1/sources/{src['id']}")))
        readings.pending[fid] = 1
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        settled = await reading_event(client, tenant, "reading.finished", fid)
        [read, *_] = await newest_runs(client, src["id"])
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        # documents-service describes page 2 on a retry and says so again, as its own event for that reading.
        readings.described, readings.kept = {2: DIAGRAM}, {}
        key = f"auto:eng:p-{src['sensitivity']}"
        said = {"fileId": item["fileId"], "readerVersion": READER_VERSION, "settingsKey": key, "redescribed": True}
        name = readings_contract.FINISHED
        at = readings_contract.event_key(
            name, digest=item["digest"], reader_version=READER_VERSION, settings_key=key, file_id=item["fileId"],
            described=1,
        )  # fmt: skip
        event = {"name": name, "key": at, "teamId": DEV_TEAM, "payload": said}
        sent = await client.post("/v1/events", json=event, headers=documents(tenant))
        [described, *_] = await newest_runs(client, src["id"])
    assert settled == 1 and sent.json()["data"]["items"] == 1, (settled, sent.text)
    assert (read["counts"]["upserted"], read["counts"]["reading"]) == (1, 0), read["counts"]
    assert (described["counts"]["upserted"], described["counts"]["reading"]) == (1, 0), described["counts"]


class SlowReadings(LocalReadings):
    """The first ask for each file is answered as still reading, and stays so while the schedule looks again, until
    `fail_in_background` ends it: the read of a fetched item, whose file does not exist before its sync."""

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if (file_id, ocr) not in self.kept and file_id not in self.pending:
            self.pending[file_id] = 2
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


@asynccontextmanager
async def tool_client(
    engine: AsyncEngine, tenant: str, intake: KnowledgeFiles, readings: LocalReadings, tools: FakeTools
) -> AsyncGenerator[httpx.AsyncClient]:
    """kb-service with a connection's tools, as the `kb` fixture of test_tool_sources.py builds it, on this test's
    file store and readings."""
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    app = create_kb_app(
        engine,
        auth=auth,
        files=intake,
        agents=StaticAgents(),
        tools=tools,  # type: ignore[arg-type]
        readings=readings,
        schedule=False,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb") as c:
        yield c


async def test_a_fetched_item_whose_reading_fails_after_the_sync_is_counted_when_the_schedule_settles_it(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """fails-when: a fetched source's run (written by tool_sources.py, not by the file sync) keeps Reading 1, Failed 0
    after the schedule settles its reading failed; or the schedule's look at a read that is still going loses the run
    the item was counted on (it marks the item reading again), so the failure that follows moves nothing."""
    intake = KnowledgeFiles(tmp_path)
    readings = SlowReadings(intake)
    tools = FakeTools()
    del tools.articles["ka1"], tools.articles["ka3"]
    async with tool_client(engine, tenant, intake, readings, tools) as kb:
        src = await tool_source(kb)
        synced = await tool_sync(kb, src["id"])
    service = KnowledgeService(
        KnowledgeStore(engine), intake, HybridRetriever(engine), StaticAgents(), readings=readings
    )
    looked = await finish_readings(service)
    async with tool_client(engine, tenant, intake, readings, tools) as kb:
        [waiting, *_] = await newest_runs(kb, src["id"])
    [fid] = readings.asks
    readings.fail_in_background(fid, *OCR_MISSING)
    settled = await finish_readings(service)
    async with tool_client(engine, tenant, intake, readings, tools) as kb:
        [run, *_] = await newest_runs(kb, src["id"])
        [item] = data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert (synced["counts"]["reading"], looked, waiting["counts"]["reading"]) == (1, 0, 1), (synced, looked, waiting)
    assert (settled, item["status"]) == (1, "failed"), (settled, item)
    assert (run["counts"]["failed"], run["counts"]["reading"]) == (1, 0), run["counts"]


async def test_a_reading_that_fails_after_the_sync_is_listed_in_that_run_s_errors_with_no_text(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: a late unreadable file moves the run to Failed 1 and leaves the run's errors empty, so the run sheet
    says "No errors in this run" and never says "No readable text", as the document's own page does."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, fid = await waiting_scan(client, readings)
        assert await reading_failed(client, tenant, fid) == 1
        [run, *_] = await newest_runs(client, src["id"])
        sheet = data(await client.get(f"/v1/sync-runs/{run['id']}"))
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert sheet["counts"]["failed"] == 1 and item["errorClass"] == "no_text", (sheet["counts"], item)
    listed = [(e.get("itemId"), e.get("errorClass")) for e in sheet["errors"]]
    assert listed == [(item["id"], "no_text")], sheet["errors"]
