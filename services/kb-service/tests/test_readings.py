"""File sources indexed from documents-service's readings, by failure mode: a scanned PDF still indexing empty; a scan
holding up the sync, or its item never indexed once the reading ends (the event lost or never sent); documents-service
down failing the sync; a full re-index reading the file's bytes again; an event from another team settling this
team's items; a reading that failed in the background asked for again (documents-service then reads it afresh, and the
two services loop) instead of failing its item with the reason; and a filled form's typed values staying unsearchable.
Readings are made by the one reader in this process (readings_fake.LocalReadings), so each test splits the reading a
real documents-service gives."""

from __future__ import annotations

import inspect
import io
import shutil
from typing import Any

import httpx
import pytest
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer
from ops_identity.fastapi import DEV_TEAM
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_ingest.reading import read
from ops_kb.agents import StaticAgents
from ops_kb.files import KnowledgeFiles
from ops_kb.readings import DocumentsReadings, ReadingAnswer, parsed_of
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import ItemRow
from ops_store import isolation

from .conftest import kb_client, read_waiting, readings_indexed, sync_run
from .pdfs import RATES, policy_pdf, scanned_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_likely_questions import SECTIONS, Ai
from .test_retrieval import ask
from .test_sync import file_source, shown_reason, upload

requires_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not on PATH")


