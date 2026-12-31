"""Documents indexed by a job once their file was read, by failure mode: the event call held until the document is
indexed, and a sync waiting behind documents; the same event twice paying for a document twice; a page described
while the document is indexed never reaching search; a worker lost on a document, or a document longer than its
worker's lease, indexed twice or never; an outage using up the document's tries; a document that cannot be indexed
tried for ever, or failed with no reason; one that stops each worker taken again by the next; and a deleted source
leaving its jobs."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_contracts import readings as readings_contract
from ops_identity.fastapi import DEV_TEAM
from ops_kb import jobs as kb_jobs
from ops_kb.files import KnowledgeFiles
from ops_kb.reading_jobs import READING_JOB
from ops_kb.schedule import queue_readings
from ops_kb.service import TRIES
from ops_kb.store.knowledge import heartbeats
from ops_store import background

from .conftest import kb_client, readings_indexed, refreshed, sync_run
from .pdfs import HARDSHIP, RATES, policy_pdf
from .readings_fake import LocalReadings, NoWords
from .test_bases_and_sources import data
from .test_durable_jobs import WAIT_S, goes_quiet, jobs, set_jobs, store_client, until
from .test_item_text import DIAGRAM, PDF_READER, review_pdf
from .test_likely_questions import SECTIONS, Ai
from .test_readings import base_with, documents, read_event
from .test_retrieval import ask
from .test_sync import file_source, upload


class Settling(LocalReadings):
    """documents-service whose finished readings are handed over only while `opened`, so a test can stop a job between
    its reading and its index. `crash` is what reading one raises instead."""

    def __init__(self, intake: KnowledgeFiles, **kept: Any) -> None:
        super().__init__(intake, **kept)
        self.opened, self.held = asyncio.Event(), asyncio.Event()
        self.opened.set()
        self.crash: Exception | None = None
        self.taken: list[str] = []

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        got = await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)
        self.taken.append(file_id)
        if self.crash is not None:
            raise self.crash
        if not self.opened.is_set():
            self.held.set()
            await self.opened.wait()
        return got


def finished(file_id: str) -> dict[str, Any]:
    return {"name": "reading.finished", "key": f"reading.finished:{file_id}", "teamId": DEV_TEAM,
            "payload": {"fileId": file_id}}  # fmt: skip


async def files_of(client: httpx.AsyncClient, source_id: str) -> list[str]:
    return sorted(data(await client.get(f"/v1/sources/{source_id}"))["config"]["fileIds"])


async def items_of(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    return data(await client.get(f"/v1/sources/{source_id}/items"))["data"]


async def waiting(
    client: httpx.AsyncClient, readings: LocalReadings, *files: tuple[str, bytes]
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """A source and its base whose files are all still being read after its sync, and those files' ids."""
    src, kb = await base_with(client, *files)
    ids = await files_of(client, src["id"])
    readings.pending = dict.fromkeys(ids, 1)
    assert (await sync_run(client, src["id"]))["counts"]["reading"] == len(ids)
    return src, kb, ids


async def reading_jobs(engine: AsyncEngine, tenant: str) -> list[Any]:
    return [j for j in await jobs(engine, tenant) if j.kind == READING_JOB]


