"""A base whose only document failed, by failure mode: the base header saying "Never indexed" beside a failed document,
the Documents badge counting 0 while the table lists the failed document, and a reading that fails in the background
leaving the base header and counts out of step with the document row that shows the reason, and the source page
judging the base's health without its counts; and the same rules misfiring on a document that has not failed (one still
reading, one skipped as a copy). The reason itself is held by test_sync.py and test_readings.py; these tests hold that
the base says the same thing as the document.

A reading that ends failed after its sync ended is held the same way by the source row and the index job: the source
reading Healthy beside a failed document, the job keeping the sync's own counts (Failed 0, the document still Reading),
the same event counted twice, an event that lands before the sync's run is recorded, two failures at once, a late
failure counted on an older run than the newest sync, and a settings rebuild still running when its read fails."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .pdfs import HARDSHIP, RATES, blank_scan_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_cleaning import PAGE, html_file, source_in
from .test_readings import OCR_MISSING, base_with, documents, waiting_scan
from .test_rebuild import finished
from .test_sync import file_source, upload


async def base_with_a_failed_scan(client: httpx.AsyncClient) -> str:
    src = await file_source(client)
    body = {"name": "Teller", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "scan.pdf", blank_scan_pdf())
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert run["counts"]["failed"] == 1, run
    return str(kb["id"])


async def test_a_base_whose_only_document_failed_does_not_say_never_indexed(client: httpx.AsyncClient) -> None:
    """fails-when: the base header says "Never indexed" (health "never") while its one document is failed."""
    kb = data(await client.get(f"/v1/knowledge-bases/{await base_with_a_failed_scan(client)}"))
    assert kb["health"] != "never" and "Never indexed" not in kb["healthReasons"], kb["healthReasons"]
    assert any("failed" in reason for reason in kb["healthReasons"]), kb["healthReasons"]


async def test_the_documents_badge_counts_what_the_documents_table_lists(client: httpx.AsyncClient) -> None:
    """fails-when: the base's stats.documents is 0 while the documents list holds the failed document."""
    kb_id = await base_with_a_failed_scan(client)
    table = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))
    kb = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    assert kb["stats"]["documents"] == table["pagination"]["total"] == 1, (kb["stats"], table["pagination"])


async def test_the_source_page_gives_a_base_with_a_failed_document_the_health_the_base_gives(
    client: httpx.AsyncClient,
) -> None:
    """fails-when: the source page's Used by row judges the base without its counts and says "never" for a base
    whose only document failed, while the base itself says "degraded"."""
    kb = data(await client.get(f"/v1/knowledge-bases/{await base_with_a_failed_scan(client)}"))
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


async def reading_failed(client: httpx.AsyncClient, tenant: str, file_id: str) -> int:
    """documents-service's reading.failed event for a file; the number of items it settled."""
    event = {
        "name": "reading.failed",
        "key": f"reading.failed:{file_id}",
        "teamId": DEV_TEAM,
        "payload": {"fileId": file_id},
    }
    return int(data(await client.post("/v1/events", json=event, headers=documents(tenant)), 202)["items"])


async def overview(client: httpx.AsyncClient) -> dict[str, Any]:
    """The one base's overview: its health, its Recent index jobs and the source row beside them."""
    [row] = data(await client.get("/v1/knowledge-bases"))["data"]
    return data(await client.get(f"/v1/knowledge-bases/{row['id']}"))


async def newest_runs(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    return data(await client.get(f"/v1/sources/{source_id}/runs"))["data"]


async def test_a_reading_that_fails_after_the_sync_moves_from_reading_to_failed_on_the_index_job(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: after documents-service reports a reading failed, Recent index jobs still shows the sync's own
    counts (Failed 0, the document counted as reading) beside the document's failed row."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        _, fid = await waiting_scan(client, readings)
        assert await reading_failed(client, tenant, fid) == 1
        [job, *_] = (await overview(client))["jobs"]
    assert (job["failed"], job.get("reading"), job["status"]) == (1, 0, "failed"), job


async def test_a_source_with_a_reading_that_failed_after_the_sync_reads_degraded_until_the_document_is_read(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: the source row says Healthy (it judges only its sync) while its base says Degraded for the same
    failed document; or it says Failing, though its sync ran; or it stays Degraded once a clean copy is indexed.
    Reading is not failing: the row holds Healthy until the reading ends."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, fid = await waiting_scan(client, readings)
        waiting = (await overview(client))["attached"][0]["source"]
        assert await reading_failed(client, tenant, fid) == 1
        failed = await overview(client)
        # The fix the failed row asks for: a clean copy under the same name, read by the next sync.
        await upload(client, src["id"], "scan.pdf", HARDSHIP)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        fixed = await overview(client)
    assert waiting["health"]["state"] == "healthy", waiting["health"]
    row = failed["attached"][0]["source"]
    assert (row["health"]["state"], row["itemsFailed"], row["health"]["failedRuns"]) == ("degraded", 1, 0), row
    assert "failingSince" not in row["health"] and failed["health"] == "degraded", (row["health"], failed["health"])
    assert (fixed["attached"][0]["source"]["health"]["state"], fixed["health"]) == ("healthy", "healthy"), fixed


async def test_the_same_failed_reading_event_twice_counts_once(engine: AsyncEngine, tenant: str, tmp_path: Any) -> None:
    """fails-when: the sync's run does not change for the first event (Failed 0), or the event arriving again counts
    the failure a second time (Failed 2, Reading -1)."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, fid = await waiting_scan(client, readings)
        settled = [await reading_failed(client, tenant, fid), await reading_failed(client, tenant, fid)]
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


async def test_a_reading_that_fails_before_the_sync_records_its_run_is_counted_in_that_run(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: the failure arrives while the sync is still reading its other files, when no run row exists to
    move it on, and the run recorded a moment later still says Reading 1, Failed 0."""
    intake = KnowledgeFiles(tmp_path)
    readings = HoldsTheSecondFile(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        sync = asyncio.create_task(client.post(f"/v1/sources/{src['id']}/sync"))
        try:
            await asyncio.wait_for(readings.second_asked.wait(), 30)
            assert readings.first is not None
            readings.fail_in_background(readings.first, *OCR_MISSING)
            assert await reading_failed(client, tenant, readings.first) == 1
        finally:
            readings.release.set()
        data(await asyncio.wait_for(sync, 30))
        [run, *_] = await newest_runs(client, src["id"])
    counts = run["counts"]
    assert (counts["failed"], counts["reading"], counts["upserted"]) == (1, 0, 1), counts


async def test_two_readings_of_one_sync_failing_at_once_are_both_counted(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: two events settle two items of one run together and each moves the count from the number it read,
    so one failure is lost (Failed 1, Reading 1)."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        fids = sorted(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"])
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


async def test_a_reading_a_newer_sync_asked_for_again_is_counted_on_the_newer_run_only(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: the document waits on two runs' Reading 1 and the failure is counted on the older one, on both
    (Failed 2 for one document), or on neither."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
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
    failure that lands in between is lost and the finished run says Reading 1, Failed 0."""
    intake = KnowledgeFiles(tmp_path)
    readings = HoldsTheSecondFile(intake, armed=False)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("scan.pdf", RATES))
        data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "off"}}))
        await upload(client, src["id"], "hardship.pdf", HARDSHIP)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        readings.armed = True
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"ocr": "always"}}))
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