def documents(tenant: str, team: str = DEV_TEAM, scopes: tuple[str, ...] = ("events:emit",)) -> dict[str, str]:
    token = service_token(
        dev_service_signer(), service="documents", audience="kb", tenant_id=tenant, ttl_s=TEST_TOKEN_TTL_S,
        scopes=list(scopes), team_id=team,
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


async def read_event(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, event: dict[str, Any], *, wait: bool = True
) -> int:
    """documents-service's event, and the jobs it queued run to their end unless `wait` is off; how many documents
    it queued."""
    sent = await client.post("/v1/events", json=event, headers=documents(tenant))
    assert sent.status_code == 202, sent.text
    if wait:
        await readings_indexed(engine, tenant)
    return int(sent.json()["data"]["queued"])


async def base_with(client: httpx.AsyncClient, *files: tuple[str, bytes]) -> tuple[dict[str, Any], dict[str, Any]]:
    src = await file_source(client)
    body = {"name": "Lending", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    for name, pdf in files:
        await upload(client, src["id"], name, pdf)
    return src, kb


def filled_form() -> bytes:
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=LETTER)
    canvas.drawString(50, 700, "Member enrolment form")
    canvas.drawString(50, 660, "Policy number:")
    canvas.acroForm.textfield(name="policy_number", value="PL-90385217", x=160, y=656, width=200, height=16)  # pyright: ignore[reportUnknownMemberType]
    canvas.showPage()
    canvas.save()
    return out.getvalue()


@requires_tesseract
async def test_a_scanned_pdf_is_searchable_and_its_item_says_ocr_read_it(client: httpx.AsyncClient) -> None:
    src, kb = await base_with(client, ("scan.pdf", scanned_pdf()))
    run = await sync_run(client, src["id"])
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    answer = await ask(client, kb["id"], "What is the late payment fee?")
    assert (run["counts"]["upserted"], item["status"]) == (1, "indexed"), (run, item)
    assert "Page 1 was read from the page picture" in (item["warning"] or ""), item
    assert answer["citations"] and answer["citations"][0]["page"] == 1, answer


async def test_a_scan_being_read_does_not_hold_up_the_sync_and_is_indexed_on_its_event(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, kb = await base_with(client, ("rates.pdf", RATES))
        fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
        readings.pending[fid] = 1
        run = await sync_run(client, src["id"])
        waiting = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        event = {
            "name": "reading.finished",
            "key": f"reading.finished:{fid}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": fid},
        }
        other = await client.post(
            "/v1/events", json={**event, "teamId": "team_other"}, headers=documents(tenant, "team_other")
        )
        done = await read_event(client, engine, tenant, event)
        again = await read_event(client, engine, tenant, event)
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        answer = await ask(client, kb["id"], "five-year fixed mortgage rate for insured borrowers")
    assert (run["counts"]["reading"], waiting["status"]) == (1, "processing"), (run, waiting)
    assert other.json()["data"]["queued"] == 0, "another team's event settles none of this team's items"
    assert (done, again) == (1, 0) and (item["status"], item["version"]) == ("indexed", "v1"), item
    assert answer["citations"], answer


async def test_an_item_whose_event_never_came_is_indexed_by_the_schedule(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("rates.pdf", RATES))
        readings.down = True
        run = await sync_run(client, src["id"])
        readings.down = False
        before = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    assert (run["status"], run["counts"]["reading"], before["status"]) == ("success", 1, "processing"), run
    service = KnowledgeService(
        KnowledgeStore(engine), intake, HybridRetriever(engine), StaticAgents(), readings=readings
    )
    assert await read_waiting(service) == 1
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    assert item["status"] == "indexed", item


OCR_MISSING = ("ocr_unavailable", "OCR not installed: OCR needs the tesseract binary on PATH")


async def waiting_scan(client: httpx.AsyncClient, readings: LocalReadings) -> tuple[dict[str, Any], str]:
    """A file source whose one file is still reading after its sync, then failed by documents-service's queue."""
    src, _ = await base_with(client, ("scan.pdf", RATES))
    fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
    readings.pending[fid] = 1
    await sync_run(client, src["id"])
    readings.fail_in_background(fid, *OCR_MISSING)
    return src, fid


def failed_for_want_of_ocr(item: dict[str, Any]) -> bool:
    return item["status"] == "failed" and shown_reason(item, str(item.get("path") or "scan.pdf"))


async def test_a_failed_reading_event_fails_its_item_with_the_reason_and_asks_nothing_again(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, fid = await waiting_scan(client, readings)
        asked = len(readings.asks)
        event = {
            "name": "reading.failed",
            "key": f"reading.failed:{fid}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": fid},
        }
        done = await read_event(client, engine, tenant, event)
        again = await read_event(client, engine, tenant, event)
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        viewed = data(await client.get(f"/v1/items/{item['id']}"))
    assert (done, again) == (1, 0), (done, again)
    assert failed_for_want_of_ocr(item) and viewed["reading"] is None, (item, viewed.get("reading"))
    assert len(readings.asks) == asked, "settling or viewing a failed item must not ask for its reading again"


async def test_the_schedule_fails_an_item_whose_reading_failed_once_and_asks_nothing_again(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await waiting_scan(client, readings)
    asked = len(readings.asks)
    service = KnowledgeService(
        KnowledgeStore(engine), intake, HybridRetriever(engine), StaticAgents(), readings=readings
    )
    passes = [await read_waiting(service), await read_waiting(service)]
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    assert passes == [1, 0] and failed_for_want_of_ocr(item), (passes, item)
    assert len(readings.asks) == asked, "the schedule must read a failed reading as it is, not ask for it again"


async def test_a_full_reindex_splits_the_stored_reading_without_reading_the_file(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    reads: list[str] = []
    real = intake.read

    async def counted(tenant: str, team: str, file_id: str) -> tuple[str, str, bytes]:
        reads.append(file_id)
        return await real(tenant, team, file_id)

    intake.read = counted  # type: ignore[method-assign]
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("rates.pdf", RATES))
        added = len(reads)  # the folder store reads a file once to name it when it is added
        await sync_run(client, src["id"])
        full = await sync_run(client, src["id"], json={"full": True})
    assert full["counts"]["upserted"] == 1 and len(reads) - added == 1, (full, reads)


async def test_a_filled_forms_typed_value_is_searchable(client: httpx.AsyncClient) -> None:
    src, kb = await base_with(client, ("enrolment.pdf", filled_form()))
    await sync_run(client, src["id"])
    answer = await ask(client, kb["id"], "policy_number PL-90385217")
    assert answer["citations"] and "PL-90385217" in answer["citations"][0]["snippet"], answer


async def test_a_reading_two_workers_settle_at_once_is_indexed_once(
    engine: AsyncEngine, tenant: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("rates.pdf", RATES))
        fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
        readings.pending[fid] = 1
        await sync_run(client, src["id"])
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
        item = (await store.items(tenant, source_ids=[src["id"]]))[0]
    assert settled == [1, 0] and (item.status, item.version) == ("indexed", 1), (settled, item.status, item.version)


@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("file_unavailable", ["could not be fetched from storage"]),
        # A reading the converter turned away three times: the item is all a person sees, and nothing asks again.
        ("converter_busy", ["busy", "retry failed"]),
    ],
)
async def test_a_failed_reading_shows_fixed_words_never_the_readers_path(
    engine: AsyncEngine, tenant: str, tmp_path: Any, code: str, said: list[str]
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("rates.pdf", RATES))
        fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
        readings.pending[fid] = 1
        await sync_run(client, src["id"])
        readings.fail_in_background(fid, code, "/srv/blobs/team_ops/q3-loan-notes.pdf: no such file")
        event = {
            "name": "reading.failed",
            "key": f"reading.failed:{fid}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": fid},
        }
        await read_event(client, engine, tenant, event)
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        viewed = data(await client.get(f"/v1/items/{item['id']}"))
    shown = f"{item.get('error')} {viewed}"
    error = str(item.get("error"))
    assert item["status"] == "failed" and all(w in error.lower() for w in said), f"{code} shows {error!r}"
    assert error != "The file could not be read.", f"{code} fell through to the words for an unknown reason"
    assert "/srv/blobs" not in shown and "q3-loan-notes" not in shown, shown