async def test_the_event_is_answered_and_another_source_syncs_while_documents_are_indexed(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = Settling(intake)
    more = [(f"terms-{n}.pdf", policy_pdf(f"Terms {n}", [("Fees", f"Fee {n} is {n}0 dollars.")])) for n in range(3)]
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _, ids = await waiting(client, readings, ("rates.pdf", RATES), *more)
        other = await file_source(client)
        await upload(client, other["id"], "hardship.pdf", HARDSHIP)
        readings.opened.clear()
        async with asyncio.timeout(WAIT_S):
            sent = [await client.post("/v1/events", json=finished(f), headers=documents(tenant)) for f in ids]
            await readings.held.wait()
            synced = await sync_run(client, other["id"])
        during = {i["status"] for i in await items_of(client, src["id"])}
        readings.opened.set()
        await readings_indexed(engine, tenant)
        after = {i["status"] for i in await items_of(client, src["id"])}
    said = [(r.status_code, r.json()["data"]["items"], r.json()["data"]["queued"]) for r in sent]
    assert said == [(202, 0, 1)] * 4, said
    assert (synced["counts"]["upserted"], during, after) == (1, {"processing"}, {"indexed"}), synced


async def test_the_same_event_twice_at_once_pays_for_the_document_once(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    ai, intake = Ai(), KnowledgeFiles(tmp_path)
    readings = Settling(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings, ai_clients=ai) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["structure", "faq"]}}))
        data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", SECTIONS))
        [fid] = await files_of(client, src["id"])
        readings.pending[fid] = 1
        await client.post(f"/v1/sources/{src['id']}/sync")
        readings.opened.clear()
        await asyncio.gather(*(read_event(client, engine, tenant, finished(fid), wait=False) for _ in range(3)))
        await asyncio.wait_for(readings.held.wait(), WAIT_S)
        readings.opened.set()
        await readings_indexed(engine, tenant)
        [item] = await items_of(client, src["id"])
        paid = len(ai.asked)
        again = await read_event(client, engine, tenant, finished(fid))
    assert (item["status"], item["version"], len(await reading_jobs(engine, tenant))) == ("indexed", "v1", 1), item
    assert paid and (again, len(ai.asked), readings.taken) == (0, paid, [fid]), (again, len(ai.asked), readings.taken)


