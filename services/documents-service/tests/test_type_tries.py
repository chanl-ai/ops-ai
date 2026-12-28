"""Trying a document type version before it is saved (`POST /v1/document-types/{type_id}/tries` and its GET), by
failure mode:

- a try that shows on the files' own reads, or in the type's examples, template offers, price estimate, versions or
  events, or that reads a file with no entry on the audit log, or with a value in the entry;
- two starts at once that both run, or a type that cannot be tried again once its try ended;
- a value of a deleted file, or of a deleted type, left at rest or written back by a read that ends later;
- a person shown what was read, or is stored, from a file they may not read, or not told that it is left out;
- a value read from some pages of a file shown as the file's stored one, because that read is newer;
- a file whose stored read found no record shown as never read;
- a person in a team that hides personal data who starts a try, or who is shown a value of one that ran before;
- a restart that asks the model again for a file already read, or never ends the try;
- a caller who starts a try without the right to change the type, to read files or to send page images;
- a busy model that fails a file, or a file already read that is read again after the wait;
- one file that cannot be read ending the others;
- a try kept past its 30 days, however its last worker ended;
- a cost that is asked for and starts a try, or that differs from the one the try is started with;
- a cost told before a try or a test of a version that is below what its readers and judge spend, or that prices
  accurate at what fast reads spent;
- a type's read files that name one the person may not read, or one read only in part, or miss the newest.

The model is scripted by the invoice number each page prints, and is held or released by events; the job rows and the
try read one clock the test moves on."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from types import MethodType
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store import extractions
from ops_documents.store.extractions import service_outbox
from ops_documents.store.jobs import documents_jobs
from ops_documents.store.tries import TRY, TriesStore, document_type_tries, document_type_try_files
from ops_documents.tries import KEPT, Tries
from ops_service_kit.model_calls import ModelCallError
from ops_store import isolation
from ops_store.audit import AUDIT_EVENT
from ops_store.conformance import LeaseClock
from ops_store.jobs import MAX_LAPSES, QUEUED

from .conftest import OPS, Make, Service, sign_in, tenant_outbox
from .test_document_types import Prices
from .test_extractions import Floor
from .test_job_outcomes import job_of, lose_job
from .test_knowledge_file_rights import unticked, unticked_knowledge
from .test_masked_reads import Masking
from .test_pages_first import Deny
from .test_reading_jobs import lapse_leases
from .test_reads import pdf
from .test_template_suggestions import INVOICES, Reader, read_invoice
from .test_templates import INVOICE_LABELS, INVOICE_TYPE, form
from .test_type_examples import FIELDS, TYPE, correct, data, page
from .test_type_file_access import knowledge_file, leaked
from .test_typed_corrections import agents
from .test_vision_reader import Allow

TRIES = "/v1/document-types/bill/tries"
READ_FILES = "/v1/document-types/bill/read-files"
TRY_COST = "/v1/document-types/bill/try-estimate"
SSN = "123-45-6789"
# The draft tells the reader to copy the number alone, which the saved version does not.
ALONE = "Copy the invoice number alone."
DRAFT: dict[str, Any] = {"fields": FIELDS, "instructions": ALONE}
WAIT_S = 20.0


class Bills:
    """Reads a bill's number with its prefix left on, and alone when the draft says so. `asked` lists the bills it was
    asked for with the draft. The bill `hold` waits for `release`; a bill in `refuses` is refused once."""

    def __init__(self, hold: int | None = None, refuses: dict[int, ModelCallError] | None = None) -> None:
        self.hold, self.refuses = hold, refuses or {}
        self.asked: list[int] = []
        self.holding, self.release = asyncio.Event(), asyncio.Event()

    def alone(self, number: str) -> str:
        return number

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        number = next(w for w in user.split("Document:")[1].split() if w.startswith("INV-"))
        tried = ALONE in system + user
        if tried:
            n = int(number.removeprefix("INV-"))
            self.asked.append(n)
            if n == self.hold:
                self.holding.set()
                await self.release.wait()
            if n in self.refuses:
                raise self.refuses.pop(n)
        value = self.alone(number) if tried else f"no {number}"
        return {
            "invoice_no": {"value": value, "quote": f"Invoice no {number}", "page": 1},
            "payer_ssn": {"value": SSN, "quote": f"Payer SSN {SSN}", "page": 1},
        }


class LineReader(Bills):
    """Answers the draft with the number's whole line, so its answer is told from another worker's."""

    def alone(self, number: str) -> str:
        return f"Invoice no {number}"


async def bills(s: Service, c: httpx.AsyncClient, *numbers: int) -> list[str]:
    """The type `bill` saved and a file for each number."""
    data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
    return [await s.stored(page(n), name=f"bill-{n}.txt") for n in numbers]


async def start(
    c: httpx.AsyncClient, files: Sequence[str], headers: dict[str, str] = OPS, **draft: Any
) -> httpx.Response:
    return await c.post(TRIES, json={"version": {**DRAFT, **draft}, "fileIds": [*files]}, headers=headers)


async def get(c: httpx.AsyncClient, try_id: str) -> httpx.Response:
    return await c.get(f"{TRIES}/{try_id}", headers=OPS)


async def read_as_saved(c: httpx.AsyncClient, file_id: str, **asks: Any) -> str:
    asked = {"fileId": file_id, "documentTypeId": "bill", **asks}
    return str(data(await c.post("/v1/documents/extractions", json=asked, headers=OPS))["id"])


def numbers(tried: dict[str, Any]) -> dict[str, tuple[Any, Any, Any]]:
    """Each file's invoice number: (tried, stored, whether they differ)."""
    out: dict[str, tuple[Any, Any, Any]] = {}
    for f in tried["files"]:
        [record] = f["records"]
        cell = record["fields"]["invoice_no"]
        out[f["fileId"]] = (cell["value"], cell["stored"], cell["changed"])
    return out


