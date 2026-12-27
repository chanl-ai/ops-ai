"""What a sync run says of its work, by failure mode: a title rule judged on the file's name alone, a pushed item's run
recorded as a manual sync, a late reading's model spend put on a run that has not started or lost as a run ends, and a
document that was indexed reported as an error because its page picture could not be held."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import FilesServiceIntake, KnowledgeFiles
from ops_kb.store import KnowledgeStore

from .conftest import kb_client, run_end, sync_run
from .files_fake import FakeFilesService
from .pdfs import RATES, policy_pdf
from .readings_fake import LocalReadings, NoWords
from .test_add_existing_files import Drawn, add, stored
from .test_bases_and_sources import data
from .test_failed_document_shown_everywhere import reading_event
from .test_item_text import DIAGRAM, PDF_READER, review_pdf
from .test_likely_questions import SECTIONS, Ai
from .test_readings import documents
from .test_sync import file_source, upload
from .test_written_sources import ITEM, written_source


def title_rule(kind: str, value: str) -> dict[str, Any]:
    return {"rules": [{"id": "r1", "kind": kind, "field": "title", "value": value}]}


async def titles(client: httpx.AsyncClient, source_id: str) -> list[str]:
    return [i["title"] for i in data(await client.get(f"/v1/sources/{source_id}/items"))["data"]]


@pytest.mark.parametrize(("value", "indexed_first"), [("wires", True), ("handbook", False)], ids=["name", "title"])
async def test_an_include_rule_takes_in_a_file_whose_name_or_title_matches(
    client: httpx.AsyncClient, value: str, indexed_first: bool
) -> None:
    """The file name keeps a document already indexed under another title; the title takes in a new file."""
    src = await file_source(client)
    await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS))
    if indexed_first:
        await sync_run(client, src["id"])
    data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("include", value)))
    run = await sync_run(client, src["id"])
    kept = await titles(client, src["id"])
    assert (run["counts"]["excluded"], kept) == (0, ["Payments handbook"]), (run["counts"], run["log"], kept)


async def test_an_exclude_rule_on_the_title_leaves_a_file_out_at_every_sync(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """One document already indexed and two new files: one the title leaves out once it is read, one its own name
    leaves out, which is never read."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS))
        await sync_run(client, src["id"])
        assert await titles(client, src["id"]) == ["Payments handbook"]
        data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("exclude", "handbook")))
        await upload(client, src["id"], "cards.pdf", policy_pdf("Cards handbook", SECTIONS))
        named = await upload(client, src["id"], "handbook-loans.pdf", policy_pdf("Loan terms", SECTIONS))
        syncs: list[tuple[int, list[str], list[str]]] = []
        for _ in range(2):
            run = await sync_run(client, src["id"])
            out = sorted(line.split(":")[0] for line in run["log"] if "title contains" in line)
            syncs.append((run["counts"]["excluded"], out, await titles(client, src["id"])))
    assert syncs == [(3, ["cards.pdf", "handbook-loans.pdf", "wires.pdf"], [])] * 2, syncs
    assert named["fileId"] not in readings.asks, "a file its name leaves out is never read"


async def test_a_file_whose_reading_ends_late_is_left_out_by_its_title_then(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("exclude", "handbook")))
        fid = (await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS)))["fileId"]
        readings.pending[fid] = 1
        run = await sync_run(client, src["id"])
        assert run["counts"]["reading"] == 1, run
        await reading_event(client, tenant, "reading.finished", fid)
        after = data(await client.get(f"/v1/sync-runs/{run['id']}"))
        left = await titles(client, src["id"])
    counted = {k: after["counts"].get(k) for k in ("reading", "excluded", "upserted")}
    assert (left, counted) == ([], {"reading": 0, "excluded": 1, "upserted": 0}), (left, after)
    assert any(line.startswith("wires.pdf:") and "title contains" in line for line in after["log"]), after["log"]


async def test_a_new_version_still_being_read_is_not_judged_by_the_title_of_the_one_before(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A rule matches the title of the version that answers, and the next one, titled otherwise, is still being read:
    the document stays until the new title is read, and then too."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS))
        await sync_run(client, src["id"])
        fid = (await upload(client, src["id"], "wires.pdf", policy_pdf("Wire rules", SECTIONS)))["fileId"]
        readings.pending[fid] = 2
        await sync_run(client, src["id"])
        data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("exclude", "handbook")))
        await sync_run(client, src["id"])
        during = await titles(client, src["id"])
        await reading_event(client, tenant, "reading.finished", fid)
        after = await titles(client, src["id"])
    assert (during, after) == (["Payments handbook"], ["Wire rules"]), (during, after)