async def test_a_page_described_while_the_document_is_indexed_again_still_reaches_search(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """documents-service describes the page twice. The second description arrives while the job of the first holds the
    earlier reading, so only a job of its own brings it."""
    intake = KnowledgeFiles(tmp_path)
    readings = Settling(intake, engine=NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, kb = await base_with(client, ("review.pdf", review_pdf()))
        await sync_run(client, src["id"])
        [item] = await items_of(client, src["id"])
        settings = f"auto:eng:p-{src['sensitivity']}"

        async def described(times: int, text: str) -> int:
            readings.described = {2: text}
            readings.kept = {}
            await readings.reading(tenant, DEV_TEAM, item["fileId"], ocr="auto")
            said = {"fileId": item["fileId"], "readerVersion": PDF_READER, "settingsKey": settings, "redescribed": True}
            key = readings_contract.event_key(
                readings_contract.FINISHED, digest=item["digest"], reader_version=PDF_READER, settings_key=settings,
                file_id=item["fileId"], described=times,
            )  # fmt: skip
            event = {"name": readings_contract.FINISHED, "key": key, "teamId": DEV_TEAM, "payload": said}
            return await read_event(client, engine, tenant, event, wait=False)

        readings.opened.clear()
        first = await described(1, DIAGRAM)
        await asyncio.wait_for(readings.held.wait(), WAIT_S)
        second = await described(2, "A lighthouse beside the harbour wall, drawn in blue.")
        readings.opened.set()
        await readings_indexed(engine, tenant)
        answer = await ask(client, kb["id"], "lighthouse beside the harbour wall")
    assert (first, second) == (1, 1), (first, second)
    assert any("lighthouse" in c["snippet"] for c in answer["citations"]), answer


async def test_a_document_whose_worker_was_lost_is_indexed_once_by_another(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    intake = KnowledgeFiles(tmp_path)
    quiet = Settling(intake)
    async with kb_client(engine, tenant, files=intake, readings=quiet) as a:
        src, _, [fid] = await waiting(a, quiet, ("rates.pdf", RATES))
        quiet.opened.clear()
        await read_event(a, engine, tenant, finished(fid), wait=False)
        await asyncio.wait_for(quiet.held.wait(), WAIT_S)
        await goes_quiet(engine, tenant, monkeypatch)
        async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as b:
            await readings_indexed(engine, tenant)
            done = await items_of(b, src["id"])
            quiet.opened.set()
            # The woken worker has its reading; it gets a second to write what it must not.
            await asyncio.sleep(1)
            assert await items_of(b, src["id"]) == done, "the worker that lost the job wrote the document"
            [run, *_] = data(await b.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert [(i["status"], i["version"]) for i in done] == [("indexed", "v1")], done
    assert (run["counts"]["upserted"], run["counts"]["reading"]) == (1, 0), run["counts"]


async def test_a_document_that_takes_longer_than_the_lease_stays_with_its_worker(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = Settling(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, *_ = await waiting(client, readings, ("rates.pdf", RATES))
    service = store_client(engine, tenant, intake)
    service.readings = readings
    one, two = (kb_jobs.readers(service, beats=heartbeats(engine)) for _ in range(2))
    for runner in (one, two):
        runner.jobs.ttl, runner.renew_s = 3.0, 0.5
    readings.opened.clear()
    async with background.supervisor():
        await queue_readings(service)
        assert await one.pump() == 1
        # Past the lease, which only its renewals keep.
        for _ in range(10):
            await asyncio.sleep(0.5)
            assert await two.pump() == 0, "a second worker took a job its first worker still runs"
        readings.opened.set()
        await one.drain()
    [job] = await reading_jobs(engine, tenant)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        [item] = await items_of(client, src["id"])
    assert (job.status, job.generation, item["status"], item["version"]) == ("done", 1, "indexed", "v1"), (job, item)


async def test_an_outage_uses_none_of_the_documents_tries(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kb_jobs, "READING_WAITS_S", (0.0,))
    intake = KnowledgeFiles(tmp_path)
    readings = Settling(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _, [fid] = await waiting(client, readings, ("rates.pdf", RATES))
        readings.crash = ConnectionError("no route to the database")
        await read_event(client, engine, tenant, finished(fid), wait=False)

        async def well_past_its_tries() -> bool:
            return len(readings.taken) > TRIES + 2

        await until("the outage is met more often than a document may fail", well_past_its_tries)
        [during] = await items_of(client, src["id"])
        readings.crash = None
        await readings_indexed(engine, tenant)
        [after] = await items_of(client, src["id"])
    assert (during["status"], after["status"]) == ("processing", "indexed"), (during, after)


async def test_a_document_that_cannot_be_indexed_is_failed_with_a_reason_and_read_on_retry(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kb_jobs, "READING_WAITS_S", (0.0,))
    intake = KnowledgeFiles(tmp_path)
    readings = Settling(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, kb, [fid] = await waiting(client, readings, ("rates.pdf", RATES))
        readings.crash = ValueError("account 4471 has no closing bracket")
        await read_event(client, engine, tenant, finished(fid))
        [failed] = await items_of(client, src["id"])
        tried = len(readings.taken)
        [job] = await reading_jobs(engine, tenant)
        readings.crash = None
        await refreshed(client, kb["id"], "retry-failed")
        [after] = await items_of(client, src["id"])
    assert (failed["status"], tried, after["status"]) == ("failed", TRIES, "indexed"), (failed, tried, after)
    assert "Retry failed" in failed["error"] and "4471" not in f"{failed} {job}", (failed, job)


async def test_a_document_that_stops_its_workers_is_failed_and_not_taken_again(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, *_ = await waiting(client, readings, ("rates.pdf", RATES))
    service = store_client(engine, tenant, intake)
    service.readings = readings
    assert await queue_readings(service) == 1
    # What the queue leaves on a job whose worker was lost too often.
    await set_jobs(engine, tenant, status="failed", lapses=5)
    passes = [await queue_readings(service), await queue_readings(service)]
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        [item] = await items_of(client, src["id"])
    assert (passes, item["status"]) == ([0, 0], "failed") and "Retry failed" in item["error"], (passes, item)


async def test_a_deleted_source_takes_its_documents_jobs_with_it(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, *_ = await waiting(client, readings, ("rates.pdf", RATES))
    service = store_client(engine, tenant, intake)
    service.readings = readings
    await queue_readings(service)
    assert len(await reading_jobs(engine, tenant)) == 1
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        assert (await client.delete(f"/v1/sources/{src['id']}")).is_success
    assert await reading_jobs(engine, tenant) == []