async def at_rest(engine: AsyncEngine, tenant: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The tenant's tries and their files as the database holds them."""
    t, f = document_type_tries, document_type_try_files
    return (
        await tenant_outbox(engine, tenant, sa.select(t).where(t.c.tenant_id == tenant)),
        await tenant_outbox(engine, tenant, sa.select(f).where(f.c.tenant_id == tenant).order_by(f.c.ordinal)),
    )


async def outbox(engine: AsyncEngine, tenant: str) -> list[dict[str, Any]]:
    o = service_outbox
    q = sa.select(o.c.name, o.c.actor, o.c.payload).where(o.c.tenant_id == tenant).order_by(o.c.id)
    return await tenant_outbox(engine, tenant, q)


def on_a_clock(s: Service) -> LeaseClock:
    """One clock for the job rows and the tries, a minute ahead of the database's, which stamps a job asked for."""
    clock = LeaseClock()
    clock.advance(60)
    s.extractor.jobs.jobs.now = clock.sql
    tries = cast(Tries, cast(MethodType, s.extractor.jobs.handlers[TRY]).__self__)
    tries.clock = lambda: datetime.fromtimestamp(clock.now, UTC)
    return clock


class Counted(Reader):
    """The invoices' reader, whose calls spend more with each one."""

    async def structured(self, *args: Any, usage: Any = None, **kwargs: Any) -> Any:
        got = await super().structured(*args, **kwargs)
        if usage is not None:
            usage.input_tokens += 1000 * self.calls
            usage.output_tokens += 1000 * self.calls
        return got


async def test_a_try_leaves_nothing_but_one_audit_entry_a_file(make: Make, engine: AsyncEngine) -> None:
    model = Counted()
    s = make(model, Floor(0.5), Prices())
    base = "/v1/document-types/supplier_invoice"
    async with s.client as c:
        data(await c.post("/v1/document-types", json=INVOICE_TYPE, headers=OPS), 201)
        # Four reads of one layout, one short of the offer of a template, the last with a correction that teaches.
        reads = [await read_invoice(s, c, model, values) for values in INVOICES[:4]]
        await correct(c, reads[-1], "invoice_no", INVOICES[3]["invoice_no"])
        read = data(await c.get(f"/v1/documents/extractions/{reads[0]}", headers=OPS))["fileId"]
        fresh = await s.stored(form(INVOICES[4], INVOICE_LABELS), name="inv.pdf", mime="application/pdf")

        async def kept() -> dict[str, Any]:
            urls = {
                "the read file's reads": f"/v1/documents/extractions?fileId={read}",
                "the other file's reads": f"/v1/documents/extractions?fileId={fresh}",
                "examples": f"{base}/examples",
                "offers": f"{base}/template-offers",
                "estimate": f"{base}/versions/1/test-estimate",
                "type": base,
            }
            out = {what: data(await c.get(url, headers=OPS)) for what, url in urls.items()}
            sent = [e["name"] for e in await outbox(engine, s.tenant)]
            return {**out, "events": sorted(name for name in sent if name.startswith("extraction."))}

        before, audited = await kept(), await audits(engine, s.tenant)
        model.queue += [INVOICES[5], INVOICES[4]]
        asked = {"version": {"fields": INVOICE_TYPE["fields"]}, "fileIds": [read, fresh]}
        started = data(await c.post(f"{base}/tries", json=asked, headers=OPS), 202)
        await s.extractor.drain()
        tried = data(await c.get(f"{base}/tries/{started['id']}", headers=OPS))
        after = await kept()
        entries = [e for e in await audits(engine, s.tenant) if e not in audited]
    assert (started["status"], started["estimate"]["calls"]) == ("running", 2), started
    assert [(f["status"], len(f["records"])) for f in tried["files"]] == [("done", 1)] * 2, tried
    assert before["examples"] and before["offers"] == [] and before["events"], before
    changed = {what: (before[what], after[what]) for what in before if after[what] != before[what]}
    assert not changed, f"a try changed what is kept beside it: {changed}"
    told = sorted((e["payload"]["action"], e["payload"]["targetKind"], e["payload"]["targetId"]) for e in entries)
    assert told == [("document.read", "file", fid) for fid in sorted((read, fresh))], entries
    said = json.dumps([e["payload"] for e in entries])
    assert not [v for values in INVOICES for v in values.values() if v in said], said


async def audits(engine: AsyncEngine, tenant: str) -> list[dict[str, Any]]:
    return [e for e in await outbox(engine, tenant) if e["name"] == AUDIT_EVENT]


async def test_two_starts_at_once_give_one_try_and_the_type_is_tried_again_once_it_ends(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Bills(hold=1)
    s = make(model, Floor(0.5))
    both, save = asyncio.Barrier(2), TriesStore.start

    async def together(self: TriesStore, *args: Any) -> None:
        # Each start is past every check of its own before either writes, so only the database can refuse one.
        await both.wait()
        await save(self, *args)

    async with s.client as c:
        files = await bills(s, c, 1)
        with monkeypatch.context() as m:
            m.setattr(TriesStore, "start", together)
            starts = await asyncio.wait_for(asyncio.gather(start(c, files), start(c, files)), 30)
        assert sorted(r.status_code for r in starts) == [202, 409], [r.text for r in starts]
        while_running = await start(c, files)
        model.release.set()
        await s.extractor.drain()
        again = await start(c, files)
        await s.extractor.drain()
    assert (while_running.status_code, again.status_code) == (409, 202), (while_running.text, again.text)
    assert model.asked == [1, 1], "the refused starts read nothing"


@pytest.mark.parametrize("deleted", ["files", "type"])
async def test_what_is_deleted_in_the_middle_of_a_try_leaves_no_value_when_the_read_ends(
    make: Make, engine: AsyncEngine, deleted: str
) -> None:
    model = Bills(hold=2)
    s = make(model, Floor(0.5))
    async with s.client as c:
        files = await bills(s, c, 1, 2, 3)
        earlier = data(await start(c, files[:1]), 202)["id"]
        await s.extractor.drain()
        running = data(await start(c, files), 202)["id"]
        await asyncio.wait_for(model.holding.wait(), 30)
        assert SSN in str((await at_rest(engine, s.tenant))[1]), "the first file's values are kept by now"
        if deleted == "files":
            for fid in files[:2]:
                s.files.files.pop(fid)
                purge = {"fileId": fid}
                data(await c.post("/v1/documents/purge", json=purge, headers=agents(s.tenant, "documents:delete")))
        else:
            data(await c.delete("/v1/document-types/bill", headers=OPS), 204)
        model.release.set()
        await s.extractor.drain()
        tries, rows = await at_rest(engine, s.tenant)
        answers = [await get(c, t) for t in (earlier, running)]
    if deleted == "type":
        assert (tries, rows) == ([], []), "a deleted type's tries go, with what they read"
        assert [r.status_code for r in answers] == [404, 404], [r.text for r in answers]
        return
    assert [r["file_id"] for r in rows] == files[2:], f"a deleted file's values are kept by a try: {rows}"
    of_earlier, of_running = (data(r) for r in answers)
    assert (of_earlier["files"], of_earlier["hiddenFiles"]) == ([], 1), of_earlier
    assert (of_running["status"], of_running["hiddenFiles"]) == ("done", 2), of_running
    assert numbers(of_running) == {files[2]: ("INV-0003", None, None)}, of_running


async def test_a_file_the_caller_may_not_read_is_left_out_with_its_stored_value_and_counted(
    make: Make, engine: AsyncEngine
) -> None:
    s = make(Bills(), Floor(0.5))
    async with s.client as c:
        own, unread = await bills(s, c, 8, 9)
        kb = await knowledge_file(s, page(7), "board-minutes-7.txt")
        for fid in (own, kb):
            read = await read_as_saved(c, fid)
        await correct(c, read, "invoice_no", "INV-0007x")
        tried = data(await start(c, [kb, own, unread]), 202)["id"]
        await s.extractor.drain()
        whole = data(await get(c, tried))
        unticked_knowledge(s)
        part = await get(c, tried)
        refused = await start(c, [own, kb])
    assert (numbers(whole), whole["hiddenFiles"]) == (
        {
            kb: ("INV-0007", "INV-0007x", True),
            own: ("INV-0008", "no INV-0008", True),
            unread: ("INV-0009", None, None),
        },
        0,
    ), whole
    [ssn] = {f["fileId"]: f["records"][0]["fields"]["payer_ssn"]["changed"] for f in whole["files"]}.items() - {
        (kb, False),
        (unread, None),
    }
    assert ssn == (own, False), "a value the draft reads as stored is not marked changed"
    assert [(f["name"], f["changedValues"]) for f in whole["files"]] == [
        ("board-minutes-7.txt", 1),
        ("bill-8.txt", 1),
        ("bill-9.txt", None),
    ], "a file with no stored read has nothing to count changes against"
    totals = {"files": 3, "read": 3, "notRead": 0, "firstReads": 1, "changedFiles": 2, "changedValues": 2}
    assert whole["counts"] == totals
    assert data(part)["counts"] == {**totals, "files": 2, "read": 2, "changedFiles": 1, "changedValues": 1}
    assert leaked(part, [kb, read, "INV-0007", "board-minutes"]) == [], part.text
    assert (data(part)["hiddenFiles"], numbers(data(part))) == (
        1,
        {k: v for k, v in numbers(whole).items() if k != kb},
    ), part.text
    assert refused.status_code == 403 and len((await at_rest(engine, s.tenant))[0]) == 1, refused.text


async def test_a_tried_value_stands_beside_the_newest_read_of_the_whole_file_however_many_reads_of_some_pages_follow(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file's reads are looked through two at a time, so three newer ones of one page fill more than one batch.
    monkeypatch.setattr(extractions, "READS_LOOKED_AT", 2, raising=False)
    s = make(Bills(), Floor(0.5))
    async with s.client as c:
        await bills(s, c)
        two_pages = [pdf(page(n).decode(), page(n + 1).decode()) for n in (11, 21)]
        both, some = [await s.stored(body, name="bills.pdf", mime="application/pdf") for body in two_pages]
        await read_as_saved(c, both)
        whole = await read_as_saved(c, both)
        parts = [await read_as_saved(c, fid, pages=[2]) for fid in (both, both, both, some)]
        read = [data(await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)) for eid in (whole, *parts)]
        tried = data(await start(c, [both, some]), 202)["id"]
        await s.extractor.drain()
        got = data(await get(c, tried))
    assert [(r["status"], r["fields"]["invoice_no"]["value"]) for r in read] == [
        ("done", "no INV-0011"),
        *[("done", "no INV-0012")] * 3,
        ("done", "no INV-0022"),
    ], "a read of the second page holds that page's number"
    beside = {f["fileId"]: f["extractionId"] for f in got["files"]}
    assert (numbers(got), beside) == (
        {both: ("INV-0011", "no INV-0011", True), some: ("INV-0021", None, None)},
        {both: whole, some: None},
    ), f"a read of some pages stands as the file's stored one: {numbers(got)}, {beside}"


class NoRecords:
    """Finds no record in any document."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        return {"records": []}


async def test_a_file_read_before_with_no_record_is_no_first_read(make: Make) -> None:
    s = make(NoRecords(), Floor(0.5))
    async with s.client as c:
        data(await c.post("/v1/document-types", json={**TYPE, "many": True}, headers=OPS), 201)
        before, fresh = [await s.stored(page(n), name=f"bill-{n}.txt") for n in (1, 2)]
        await read_as_saved(c, before)
        tried = data(await start(c, [before, fresh], many=True), 202)["id"]
        await s.extractor.drain()
        got = data(await get(c, tried))
    assert [(f["status"], f["records"], f["changedValues"]) for f in got["files"]] == [
        ("done", [], 0),
        ("done", [], None),
    ], got


async def test_the_cost_of_a_try_is_told_before_it_and_starts_none(make: Make, engine: AsyncEngine) -> None:
    s = make(Bills(), Floor(0.5), prices=Prices())
    async with s.client as c:
        files = await bills(s, c, 1, 2)
        told = data(await c.get(TRY_COST, params={"files": 2}, headers=OPS))
        none_yet = await at_rest(engine, s.tenant)
        started = data(await start(c, files), 202)["estimate"]
        too_many = await c.get(TRY_COST, params={"files": 6}, headers=OPS)
        no_type = await c.get("/v1/document-types/none/try-estimate", params={"files": 1}, headers=OPS)
    assert told["estimatedCost"] is not None and (told, none_yet) == (started, ([], []))
    assert (too_many.status_code, no_type.status_code) == (400, 404), (too_many.text, no_type.text)


class Disputed(Bills):
    """Two readers that differ on every bill's number, so a judge is asked too; each call spends 2,000 tokens in and
    2,400 out."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def structured(self, *args: Any, step: str, usage: Any = None, **kwargs: Any) -> Any:
        self.calls += 1
        usage.input_tokens += 2000
        usage.output_tokens += 2400
        number = {"value": f"INV-{self.calls:04}", "quote": None, "page": 1}
        return {"invoice_no": number, "payer_ssn": {"value": SSN, "quote": None, "page": 1}}


async def test_what_a_try_and_a_test_of_a_version_spend_lies_in_the_range_told_before(make: Make) -> None:
    model = Disputed()
    s = make(model, Floor(0.5), Prices(), second_opinion=True)
    test = "/v1/document-types/bill/versions/1"
    async with s.client as c:
        [fid] = await bills(s, c, 1)
        sample = {"fileId": fid, "expected": {"invoice_no": "INV-0001"}}
        data(await c.post("/v1/document-types/bill/samples", json=sample, headers=OPS), 201)
        told = [
            data(await c.get(TRY_COST, params={"files": 1}, headers=OPS)),
            data(await c.get(f"{test}/test-estimate", headers=OPS)),
        ]
        assert model.calls == 0, "the estimate spends nothing"
        data(await start(c, [fid]), 202)
        await s.extractor.drain()
        spent = [model.calls]
        data(await c.post(f"{test}/test-runs", headers=OPS), 202)
        await s.types.drain()
        spent.append(model.calls - spent[0])
    for estimate, calls in zip(told, spent, strict=True):
        # 2,000 in at $0.25 and 2,400 out at $2.00 per million.
        cost = calls * Decimal("0.0053")
        assert calls == 3 and estimate["calls"] <= calls <= estimate["maxCalls"], (estimate, calls)
        assert Decimal(estimate["estimatedCost"]) <= cost <= Decimal(estimate["maxCost"]), (estimate, cost)


async def test_a_type_read_only_fast_gives_no_price_for_accurate(make: Make) -> None:
    s = make(Disputed(), Floor(0.5), Prices(), second_opinion=True)
    s.extractor.page_image_policy = Allow()
    async with s.client as c:
        [fid] = await bills(s, c, 1)
        await read_as_saved(c, fid, readingTier="fast")
        fast, accurate = [
            data(await c.get(TRY_COST, params={"files": 1, "readingTier": tier}, headers=OPS))
            for tier in ("fast", "accurate")
        ]
    assert (fast["readingTier"], fast["basis"], fast["estimatedCost"]) == ("fast", "type", "0.0159"), fast
    # Its pages are read by calls of their own, which a fast read never made.
    assert (accurate["readingTier"], accurate["estimatedCost"]) == ("accurate", None), accurate


async def test_the_files_a_type_has_read_are_listed_newest_first_without_one_the_person_may_not_read(
    make: Make,
) -> None:
    s = make(Bills(), Floor(0.5))
    async with s.client as c:
        first, second, _never = await bills(s, c, 1, 2, 3)
        kb = await knowledge_file(s, page(7), "board-minutes-7.txt")
        some = await s.stored(pdf(page(11).decode(), page(12).decode()), name="part.pdf", mime="application/pdf")
        await read_as_saved(c, some, pages=[2])
        for fid in (first, second, kb, first):
            newest = await read_as_saved(c, fid)
        everything = data(await c.get(READ_FILES, headers=OPS))
        two = data(await c.get(READ_FILES, params={"limit": 2}, headers=OPS))
        unticked_knowledge(s)
        part = await c.get(READ_FILES, headers=OPS)
    assert [(f["fileId"], f["name"]) for f in everything["files"]] == [
        (first, "bill-1.txt"),
        (kb, "board-minutes-7.txt"),
        (second, "bill-2.txt"),
    ], "a file read only in part has no whole read to compare a try with"
    assert everything["files"][0]["extractionId"] == newest
    times = [datetime.fromisoformat(f["readAt"]) for f in everything["files"]]
    assert times == sorted(times, reverse=True) and len(set(times)) == 3, times
    assert [f["fileId"] for f in two["files"]] == [first, kb]
    assert leaked(part, [kb, "board-minutes"]) == [] and [f["fileId"] for f in data(part)["files"]] == [first, second]


async def test_a_person_whose_team_hides_personal_data_starts_no_try_and_is_shown_no_value_of_one(
    make: Make, engine: AsyncEngine
) -> None:
    model = Bills()
    s = make(model, Floor(0.5))
    held = ["INV-0001", SSN]
    async with s.client as c:
        files = await bills(s, c, 1)
        await read_as_saved(c, files[0])
        tried = data(await start(c, files), 202)["id"]
        await s.extractor.drain()
        before = await get(c, tried)
        s.extractor.masking = Masking(True)
        after, refused = await get(c, tried), await start(c, files)
        no_cost = await c.get(TRY_COST, params={"files": 1}, headers=OPS)
        await s.extractor.drain()
    assert (leaked(before, held), data(before)["valuesHidden"]) == (held, False), before.text
    assert (leaked(after, held), data(after)["valuesHidden"]) == ([], True), after.text
    assert [(f["fileId"], f["status"], f["records"], f["changedValues"]) for f in data(after)["files"]] == [
        (files[0], "done", [], None)
    ]
    assert (refused.status_code, model.asked) == (400, [1]), refused.text
    assert no_cost.json()["error"]["message"] == refused.json()["error"]["message"], no_cost.text
    hidden = {"firstReads": None, "changedFiles": None, "changedValues": None}
    assert data(after)["counts"] == {"files": 1, "read": 1, "notRead": 0, **hidden}
    assert len((await at_rest(engine, s.tenant))[0]) == 1, "a refused start keeps no try"


async def test_a_worker_lost_half_way_leaves_the_rest_to_the_next_and_no_file_done_is_read_again(
    make: Make, engine: AsyncEngine
) -> None:
    first, second = LineReader(hold=2), Bills()
    a, b = make(first, Floor(0.5)), make(second, Floor(0.5))
    b.files.files, b.files.blobs = a.files.files, a.files.blobs
    async with a.client as c:
        files = await bills(a, c, 1, 2, 3)
        tried = data(await start(c, files), 202)["id"]
        await asyncio.wait_for(first.holding.wait(), 30)
        half = data(await get(c, tried))
        await lapse_leases(engine, a.tenant)
        await b.extractor.jobs.pump()
        await b.extractor.drain()
        first.release.set()
        await a.extractor.drain()
        got = data(await get(c, tried))
    assert (half["status"], [f["status"] for f in half["files"]]) == ("running", ["done", "queued", "queued"]), half
    assert (first.asked, second.asked) == ([1, 2], [2, 3]), "a file already read is not asked of the model again"
    assert (got["status"], numbers(got)) == (
        "done",
        {
            files[0]: ("Invoice no INV-0001", None, None),
            files[1]: ("INV-0002", None, None),
            files[2]: ("INV-0003", None, None),
        },
    ), got
    assert len(await audits(engine, a.tenant)) == 3, "the worker that lost the try writes no entry of its own"


async def test_who_may_start_a_try_is_who_may_save_the_version_read_files_and_send_page_images(
    make: Make, engine: AsyncEngine
) -> None:
    model = Bills()
    s = make(model, Floor(0.5))
    got: dict[str, int] = {}
    async with s.client as c:
        files = await bills(s, c, *range(1, 7))

        async def asks(who: str, headers: dict[str, str] = OPS, count: int = 1, **draft: Any) -> None:
            r = await start(c, files[:count], headers, **draft)
            got[who] = r.status_code
            await s.extractor.drain()

        accurate: dict[str, Any] = {"readingTier": "accurate"}
        s.extractor.page_image_policy = Allow()
        unticked(s, "documents", "edit")
        await asks("a role that does not change types")
        unticked(s, "documents", "run")
        await asks("a role that does not read files")
        sign_in(s.app, s.tenant, "builder")
        await asks("a service that only reads files", agents(s.tenant, "documents:run"))
        await asks("a service that only changes types", agents(s.tenant, "documents:edit"))
        sign_in(s.app, s.tenant, "viewer")
        await asks("a viewer, with page images", **accurate)
        sign_in(s.app, s.tenant, "builder")
        s.extractor.page_image_policy = Deny()
        await asks("a team that sends no page images", **accurate)
        s.extractor.page_image_policy = Allow()
        await asks("no file", count=0)
        await asks("six files", count=6)
        got["one file twice"] = (await start(c, [files[0], files[0]])).status_code
        refused, asked = (await at_rest(engine, s.tenant))[0], list(model.asked)
        await asks("a builder, with page images", **accurate)
        await asks("a service that does both", agents(s.tenant, "documents:run", "documents:edit"))
        saved = {"fields": FIELDS, **accurate}
        data(await c.post("/v1/document-types/bill/versions", json=saved, headers=OPS), 201)
        sign_in(s.app, s.tenant, "viewer")
        await asks("a viewer, with page images the saved version has", **accurate)
        await asks("a viewer", readingTier="fast")
    wanted = {
        "a role that does not change types": 403,
        "a role that does not read files": 403,
        "a service that only reads files": 403,
        "a service that only changes types": 403,
        "a viewer, with page images": 403,
        "a team that sends no page images": 400,
        "no file": 400,
        "six files": 400,
        "one file twice": 400,
        "a builder, with page images": 202,
        "a service that does both": 202,
        "a viewer, with page images the saved version has": 202,
        "a viewer": 202,
    }
    wrong = {who: (got.get(who), status) for who, status in wanted.items() if got.get(who) != status}
    assert not wrong, f"who is answered what, beside what they should be: {wrong}"
    assert (refused, asked) == ([], []), "a refused start keeps no try and asks no model"


async def test_a_busy_model_makes_the_try_wait_and_go_on_where_it_was(make: Make, engine: AsyncEngine) -> None:
    busy = ModelCallError("the model is busy", code="rate_limited", status=429)
    busy.retry_after = WAIT_S
    model = Bills(refuses={2: busy})
    s = make(model, Floor(0.5))
    clock = on_a_clock(s)
    async with s.client as c:
        files = await bills(s, c, 1, 2, 3)
        tried = data(await start(c, files), 202)["id"]
        await s.extractor.drain()
        waiting, job = data(await get(c, tried)), await job_of(engine, s.tenant, TRY)
        clock.advance(WAIT_S - 1)
        await s.extractor.jobs.pump()
        await s.extractor.drain()
        early = list(model.asked)
        clock.advance(2)
        await s.extractor.jobs.pump()
        await s.extractor.drain()
        got = data(await get(c, tried))
    states = [f["status"] for f in waiting["files"]]
    assert (waiting["status"], states, job["status"]) == ("running", ["done", "queued", "queued"], QUEUED), waiting
    assert early == [1, 2], "the try waits the time the model was busy for"
    assert (got["status"], [f["status"] for f in got["files"]]) == ("done", ["done"] * 3), got
    assert model.asked == [1, 2, 2, 3], "only the file the model was busy for is asked again"


async def test_a_file_that_cannot_be_read_fails_alone(make: Make) -> None:
    down = ModelCallError("INV-0002 upset the provider", code="provider_error", status=502)
    s = make(Bills(refuses={2: down}), Floor(0.5))
    async with s.client as c:
        first, second, last = await bills(s, c, 1, 2, 3)
        broken = await s.stored(b"%PDF-1.4 not a pdf", name="broken.pdf", mime="application/pdf")
        tried = data(await start(c, [first, broken, second, last]), 202)["id"]
        await s.extractor.drain()
        r = await get(c, tried)
    got = data(r)
    states = {f["fileId"]: (f["status"], f["error"] is not None, len(f["records"])) for f in got["files"]}
    assert (got["status"], states) == (
        "done",
        {
            first: ("done", False, 1),
            broken: ("unreadable", True, 0),
            second: ("failed", True, 0),
            last: ("done", False, 1),
        },
    ), got
    assert leaked(r, ["INV-0002"]) == [], "a failed file's reason repeats nothing of the model's error"


@pytest.mark.parametrize("ended", ["read to its end", "read to its end by its last worker", "lost by every worker"])
async def test_a_try_is_gone_30_days_after_it_was_asked_for(make: Make, engine: AsyncEngine, ended: str) -> None:
    lost = ended == "lost by every worker"
    model = Bills(hold=2 if lost else None)
    s = make(model, Floor(0.5))
    clock = on_a_clock(s)
    async with s.client as c:
        files = await bills(s, c, 1, 2)
        tried = data(await start(c, files), 202)["id"]
        if lost:
            await asyncio.wait_for(model.holding.wait(), 30)
            await lose_job(engine, s.tenant, TRY)
            await s.extractor.jobs.pump()
            model.release.set()
        await s.extractor.drain()
        if ended == "read to its end by its last worker":
            await lapsed(engine, s.tenant, MAX_LAPSES)
        clock.advance(KEPT.total_seconds() - 60)
        await s.extractor.jobs.pump()
        await s.extractor.drain()
        kept = await at_rest(engine, s.tenant)
        clock.advance(120)
        await s.extractor.jobs.pump()
        await s.extractor.drain()
        gone, left = await get(c, tried), await at_rest(engine, s.tenant)
    assert (len(kept[0]), len(kept[1])) == (1, 2), "a try is kept until its 30 days are over"
    assert gone.status_code == 404, gone.text
    assert left == ([], []), f"a try {ended} is still at rest after its 30 days: {left}"


async def lapsed(engine: AsyncEngine, tenant: str, times: int) -> None:
    """The tenant's try job as a worker leaves it that took it over from as many lost ones as the limit allows."""
    t = documents_jobs
    with isolation.tenant_wide("test: a tenant's try job taken over", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            await conn.execute(sa.update(t).where(t.c.tenant_id == tenant, t.c.kind == TRY).values(lapses=times))