@pytest.mark.parametrize("method", ["reading", "reading_now"])
def test_the_fake_readings_take_the_arguments_the_real_client_takes(method: str) -> None:
    """The service passes the same arguments to either; a fake that took fewer would hide a TypeError in production."""
    real = inspect.signature(getattr(DocumentsReadings, method)).parameters
    assert list(inspect.signature(getattr(LocalReadings, method)).parameters) == list(real)


async def test_the_model_spend_of_a_reading_no_run_counted_is_still_on_a_run_the_person_sees(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """An item left reading before items kept their run (reading_run is null) settles when its reading ends, and the
    questions the model wrote for it were paid for: the source's runs must say so, as a counted reading's do."""
    ai = Ai()
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings, ai_clients=ai) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["structure", "faq"]}}))
        body = {"name": "Wires", "owner": "james@harborpine.example", "sourceIds": [src["id"]]}
        data(await client.post("/v1/knowledge-bases", json=body), 201)
        # Approved before any file is added, so the source's one run is the sync that leaves the file reading.
        data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", SECTIONS))
        fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
        readings.pending[fid] = 1
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        store = KnowledgeStore(engine)
        with isolation.scope(tenant, DEV_TEAM):
            (item,) = await store.items(tenant, source_ids=[src["id"]])
            await store.update_item(tenant, item.id, {"reading_run": None})
        event = {"name": "reading.finished", "key": f"reading.finished:{fid}", "teamId": DEV_TEAM,
                 "payload": {"fileId": fid}}  # fmt: skip
        done = await read_event(client, engine, tenant, event)
        runs = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert done == 1 and ai.asked, (done, ai.asked)
    spent = [r["counts"].get("modelCalls", 0) for r in runs]
    assert sum(spent) == len(ai.asked), f"{len(ai.asked)} model calls were made; the runs record {spent}"


# A form's fields: the values typed into a fillable form are source fields, so a metadata mapping can read them.


def claim_form() -> bytes:
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=LETTER)
    canvas.drawString(50, 700, "Motor claim form")
    canvas.drawString(50, 660, "Policy number:")
    canvas.acroForm.textfield(name="PolicyNumber", value="MC-55820713", x=160, y=656, width=200, height=16)  # pyright: ignore[reportUnknownMemberType]
    canvas.drawString(50, 630, "Vehicle:")
    canvas.acroForm.textfield(name="Vehicle", value="Delivery van", x=160, y=626, width=200, height=16)  # pyright: ignore[reportUnknownMemberType]
    canvas.showPage()
    canvas.save()
    return out.getvalue()


async def test_a_forms_values_are_offered_as_source_fields(client: httpx.AsyncClient) -> None:
    body = {
        "type": "file",
        "name": "Claim forms",
        "collection": "Claims",
        "owner": "james@harborpine.example",
        "metadataMapping": [{"key": "policy", "from": "field:PolicyNumber"}],
    }
    src = data(await client.post("/v1/sources", json=body), 201)
    kb = data(
        await client.post(
            "/v1/knowledge-bases",
            json={"name": "Claims", "owner": "james@harborpine.example", "sourceIds": [src["id"]]},
        ),
        201,
    )
    await upload(client, src["id"], "motor-claim.pdf", claim_form())
    data(await client.post(f"/v1/sources/{src['id']}/sync"))

    async def found(**extra: Any) -> list[str]:
        asked = {"kbIds": [kb["id"]], "question": "PolicyNumber MC-55820713", **extra}
        return [p["snippet"] for p in data(await client.post("/v1/knowledge-bases/search", json=asked))["passages"]]

    def policy_is(value: str) -> dict[str, Any]:
        return {"match": "all", "conditions": [{"key": "policy", "op": "is", "value": value}]}

    assert await found(), "the form's passage is searchable before any condition"
    mine = await found(filters=policy_is("MC-55820713"))
    assert mine and "MC-55820713" in mine[0], "the form's policy number is its passage's `policy`"
    assert await found(filters=policy_is("MC-00000000")) == [], "another policy's condition finds nothing"

    made = read(claim_form(), filename="motor-claim.pdf")
    answer = ReadingAnswer(status="done", readerVersion=made.reader_version, facts=made.facts, pages=made.pages)
    assert parsed_of(answer).source.fields["PolicyNumber"] == "MC-55820713"
    sent = parsed_of(answer, fields={"PolicyNumber": "CALLER"}).source.fields
    assert (sent["PolicyNumber"], sent["Vehicle"]) == ("CALLER", "Delivery van"), "a field the caller sends wins"