async def test_a_pushed_items_run_says_it_was_pushed(client: httpx.AsyncClient) -> None:
    _, src = await written_source(client)
    data(await client.post(f"/v1/sources/{src['id']}/items", json=ITEM))
    [run] = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert run["counts"]["upserted"] == 1, run
    assert run["trigger"] == "pushed", run


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_sync_that_joins_a_waiting_pushed_run_gives_it_its_own_trigger(
    engine: AsyncEngine, tenant: str
) -> None:
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant) as client:
        _, src = await written_source(client)
        # Another run holds the source, so the push and then the sync wait.
        assert await store.claim(tenant, src["id"], owner="lease_other", seconds=60)
        try:
            pushed = data(await client.post(f"/v1/sources/{src['id']}/items", json=ITEM), 202)["run"]
            joined = data(await client.post(f"/v1/sources/{src['id']}/sync"), 202)
        finally:
            await store.release(tenant, src["id"], owner="lease_other")
        await run_end(client, joined)
    assert joined["id"] == pushed["id"], (pushed, joined)
    assert (pushed["trigger"], joined["trigger"]) == ("pushed", "manual"), (pushed, joined)


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_late_readings_spend_is_not_put_on_a_run_still_queued(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A document read within its sync keeps no run of its own. More of it is described later, while the next sync
    waits for the source: the model calls belong to the run that read the document."""
    ai, intake = Ai(), KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake, engine=NoWords())
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant, files=intake, readings=readings, ai_clients=ai) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["structure", "faq"]}}))
        data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        await upload(client, src["id"], "review.pdf", review_pdf())
        read = await run_end(client, data(await client.post(f"/v1/sources/{src['id']}/sync"), 202))
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        assert item["status"] == "indexed", item
        ai.asked.clear()
        # Another run holds the source, so the next sync stays queued.
        assert await store.claim(tenant, src["id"], owner="lease_other", seconds=60)
        try:
            queued = data(await client.post(f"/v1/sources/{src['id']}/sync"), 202)
            readings.described, readings.kept = {2: DIAGRAM}, {}
            said = {"fileId": item["fileId"], "readerVersion": PDF_READER, "redescribed": True,
                    "settingsKey": f"auto:eng:p-{src['sensitivity']}"}  # fmt: skip
            event = {"name": "reading.finished", "key": "described-1", "teamId": DEV_TEAM, "payload": said}
            sent = await client.post("/v1/events", json=event, headers=documents(tenant))
            assert sent.json()["data"]["items"] == 1 and ai.asked, (sent.text, ai.asked)
            did, waits = [data(await client.get(f"/v1/sync-runs/{r['id']}")) for r in (read, queued)]
        finally:
            await store.release(tenant, src["id"], owner="lease_other")
        await run_end(client, queued)
    assert waits["status"] == "queued", waits
    late = did["counts"].get("modelCalls", 0) - read["counts"].get("modelCalls", 0)
    assert (late, waits["counts"].get("modelCalls", 0)) == (len(ai.asked), 0), (did["counts"], waits["counts"])


class _HeldFile(LocalReadings):
    """Answers for the file `held` only once `release` is set; `asked` says its sync has got to it."""

    def __init__(self, intake: KnowledgeFiles) -> None:
        super().__init__(intake)
        self.held = ""
        self.asked, self.release = asyncio.Event(), asyncio.Event()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if file_id == self.held:
            self.asked.set()
            await self.release.wait()
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


@pytest.mark.usefixtures("no_sync_wait")
async def test_spend_added_to_a_sync_still_running_is_kept_when_it_ends(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The first file's reading ends, and its questions are written, while the sync that left it reading is still on
    the second file."""
    ai, intake = Ai(), KnowledgeFiles(tmp_path)
    readings = _HeldFile(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings, ai_clients=ai) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["structure", "faq"]}}))
        data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        first = (await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", SECTIONS)))["fileId"]
        readings.held = (await upload(client, src["id"], "rates.pdf", RATES))["fileId"]
        readings.pending[first] = 1
        run = data(await client.post(f"/v1/sources/{src['id']}/sync"), 202)
        await asyncio.wait_for(readings.asked.wait(), 30)
        try:
            assert await reading_event(client, tenant, "reading.finished", first) == 1
            late = len(ai.asked)
        finally:
            readings.release.set()
        ended = await run_end(client, run)
    assert late and ended["status"] == "success", (late, ended)
    assert ended["counts"].get("modelCalls", 0) == len(ai.asked), (late, ai.asked, ended["counts"])


class _NoHolds(FakeFilesService):
    """A files-service that stops answering when asked to hold one of `drawings`, after serving everything else."""

    down = False
    drawings: dict[str, str]

    def handle(self, request: httpx.Request) -> httpx.Response:
        holds = [f"/v1/files/{d}/references" for d in self.drawings.values()]
        if self.down and request.method == "POST" and request.url.path in holds:
            raise httpx.ConnectError("files-service did not answer", request=request)
        return super().handle(request)


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_document_indexed_without_its_page_picture_is_no_error_and_gets_the_picture_later(
    engine: AsyncEngine, tenant: str
) -> None:
    fake = _NoHolds()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = Drawn(intake, fake, files)
    fake.drawings, fake.down = readings.drawings, True
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        fid = await stored(fake, files, tenant, "rates.pdf", RATES)
        data(await add(client, src["id"], fid))
        run: dict[str, Any] = data(await client.post(f"/v1/sources/{src['id']}/sync"), 202)
        # Until the run ends, or its first try has failed and it waits for the next.
        for _ in range(500):
            run = data(await client.get(f"/v1/sync-runs/{run['id']}"))
            if run["status"] not in ("queued", "running") or run.get("nextTryAt"):
                break
            await asyncio.sleep(0.02)
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        fake.down = False
        await run_end(client, data(await client.post(f"/v1/sources/{src['id']}/sync"), 202))
    assert item["status"] == "indexed", item
    assert (run["status"], run["counts"].get("upserted"), run["errors"]) == ("success", 1, []), run
    assert fake.references.get(readings.drawings[fid]) == {("source", src["id"])}, fake.references
