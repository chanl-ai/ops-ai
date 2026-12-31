"""A document whose newest version is not indexed yet, by failure mode: the indexed version leaving keyword or meaning
search while the new one waits, cannot be read or holds no text; its citation opening the new version's file; a
connected source letting go of the file the answering version was built from; a change held for review, then rejected,
leaving the document out of search and shown as processing with the held version's page picture; and a skipped copy
answering once it changes; a change approved while a sync reads the document cited by the earlier version's file; an
approval during a files-service outage answered as failed and then recorded as superseded; and a retry after a failed
rebuild of an unchanged document counted as a new version. Readings are
readings_fake.LocalReadings, the embedding model is vectors_fake.ConceptEmbedder and the connected system is
test_tool_sources.FakeTools. Files is the files-service fake where a test reads what Files holds (the connected source
and the held change), and kb-service's local file store elsewhere, as the meaning-search fixture sets it up."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_identity.fastapi import DEV_TEAM
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import FilesServiceIntake, KnowledgeFiles
from ops_kb.service import KnowledgeService
from ops_kb.store.knowledge import KnowledgeStore, kb_chunks, kb_item_versions, kb_items
from ops_service_kit.settings import Settings
from ops_store import isolation

from . import test_tool_sources as tool_source
from .conftest import Serving, kb_client, sync_run
from .files_fake import FakeFilesService
from .pdfs import DAMAGED_PDF, RATES, blank_scan_pdf, policy_pdf
from .readings_fake import LocalReadings, NoWords
from .test_add_existing_files import Drawn, add, stored
from .test_bases_and_sources import data
from .test_cleaning import PAGE, html_file, source_in
from .test_files_service_intake import (
    _MidSync,  # pyright: ignore[reportPrivateUsage]
    _ScannedAtOnce,  # pyright: ignore[reportPrivateUsage]
)
from .test_meaning_search import HELP, PARAPHRASE, SECTIONS, Stack
from .test_meaning_search import stack as stack  # noqa: PLC0414 - the fixture
from .test_picture_without_text import _drawing_of  # pyright: ignore[reportPrivateUsage]
from .test_readings import read_event
from .test_rebuild import finished
from .test_sync import upload
from .test_write_order import stopped

pytestmark = pytest.mark.usefixtures("sections_apart")

OWNER = "james@harborpine.example"
# Shares its words with the early repayment section, so the keyword lane finds it; PARAPHRASE shares one word with
# it, so only the meaning lane does.
IN_ITS_WORDS = "early repayment charge on my loan"
CHANGED_HELP = policy_pdf(
    "Customer help", [*SECTIONS[:1], ("Early repayment", "Repaying a loan ahead carries no fee.")]
)
CHANGED_RATES = policy_pdf(
    "Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 5.19 percent for insured borrowers.")]
)


@pytest.fixture(autouse=True)
async def nothing_left_reading(engine: AsyncEngine, tenant: str) -> AsyncIterator[None]:
    """Ends what a case leaves waiting for its reading: the knowledge schedule's tests share this database, ask every
    tenant's waiting items again and count what they settle."""
    yield
    left = sa.update(kb_items).where(kb_items.c.tenant_id == tenant, kb_items.c.status == "reading")
    with isolation.tenant_wide("test teardown: no item of this test's tenant stays waiting", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            await conn.execute(left.values(status="failed"))


async def indexed_help(stack: Stack, **source: Any) -> tuple[dict[str, Any], dict[str, Any], str]:
    """A base whose one file source holds help.pdf, indexed: the source, the base and the file's id."""
    body = {"type": "file", "name": "Help PDFs", "collection": "Help", "owner": OWNER, **source}
    src = data(await stack.client.post("/v1/sources", json=body), 201)
    kb = data(
        await stack.client.post("/v1/knowledge-bases", json={"name": "Help", "owner": OWNER, "sourceIds": [src["id"]]}),
        201,
    )
    first = await upload(stack.client, src["id"], "help.pdf", HELP)
    assert data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))["counts"]["upserted"] == 1
    return src, kb, first["fileId"]


async def answering(stack: Stack, kb_id: str) -> dict[str, tuple[str, str | None] | None]:
    """What each search lane answers the early repayment question with: the section it found and the file its
    citation opens, or None when the lane found nothing."""
    out: dict[str, tuple[str, str | None] | None] = {}
    for lane, question in (("keyword", IN_ITS_WORDS), ("meaning", PARAPHRASE)):
        found = await stack.search(kb_id, question)
        hit = next((p for p in found["passages"] if lane in p["lanes"]), None)
        out[lane] = (hit["section"].split(" > ")[-1], hit.get("fileId")) if hit else None
    return out


async def only_item(client: httpx.AsyncClient, source_id: str) -> dict[str, Any]:
    [item] = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return item


@pytest.mark.parametrize("reading", ["still being read", "documents-service out of reach"])
async def test_a_new_version_waiting_for_its_reading_leaves_the_indexed_one_answering_both_lanes(
    stack: Stack, reading: str
) -> None:
    """While a document's new version waits for its reading (documents-service is still reading it, or cannot be
    reached), keyword and meaning search answer from the indexed version and its citation opens that version's file.
    The document names the version that still answers, which it does not while its newest version is the indexed one."""
    src, kb, first = await indexed_help(stack)
    before = await answering(stack, kb["id"])
    assert before == {"keyword": ("Early repayment", first), "meaning": ("Early repayment", first)}, before
    assert "answeringVersion" not in await only_item(stack.client, src["id"])
    second = (await upload(stack.client, src["id"], "help.pdf", CHANGED_HELP))["fileId"]
    if reading == "still being read":
        stack.readings.pending[second] = 1
    else:
        stack.readings.down = True
    run = data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))
    stack.readings.down = False
    item = await only_item(stack.client, src["id"])
    assert (run["counts"]["reading"], item["status"]) == (1, "processing"), (run, item)
    assert (await answering(stack, kb["id"]), item.get("answeringVersion")) == (before, "v1")


async def test_a_new_version_that_cannot_be_read_leaves_the_indexed_one_answering_both_lanes(stack: Stack) -> None:
    """A new version the reader cannot open fails the document's reading, and keyword and meaning search go on
    answering from the indexed version, whose file the citation opens. The document view shows that version's file and
    text too, while the document's status and error describe the new one and it names the version that still answers."""
    src, kb, first = await indexed_help(stack)

    async def viewed() -> tuple[str | None, str | None, list[Any]]:
        """The document view: the file the document names, and the file and text read from it."""
        item = await only_item(stack.client, src["id"])
        text = data(await stack.client.get(f"/v1/items/{item['id']}/text"))
        return item.get("fileId"), text["fileId"], text["sections"]

    before, view = await answering(stack, kb["id"]), await viewed()
    assert before == {"keyword": ("Early repayment", first), "meaning": ("Early repayment", first)}, before
    assert view[:2] == (first, first) and "claim" in str(view[2]), view
    await upload(stack.client, src["id"], "help.pdf", DAMAGED_PDF)
    run = data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))
    item = await only_item(stack.client, src["id"])
    assert (run["counts"]["failed"], item["status"], bool(item.get("error"))) == (1, "failed", True), (run, item)
    assert (await answering(stack, kb["id"]), await viewed(), item.get("answeringVersion")) == (before, view, "v1")


async def test_a_new_version_with_no_text_leaves_the_indexed_one_answering_both_lanes(stack: Stack) -> None:
    """A new version that is read and holds no text (a scan in a source that reads no page pictures) fails with that
    reason, and the indexed version's text stays in keyword and meaning search under its own file."""
    src, kb, first = await indexed_help(stack, parsing={"ocr": "off"})
    before = await answering(stack, kb["id"])
    assert before == {"keyword": ("Early repayment", first), "meaning": ("Early repayment", first)}, before
    second = (await upload(stack.client, src["id"], "help.pdf", blank_scan_pdf()))["fileId"]
    data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))
    item = await only_item(stack.client, src["id"])
    # The reading itself succeeded, so this is a version with no text and not one that could not be read.
    read = stack.readings.kept[second, "off"]["status"]
    assert (read, item["status"], item.get("errorClass")) == ("done", "failed", "no_text"), (read, item)
    assert await answering(stack, kb["id"]) == before


class _Connected:
    """kb-service reading a connected system's articles, its snapshots kept in the files-service fake."""

    def __init__(self, client: httpx.AsyncClient, files: FakeFilesService, readings: LocalReadings) -> None:
        self.client, self.files, self.readings = client, files, readings
        self.source_id = ""

    async def lost_card(self, kb_id: str) -> tuple[str, str | None, str | None]:
        """The lost card article as its source lists it and as search cites it: status, version and cited file."""
        item = (await tool_source.items(self.client, self.source_id))["Report a lost card"]
        body = {"kbIds": [kb_id], "question": "report lost card block"}
        found = data(await self.client.post("/v1/knowledge-bases/search", json=body))["passages"]
        hit = next((p for p in found if p["itemId"] == item["id"]), None)
        return item["status"], item["version"], hit.get("fileId") if hit else None


@pytest.fixture
async def connected(engine: AsyncEngine, tenant: str) -> AsyncIterator[tuple[_Connected, tool_source.FakeTools]]:
    tools, fake = tool_source.FakeTools(), _ScannedAtOnce()
    intake = FilesServiceIntake(fake.client())
    readings = LocalReadings(intake)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email=OWNER, tenant_id=tenant)
    app = create_kb_app(
        engine,
        auth=auth,
        files=intake,
        agents=StaticAgents(),
        tools=tools,  # type: ignore[arg-type]
        readings=readings,
    )
    # The app's job worker runs while the client is open, so a sync ends within the request.
    async with Serving(app, base_url="http://kb") as client:
        yield _Connected(client, fake, readings), tools


async def test_a_connected_source_keeps_the_answering_versions_file_until_the_new_version_is_indexed(
    connected: tuple[_Connected, tool_source.FakeTools], engine: AsyncEngine, tenant: str
) -> None:
    """An article that changed in the connected system while its new version cannot be read yet: the snapshot the
    indexed version was built from stays held in Files and is the file its citation opens. Once the new version is
    indexed, the old snapshot is let go and the new one is held."""
    kb, tools = connected
    src = await tool_source.source(kb.client)
    kb.source_id = src["id"]
    base = data(
        await kb.client.post("/v1/knowledge-bases", json={"name": "Cards", "owner": OWNER, "sourceIds": [src["id"]]}),
        201,
    )
    assert (await tool_source.sync(kb.client, src["id"]))["counts"]["upserted"] == 4
    status, version, old = await kb.lost_card(base["id"])
    assert (status, version) == ("indexed", "v1") and old is not None, (status, version, old)
    assert kb.files.files[old]["referenceCount"] == 1, kb.files.files[old]
    known = set(kb.files.files)
    tools.articles["ka2"] |= {"updated_at": "2026-10-09T09:00:00Z", "body": "<p>Block it in the app at once.</p>"}
    kb.readings.down = True
    await tool_source.sync(kb.client, src["id"])
    kb.readings.down = False
    [new] = set(kb.files.files) - known
    waiting = (*(await kb.lost_card(base["id"])), kb.files.files[old]["referenceCount"])
    event = {
        "name": "reading.finished",
        "key": f"reading.finished:{new}",
        "teamId": DEV_TEAM,
        "payload": {"fileId": new},
    }
    assert await read_event(kb.client, engine, tenant, event) == 1
    await tool_source.sync(kb.client, src["id"], full=True)
    counts = (kb.files.files[old]["referenceCount"], kb.files.files[new]["referenceCount"])
    indexed = (*(await kb.lost_card(base["id"])), counts)
    # Each: status, version, the file the citation opens, then references held (old snapshot; old and new).
    assert (waiting, indexed) == (("processing", "v1", old, 1), ("indexed", "v2", new, (0, 1))), (waiting, indexed)


class _DrawnWhenAsked(Drawn):
    """documents-service naming the PDF it drew a file into on a reading read as it is, as on one asked for."""

    async def reading_now(self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None) -> Any:
        got = await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)
        if got.get("status") == "done":
            if file_id not in self.drawings:
                pdf = b"%PDF-1.4 drawing of " + file_id.encode()
                self.drawings[file_id] = await stored(self.fake, self.files, tenant, f"{file_id}.pdf", pdf, team=team)
            got = {**got, "renditionId": self.drawings[file_id]}
        return got


async def test_a_change_held_after_a_late_reading_then_rejected_leaves_the_current_version_answering_and_shown(
    engine: AsyncEngine, tenant: str
) -> None:
    """A base that reviews changes, and a new version whose reading ends after its sync: the change is held, the
    current version answers while it waits and after it is rejected, and the document then shows as indexed with the
    page picture of the current version, never the held one's."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _DrawnWhenAsked(intake, fake, files)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(
            await client.post(
                "/v1/knowledge-bases", json={"name": "Rates", "owner": OWNER, "sync": {"changes": "review"}}
            ),
            201,
        )
        src = await source_in(client, [kb["id"]], "Rate sheets")

        async def rate() -> list[str]:
            body = {"kbIds": [kb["id"]], "question": "five-year fixed mortgage rate for insured borrowers"}
            found = data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
            return ["4.89" if "4.89" in p["text"] else "5.19" if "5.19" in p["text"] else "other" for p in found]

        first = await stored(fake, files, tenant, "rates.pdf", RATES)
        data(await add(client, src["id"], first))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        item = await only_item(client, src["id"])
        shown = data(await client.get(f"/v1/items/{item['id']}/text"))["renditionId"]
        assert (item["status"], await rate(), shown) == ("indexed", ["4.89"], readings.drawings[first]), item
        second = await stored(fake, files, tenant, "rates.pdf", CHANGED_RATES)
        data(await add(client, src["id"], second))
        readings.pending[second] = 1
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        assert (await only_item(client, src["id"]))["status"] == "processing"
        event = {
            "name": "reading.finished",
            "key": f"reading.finished:{second}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": second},
        }
        assert await read_event(client, engine, tenant, event) == 1
        waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        [held] = [c for c in waiting if c["documentId"] == item["id"]]
        assert held["toVersion"] == "v2", held
        while_held = await rate()
        data(await client.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "reject"}))
        after = await only_item(client, src["id"])
        picture = data(await client.get(f"/v1/items/{item['id']}/text"))["renditionId"]
        seen = (while_held, after["status"], after["version"], await rate(), picture)
    assert seen == (["4.89"], "indexed", "v1", ["4.89"], readings.drawings[first]), (
        f"answers while held, status, version, answers after the rejection, page picture: {seen}"
    )


async def test_a_skipped_copy_that_changes_stays_out_of_search_while_its_new_version_is_read(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A document left out of search as a copy of another keeps the text it was skipped for; when it changes and its
    new version waits for a reading, that text still answers once, from the document that was kept. Neither the copy
    nor a document waiting for its first reading names a version that still answers: none of theirs does."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    question = {"question": "claim after the 30 day window delay"}
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": OWNER}), 201)
        old = await source_in(client, [kb["id"]], "Help centre")
        new = await source_in(client, [kb["id"]], "Policy pages", cleaning={"duplicates": "skip"})
        await html_file(client, old["id"], "late.html", PAGE)
        data(await client.post(f"/v1/sources/{old['id']}/sync"))
        await html_file(client, new["id"], "late-notice.html", PAGE)
        data(await client.post(f"/v1/sources/{new['id']}/sync"))
        kept, copy = await only_item(client, old["id"]), await only_item(client, new["id"])
        assert (kept["status"], copy["status"]) == ("indexed", "skipped"), (kept, copy)
        # The copy is the same file as the original, so this client's Files keeps it under the original's name.
        await html_file(client, new["id"], copy["path"], PAGE.replace(b"30 day window", b"45 day window"))
        await html_file(client, new["id"], "fees.html", b"<html><body><p>A late fee is four percent.</p></body></html>")
        readings.down = True
        data(await client.post(f"/v1/sources/{new['id']}/sync"))
        readings.down = False
        rows = {i["path"]: i for i in data(await client.get(f"/v1/sources/{new['id']}/items"))["data"]}
        changed, never = rows[copy["path"]], rows["fees.html"]
        waiting = (changed["id"], changed["status"], changed["chunkCount"] > 0, never["status"], never["version"])
        assert waiting == (copy["id"], "processing", True, "processing", "v0"), rows
        found = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], **question}))
        assert [p["itemId"] for p in found["passages"]] == [kept["id"]], found["passages"]
    named = (changed.get("answeringVersion"), never.get("answeringVersion"))
    assert named == (None, None), "version named as still answering: the changed copy, the first version"


def _rates(passages: list[dict[str, Any]]) -> list[str]:
    return ["4.89" if "4.89" in p["text"] else "5.19" if "5.19" in p["text"] else "other" for p in passages]


async def _held_rate_change(
    client: httpx.AsyncClient, fake: FakeFilesService, files: Any, tenant: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    """A base that reviews changes, its rate sheet indexed at 4.89, and the 5.19 sheet a sync read and held for
    review: the base, the source, the held change and the held version's file."""
    kb = data(
        await client.post("/v1/knowledge-bases", json={"name": "Rates", "owner": OWNER, "sync": {"changes": "review"}}),
        201,
    )
    src = await source_in(client, [kb["id"]], "Rate sheets")
    for body in (RATES, CHANGED_RATES):
        newest = await stored(fake, files, tenant, "rates.pdf", body)
        data(await add(client, src["id"], newest))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
    [held] = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
    item = await only_item(client, src["id"])
    assert (held["toVersion"], item["status"], item["version"]) == ("v2", "indexed", "v1"), (held, item)
    return kb, src, held, newest


async def _rate_answers(client: httpx.AsyncClient, kb_id: str) -> list[dict[str, Any]]:
    body = {"kbIds": [kb_id], "question": "five-year fixed mortgage rate for insured borrowers"}
    return data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]


async def test_a_change_approved_while_a_sync_reads_the_document_is_cited_by_its_own_file(
    engine: AsyncEngine, tenant: str
) -> None:
    """A held change approved while a sync is part-way through the same document (it has listed the document and is
    taking the newest file, whose reading then waits): search answers with the approved text, and its citation opens
    the approved version's file, never the file of the version the sync listed."""
    fake = FakeFilesService()
    files = fake.client()
    intake = _MidSync(files)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb, src, held, approved_file = await _held_rate_change(client, fake, files, tenant)
        decided: list[httpx.Response] = []

        async def approve() -> None:
            body = {"ids": [held["id"]], "decision": "approve"}
            decided.append(await client.post("/v1/knowledge-changes/decide", json=body))

        intake.during = approve
        readings.pending[approved_file] = 1
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        [approval] = decided
        assert [c["status"] for c in data(approval)] == ["approved"], approval.text
        found = await _rate_answers(client, kb["id"])
    assert (_rates(found), [p.get("fileId") for p in found]) == (["5.19"], [approved_file]), found


class _FilesWithOutage(FakeFilesService):
    """A files-service that stops answering while `out`: each call ends as a dropped connection does."""

    out = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.out:
            raise httpx.ConnectError("files-service did not answer", request=request)
        return super().handle(request)


async def test_an_approval_while_files_cannot_be_reached_is_recorded_once_as_approved(
    engine: AsyncEngine, tenant: str
) -> None:
    """Approving a held change to a document shown with a page picture while files-service, which holds that picture
    for the source, cannot be reached: the approval succeeds, the change reads approved, the new text answers, and
    approving it again is answered as approved."""
    fake = _FilesWithOutage()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _DrawnWhenAsked(intake, fake, files)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb, _, held, _ = await _held_rate_change(client, fake, files, tenant)
        body = {"ids": [held["id"]], "decision": "approve"}
        fake.out = True
        first = await client.post("/v1/knowledge-changes/decide", json=body)
        fake.out = False
        again = await client.post("/v1/knowledge-changes/decide", json=body)
        listed = data(await client.get("/v1/knowledge-changes", params={"view": "all"}))["data"]
        [status] = [c["status"] for c in listed if c["id"] == held["id"]]
        assert _rates(await _rate_answers(client, kb["id"])) == ["5.19"], first.text
        seen = (first.status_code, status, again.status_code)
    assert seen == (200, "approved", 200), (
        f"the approval, the change's status, approving again: {seen}; {first.text}; {again.text}"
    )


class _ReaderThatCanBreak(LocalReadings):
    """documents-service whose reader fails every file while `broken`, as with its OCR engine missing."""

    broken = False

    async def reading(self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None) -> Any:
        if self.broken:
            head = {"fileId": file_id, "readerVersion": "reading-1", "settings": {"ocr": ocr, "language": "eng"}}
            return {**head, "status": "failed", "error": {"code": "ocr_unavailable", "message": "OCR not installed"}}
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_a_retry_of_an_unchanged_document_that_failed_a_rebuild_keeps_its_version(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """An indexed document whose unchanged file is read again by a full sync and fails, then is retried with the
    reader working: it is indexed as the version it was, with no change recorded, and it answers."""
    intake = KnowledgeFiles(tmp_path)
    readings = _ReaderThatCanBreak(intake)
    question = {"question": "claim after the 30 day window delay"}
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": OWNER}), 201)
        src = await source_in(client, [kb["id"]], "Help centre")
        await html_file(client, src["id"], "late.html", PAGE)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))

        async def shown() -> tuple[str, str, list[str], list[str]]:
            """The document's status and version, the changes recorded for it, and the documents that answer."""
            item = await only_item(client, src["id"])
            changes = data(await client.get("/v1/knowledge-changes", params={"view": "all"}))["data"]
            found = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb["id"]], **question}))
            answers = [p["itemId"] for p in found["passages"]]
            return item["status"], item["version"], [c["id"] for c in changes if c["documentId"] == item["id"]], answers

        before = await shown()
        assert before[:2] == ("indexed", "v1") and before[3], before
        readings.broken = True
        run = data(await client.post(f"/v1/sources/{src['id']}/sync", json={"full": True}))
        readings.broken = False
        failed = await shown()
        assert (run["counts"]["failed"], failed[0]) == (1, "failed"), (run, failed)
        data(await client.post(f"/v1/sources/{src['id']}/sync", json={"retry": True}))
        after = await shown()
    assert after == before, f"status, version, changes recorded, answering documents: {after}, before: {before}"


async def test_a_document_first_read_on_a_retry_is_version_one_and_answers_while_its_next_file_is_unread(
    engine: AsyncEngine, tenant: str
) -> None:
    """A document whose first read fails and whose retry reads it is indexed as version 1. When its file then changes
    and the new one cannot be read, search answers with the first file's text and the citation opens the first file."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _ReaderThatCanBreak(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Rates", "owner": OWNER}), 201)
        src = await source_in(client, [kb["id"]], "Rate sheets")
        first = await stored(fake, files, tenant, "rates.pdf", RATES)
        data(await add(client, src["id"], first))
        readings.broken = True
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        assert (await only_item(client, src["id"]))["status"] == "failed"
        readings.broken = False
        data(await client.post(f"/v1/sources/{src['id']}/sync", json={"retry": True}))
        read = await only_item(client, src["id"])
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", CHANGED_RATES)))
        readings.broken = True
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        found = await _rate_answers(client, kb["id"])
    seen = (read["status"], read["version"], _rates(found), [p.get("fileId") for p in found])
    assert seen == ("indexed", "v1", ["4.89"], [first]), (
        f"after the retry: status, version; with the next file unread: what answers, the file cited: {seen}"
    )


async def _no_version_recorded(engine: AsyncEngine, tenant: str, item_id: str) -> None:
    """Stores the document as an earlier release stored one first read on a retry; none does now."""
    with isolation.tenant_wide("test: a document with no version recorded", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            for change in (
                sa.update(kb_items).where(kb_items.c.id == item_id).values(version=0),
                sa.update(kb_chunks).where(kb_chunks.c.item_id == item_id).values(version=0),
                sa.delete(kb_item_versions).where(kb_item_versions.c.item_id == item_id),
            ):
                assert (await c.execute(change)).rowcount > 0, "no row matched"


@pytest.mark.parametrize("then", ["its next file cannot be read", "its next file waits for review"])
async def test_a_document_indexed_with_no_version_recorded_keeps_answering_until_its_change_is_live(
    engine: AsyncEngine, tenant: str, then: str
) -> None:
    """A document indexed with no version recorded keeps answering from the file it was read from: while a changed
    file cannot be read, and, in a base that reviews changes, while the changed text waits for approval."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _ReaderThatCanBreak(intake)
    review = {"sync": {"changes": "review"}} if then.endswith("review") else {}
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Rates", "owner": OWNER, **review}), 201)
        src = await source_in(client, [kb["id"]], "Rate sheets")
        first = await stored(fake, files, tenant, "rates.pdf", RATES)
        data(await add(client, src["id"], first))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        item = await only_item(client, src["id"])
        await _no_version_recorded(engine, tenant, item["id"])
        stored_so = await only_item(client, src["id"])
        before = await _rate_answers(client, kb["id"])
        assert (stored_so["status"], stored_so["version"], _rates(before)) == ("indexed", "v0", ["4.89"]), stored_so
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", CHANGED_RATES)))
        readings.broken = not review
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        found = await _rate_answers(client, kb["id"])
        waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
    seen = (_rates(found), [p.get("fileId") for p in found], len(waiting))
    assert seen == (["4.89"], [first], 1 if review else 0), f"what answers, the file cited, changes waiting: {seen}"


async def test_a_document_whose_own_file_fails_a_settings_rebuild_names_no_other_answering_version(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """An indexed document whose unchanged file cannot be read when a settings change rebuilds it shows as failed and
    names no version that still answers: the version that failed and the version that answers are the same one."""
    intake = KnowledgeFiles(tmp_path)
    readings = _ReaderThatCanBreak(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": OWNER}), 201)
        src = await source_in(client, [kb["id"]], "Help centre")
        await html_file(client, src["id"], "late.html", PAGE)
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        readings.broken = True
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))
        await finished(client, saved["rebuild"]["id"])
        item = await only_item(client, src["id"])
    seen = (item["status"], item["version"], item.get("answeringVersion"))
    assert seen == ("failed", "v1", None), f"status, version, the version named as still answering: {seen}"


THIRD_RATES = policy_pdf(
    "Rate Sheet", [("1 Fixed rates", "The five-year fixed mortgage rate is now 6.42 percent for insured borrowers.")]
)


async def _approve(client: httpx.AsyncClient, change_id: str) -> list[str]:
    body = {"ids": [change_id], "decision": "approve"}
    return [c["status"] for c in data(await client.post("/v1/knowledge-changes/decide", json=body))]


async def _cited(client: httpx.AsyncClient, kb_id: str) -> list[tuple[str, str | None]]:
    """Each answer to the rate question: the rate its text gives and the file its citation opens."""
    found = await _rate_answers(client, kb_id)
    return list(zip(_rates(found), [p.get("fileId") for p in found], strict=True))


async def test_a_change_approved_while_a_sync_reads_the_same_text_saved_again_is_cited_by_its_own_file(
    engine: AsyncEngine, tenant: str
) -> None:
    """A held change approved while a sync is reading the current version's text saved again as another file: the
    approved text answers and its citation opens the approved version's file, not the file the sync was reading."""
    fake = FakeFilesService()
    files = fake.client()
    intake = _MidSync(files)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        kb, src, held, approved_file = await _held_rate_change(client, fake, files, tenant)
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", RATES + b"\n% saved again\n")))
        decided: list[list[str]] = []

        async def approve() -> None:
            decided.append(await _approve(client, held["id"]))

        intake.during = approve
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        assert decided == [["approved"]], decided
        cited = await _cited(client, kb["id"])
    assert cited == [("5.19", approved_file)], cited


@pytest.mark.parametrize("then", ["its newest file is unread", "its newest file is held for review"])
async def test_a_document_with_no_version_recorded_and_an_unread_newest_file_never_cites_that_file(
    stack: Stack, engine: AsyncEngine, tenant: str, then: str
) -> None:
    """A document stored with live pieces, no version recorded and a newest file not yet read: its text still answers
    keyword and meaning search, and neither a citation nor the document view names the unread file as its source. In
    a base that reviews changes, holding the newest file's text for review leaves that so."""
    review = then.endswith("review")
    src, kb, _ = await indexed_help(stack)
    if review:
        data(await stack.client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"sync": {"changes": "review"}}))
    second = (await upload(stack.client, src["id"], "help.pdf", CHANGED_HELP))["fileId"]
    stack.readings.pending[second] = 1
    data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))
    item = await only_item(stack.client, src["id"])
    assert item["status"] == "processing", item
    await _no_version_recorded(engine, tenant, item["id"])
    viewed = None
    if review:
        data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))
        waiting = data(await stack.client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        assert len(waiting) == 1, waiting
    else:
        viewed = data(await stack.client.get(f"/v1/items/{item['id']}/text"))["fileId"]
    seen = (await answering(stack, kb["id"]), viewed)
    assert seen == ({"keyword": ("Early repayment", None), "meaning": ("Early repayment", None)}, None), (
        f"the unread file is {second}; each lane's section and cited file, then the document view's file: {seen}"
    )


async def test_text_approved_earlier_and_since_replaced_is_offered_for_review_when_it_returns(
    engine: AsyncEngine, tenant: str
) -> None:
    """Text that was approved, then replaced by a later approved version, and is found again at the source is held for
    review once more. While that change waits, and after it is rejected, later syncs do not offer that text twice."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        kb, src, held, second = await _held_rate_change(client, fake, files, tenant)
        assert await _approve(client, held["id"]) == ["approved"]
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", THIRD_RATES)))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        [third] = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        assert await _approve(client, third["id"]) == ["approved"]
        assert _rates(await _rate_answers(client, kb["id"])) == ["other"]
        data(await add(client, src["id"], second))

        async def offered() -> list[str]:
            """After a sync: the ids of the changes waiting that offer the returned text."""
            data(await client.post(f"/v1/sources/{src['id']}/sync"))
            waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
            return [c["id"] for c in waiting if "5.19" in c["after"]]

        first, again = await offered(), await offered()
        for change_id in again:
            body = {"ids": [change_id], "decision": "reject"}
            data(await client.post("/v1/knowledge-changes/decide", json=body))
        seen = (len(first), again == first, await offered())
    assert seen == (1, True, []), (
        f"offered when it returned, the same one a sync later, offered after a rejection: {seen}"
    )


@pytest.mark.parametrize("other", ["approve", "reject"])
async def test_two_decisions_on_one_change_at_once_record_one_and_refuse_a_different_one(
    engine: AsyncEngine, tenant: str, other: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two decisions on one held change that overlap. Two approvals both succeed and index one new version once; of an
    approval and a rejection one succeeds, the other is refused as already decided, and the change's status matches
    what answers.

    The overlap is made in the store: the first approval is held inside its transaction, its writes not yet committed,
    until the second decision reaches its own write (or, should the second wait on the first, for a few seconds)."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    written, reached = asyncio.Event(), asyncio.Event()
    indexed: list[int | None] = []
    plain_index, plain_change = KnowledgeStore.index_version, KnowledgeStore.update_change

    async def index_version(self: KnowledgeStore, *a: Any, **k: Any) -> Any:
        if written.is_set():
            reached.set()
        indexed.append(await plain_index(self, *a, **k))
        return indexed[-1]

    async def update_change(self: KnowledgeStore, tenant_id: str, change_id: str, values: Any) -> Any:
        deciding = values.get("status") in ("approved", "rejected")
        if deciding and written.is_set():
            reached.set()
            return await plain_change(self, tenant_id, change_id, values)
        out = await plain_change(self, tenant_id, change_id, values)
        if deciding:
            written.set()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(reached.wait(), 5)
        return out

    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        kb, src, held, _ = await _held_rate_change(client, fake, files, tenant)

        async def decide(decision: str) -> int:
            body = {"ids": [held["id"]], "decision": decision}
            try:
                return (await client.post("/v1/knowledge-changes/decide", json=body)).status_code
            except Exception:  # an error the service did not answer is its 500
                return 500

        monkeypatch.setattr(KnowledgeStore, "index_version", index_version)
        monkeypatch.setattr(KnowledgeStore, "update_change", update_change)
        approval = asyncio.create_task(decide("approve"))
        await asyncio.wait_for(written.wait(), 20)
        answered = sorted([await decide(other), await approval])
        monkeypatch.undo()
        listed = data(await client.get("/v1/knowledge-changes", params={"view": "all"}))["data"]
        [status] = [c["status"] for c in listed if c["id"] == held["id"]]
        version = (await only_item(client, src["id"]))["version"]
        rates = ["5.19" if version == "v2" else "4.89"]
        assert _rates(await _rate_answers(client, kb["id"])) == rates, (status, version)
        seen = (answered, status, version, len(indexed))
    approved, rejected = ([200, 409], "approved", "v2", 1), ([200, 409], "rejected", "v1", 0)
    allowed = (([200, 200], "approved", "v2", 1),) if other == "approve" else (approved, rejected)
    assert seen in allowed, f"the two answers, the change's status, the document's version, times indexed: {seen}"


class _MidRead(LocalReadings):
    """documents-service that runs `during` once, as it is asked for a reading."""

    during: Callable[[], Awaitable[object]] | None = None

    async def reading(self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None) -> Any:
        if (during := self.during) is not None:
            self.during = None
            await during()
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_a_rebuild_that_listed_a_document_before_its_change_was_approved_leaves_the_approved_version(
    engine: AsyncEngine, tenant: str
) -> None:
    """A rebuild that listed a document at its earlier version and reads that version's file while a held change is
    approved: the approved version stays as approved, answering with its own text under its own file."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _MidRead(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb, src, held, approved_file = await _held_rate_change(client, fake, files, tenant)
        decided: list[list[str]] = []

        async def approve() -> None:
            decided.append(await _approve(client, held["id"]))

        readings.during = lambda: asyncio.create_task(approve(), context=contextvars.Context())
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))
        await finished(client, saved["rebuild"]["id"])
        assert decided == [["approved"]], decided
        seen = ((await only_item(client, src["id"]))["version"], await _cited(client, kb["id"]))
    assert seen == ("v2", [("5.19", approved_file)]), f"the document's version, then each answer and its file: {seen}"


async def test_a_change_closes_when_the_first_file_returns_while_a_third_is_still_being_read(
    engine: AsyncEngine, tenant: str
) -> None:
    """A change waits, a third file is being read, and the source goes back to the file that answers. Neither newer
    text is the source's any more, so the change closes."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb, src, _, _ = await _held_rate_change(client, fake, files, tenant)
        third = await stored(fake, files, tenant, "rates.pdf", THIRD_RATES)
        readings.pending[third] = 9
        data(await add(client, src["id"], third))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        between = len(data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"])
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", RATES)))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        after = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        seen = (between, after, _rates(await _rate_answers(client, kb["id"])))
    assert seen == (1, [], ["4.89"]), seen


async def test_a_drawing_whose_change_is_held_shows_as_indexed_and_is_told_apart_from_a_later_drawing(
    engine: AsyncEngine, tenant: str
) -> None:
    """A document with no text, in a base that reviews changes. Its changed file, read after a wait and held for
    review, leaves it shown as indexed. After a later file fails and its own file is found again, it is compared by
    its own file: that later file, once readable, is a change held for review and not taken for the same document."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _ReaderThatCanBreak(intake, engine=NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(
            await client.post(
                "/v1/knowledge-bases", json={"name": "Plans", "owner": OWNER, "sync": {"changes": "review"}}
            ),
            201,
        )
        src = await source_in(client, [kb["id"]], "Site plans")

        async def found(boxes: int, *, waits: int = 0) -> dict[str, Any]:
            """The plan saved with this many boxes, then a sync: the document as its source lists it."""
            file_id = await stored(fake, files, tenant, "plan.pdf", _drawing_of(boxes))
            data(await add(client, src["id"], file_id))
            readings.pending[file_id] = waits
            data(await client.post(f"/v1/sources/{src['id']}/sync"))
            return await only_item(client, src["id"])

        async def waiting() -> list[str]:
            return [c["id"] for c in data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]]

        first = await found(1)
        assert (first["status"], first["version"], first["chunkCount"]) == ("indexed", "v1", 0), first
        assert (await found(2, waits=1))["status"] == "processing"
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        held, [change] = await only_item(client, src["id"]), await waiting()
        data(await client.post("/v1/knowledge-changes/decide", json={"ids": [change], "decision": "reject"}))
        readings.broken = True
        assert (await found(3))["status"] == "failed"
        readings.broken = False
        own = await found(1)
        later = await found(3)
        seen = (held["status"], own["status"], later["version"], len(await waiting()))
    assert seen == ("indexed", "indexed", "v1", 1), (
        f"status with its change held, status with its own file found again, version and changes waiting once the "
        f"later file is read: {seen}"
    )


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_change_decided_as_a_sync_replaces_it_keeps_its_decision(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """A sync that found a newer file marks the change it held before as replaced. A person's decision recorded on
    that change just before the mark is written stands: it reads approved or rejected, never superseded."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", THIRD_RATES)))
        plain, decided = KnowledgeStore.hold_change, list[int]()

        async def decide() -> httpx.Response:
            return await client.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": decision})

        async def hold_change(self: KnowledgeStore, tenant_id: str, draft: Any) -> Any:
            if not decided:
                decided.append(0)
                # Another caller's request: its own context, so it shares no transaction with the sync.
                answer = await asyncio.create_task(decide(), context=contextvars.Context())
                decided[0] = answer.status_code
            return await plain(self, tenant_id, draft)

        monkeypatch.setattr(KnowledgeStore, "hold_change", hold_change)
        await sync_run(client, src["id"])
        monkeypatch.undo()
        status = data(await client.get(f"/v1/knowledge-changes/{held['id']}"))["status"]
    want = "approved" if decision == "approve" else "rejected"
    assert (decided, status) == ([200], want), f"the decision's answer, then the change's status: {(decided, status)}"


@pytest.mark.parametrize("then", ["a newer file waits to be read", "the answering text is saved again", "a full sync"])
async def test_a_document_whose_answering_version_names_no_file_never_cites_a_file_that_does_not_answer(
    engine: AsyncEngine, tenant: str, then: str
) -> None:
    """A document with no version recorded whose changed file was held for review answers with its earlier text and
    names no file for it. A still newer file waiting to be read leaves that so, and so does a full sync, which keeps
    the held text out of search. Only a file with the answering text itself becomes the file its answers cite."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        body = {"name": "Rates", "owner": OWNER, "sync": {"changes": "review"}}
        kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
        src = await source_in(client, [kb["id"]], "Rate sheets")

        async def saved(pdf: bytes, *, waits: int = 0) -> str:
            file_id = await stored(fake, files, tenant, "rates.pdf", pdf)
            data(await add(client, src["id"], file_id))
            readings.pending[file_id] = waits
            data(await client.post(f"/v1/sources/{src['id']}/sync"))
            return file_id

        await saved(RATES)
        held_file = await saved(CHANGED_RATES, waits=1)
        item = await only_item(client, src["id"])
        assert item["status"] == "processing", item
        await _no_version_recorded(engine, tenant, item["id"])
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        assert await _cited(client, kb["id"]) == [("4.89", None)], f"the held file is {held_file}"
        want: list[tuple[str, str | None]] = [("4.89", None)]
        if then == "a newer file waits to be read":
            await saved(THIRD_RATES, waits=1)
        elif then == "the answering text is saved again":
            want = [("4.89", await saved(RATES))]
        else:
            data(await client.post(f"/v1/sources/{src['id']}/sync", json={"full": True}))
        seen = await _cited(client, kb["id"])
    assert seen == want, f"the held file is {held_file}; each answer's rate and the file it cites: {seen}"


async def test_a_retired_document_names_no_version_that_still_answers(stack: Stack) -> None:
    """A retired document is out of every search and answer. While its newest version waits for its reading it names
    no version that still answers; restored, it names that version again."""
    src, _, _ = await indexed_help(stack)
    second = (await upload(stack.client, src["id"], "help.pdf", CHANGED_HELP))["fileId"]
    stack.readings.pending[second] = 1
    data(await stack.client.post(f"/v1/sources/{src['id']}/sync"))
    waiting = await only_item(stack.client, src["id"])
    retired = data(await stack.client.put(f"/v1/items/{waiting['id']}/retired", json={}))
    restored = data(await stack.client.delete(f"/v1/items/{waiting['id']}/retired"))
    named = (waiting.get("answeringVersion"), retired.get("answeringVersion"), restored.get("answeringVersion"))
    assert named == ("v1", None, "v1"), named


async def two_copies(stack: Stack) -> tuple[str, tuple[str, str, str], tuple[str, str, str]]:
    """A base that reads one text in two sources: the base, then for the older and the newer copy the source, the item
    and the file."""
    src, kb, first = await indexed_help(stack)
    body = {"type": "file", "name": "Branch PDFs", "collection": "Help", "owner": OWNER, "kbIds": [kb["id"]]}
    other = data(await stack.client.post("/v1/sources", json=body), 201)
    second = await upload(stack.client, other["id"], "help-copy.pdf", HELP)
    assert data(await stack.client.post(f"/v1/sources/{other['id']}/sync"))["counts"]["upserted"] == 1
    older = (src["id"], (await only_item(stack.client, src["id"]))["id"], first)
    newer = (other["id"], (await only_item(stack.client, other["id"]))["id"], second["fileId"])
    return kb["id"], older, newer


async def every_answer(stack: Stack, kb_id: str) -> dict[str, list[tuple[str, str | None]]]:
    """For each search lane, every passage of the early repayment section it answers with: the document and the file."""
    out: dict[str, list[tuple[str, str | None]]] = {}
    for lane, question in (("keyword", IN_ITS_WORDS), ("meaning", PARAPHRASE)):
        found = await stack.search(kb_id, question)
        out[lane] = [
            (p["itemId"], p.get("fileId"))
            for p in found["passages"]
            if lane in p["lanes"] and p["section"].endswith("Early repayment")
        ]
    return out


def once(item_id: str, file_id: str) -> dict[str, list[tuple[str, str | None]]]:
    return {lane: [(item_id, file_id)] for lane in ("keyword", "meaning")}


async def test_of_two_copies_one_retired_and_one_being_read_the_one_being_read_answers_once(stack: Stack) -> None:
    """The newer copy is retired and the older one waits for its new version's reading: each lane finds the text once,
    from the document being read, at its last indexed version."""
    kb_id, older, newer = await two_copies(stack)
    data(await stack.client.put(f"/v1/items/{newer[1]}/retired", json={}))
    changed = (await upload(stack.client, older[0], "help.pdf", CHANGED_HELP))["fileId"]
    stack.readings.pending[changed] = 1
    data(await stack.client.post(f"/v1/sources/{older[0]}/sync"))
    assert (await only_item(stack.client, older[0]))["status"] == "processing"
    assert await every_answer(stack, kb_id) == once(older[1], older[2])


async def test_a_copy_whose_new_version_failed_does_not_win_over_a_copy_indexed_after_its_answering_version(
    stack: Stack,
) -> None:
    """The copies are ordered by when the version that answers was indexed. A failed reading of a newer file is not
    that, so the copy indexed last goes on answering, once."""
    kb_id, older, newer = await two_copies(stack)
    assert await every_answer(stack, kb_id) == once(newer[1], newer[2])
    await upload(stack.client, older[0], "help.pdf", DAMAGED_PDF)
    data(await stack.client.post(f"/v1/sources/{older[0]}/sync"))
    assert (await only_item(stack.client, older[0]))["status"] == "failed"
    assert await every_answer(stack, kb_id) == once(newer[1], newer[2])


async def test_an_outdated_copy_neither_hides_the_other_nor_is_the_other_said_to_be_left_out(stack: Stack) -> None:
    """A base leaves outdated documents out, so the newer copy marked outdated answers nothing: the older one is found,
    and its page does not say search leaves it out for that copy."""
    kb_id, older, newer = await two_copies(stack)
    data(await stack.client.put(f"/v1/items/{newer[1]}/outdated", json={"note": "Superseded."}))
    assert await every_answer(stack, kb_id) == once(older[1], older[2])
    shown = await only_item(stack.client, older[0])
    assert ("duplicateOf" in shown, shown.get("warning")) == (False, None), shown


async def test_a_copy_left_out_of_search_does_not_say_its_last_version_answers(stack: Stack) -> None:
    """Of two copies the older is left out, so while its new version waits for a reading nothing of it answers and its
    page does not say an earlier version does."""
    kb_id, older, newer = await two_copies(stack)
    changed = (await upload(stack.client, older[0], "help.pdf", CHANGED_HELP))["fileId"]
    stack.readings.pending[changed] = 1
    data(await stack.client.post(f"/v1/sources/{older[0]}/sync"))
    assert await every_answer(stack, kb_id) == once(newer[1], newer[2])
    shown = await only_item(stack.client, older[0])
    assert ("duplicateOf" in shown, shown.get("answeringVersion")) == (True, None), shown


@pytest.mark.parametrize("decision", ["none yet", "reject"])
async def test_a_change_already_held_or_rejected_is_not_split_again_by_later_syncs(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """The newest file's text waits for a decision, or was rejected: later syncs read its kept reading and stop there.
    Splitting it runs the source's model steps, which are paid for, and its result would be thrown away each time."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    split: list[str] = []
    plain = KnowledgeService._chunks  # pyright: ignore[reportPrivateUsage]

    async def chunks(self: KnowledgeService, *a: Any, **k: Any) -> Any:
        split.append(k["item_id"])
        return await plain(self, *a, **k)

    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        if decision == "reject":
            data(await client.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "reject"}))
        monkeypatch.setattr(KnowledgeService, "_chunks", chunks)
        runs = [await sync_run(client, src["id"]) for _ in range(2)]
        waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        item = await only_item(client, src["id"])
    seen = ([r["status"] for r in runs], split, [c["id"] for c in waiting], item["version"])
    assert seen == (["success"] * 2, [], [held["id"]] if decision == "none yet" else [], "v1"), seen
    # The document still answers as before, so the history does not say these syncs updated it.
    said = [(r["counts"]["upserted"], r["counts"]["unchanged"], r["documents"]["total"]) for r in runs]
    assert said == [(0, 1, 0)] * 2, said


async def test_the_answering_version_is_read_again_after_a_reader_change_while_its_next_one_waits(
    engine: AsyncEngine, tenant: str
) -> None:
    """A sync reads the newest file, which waits for a decision, so the version that answers would keep an older
    reader's text. With `readAgain` on, it is read again once in the background, as the same version, and the change
    still waits."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    mine = kb_items.c.tenant_id == tenant
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        with isolation.tenant_wide("test: read by an older reader", tenant_id=tenant):
            async with isolation.isolated_tx(engine) as conn:
                today = (await conn.execute(sa.select(kb_items.c.read_with).where(mine))).scalar_one()
                await conn.execute(sa.update(kb_items).where(mine).values(read_with="reading-1:auto:eng"))
        data(await client.patch(f"/v1/sources/{src['id']}", json={"parsing": {"readAgain": True}}))
        for _ in range(2):
            await sync_run(client, src["id"])
            for run in data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]:
                await finished(client, run["id"])
        runs = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]
        with isolation.tenant_wide("test: read by today's reader", tenant_id=tenant):
            async with isolation.isolated_tx(engine) as conn:
                now = (await conn.execute(sa.select(kb_items.c.read_with, kb_items.c.version).where(mine))).one()
        waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        rebuilt = [r["counts"]["rebuilt"] for r in runs if "rebuilt" in r["counts"]]
    assert (now.read_with, now.version, rebuilt) == (today, 1, [1]), (now, runs)
    assert [c["id"] for c in waiting] == [held["id"]], waiting


async def test_a_file_indexed_as_an_earlier_change_is_approved_becomes_the_version_after_it(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sync splits a third file, numbered after the version it listed, while a held change is approved and takes
    that number. The same sync makes the file version 3, and the next one finds nothing new."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    plain, decided = KnowledgeStore.index_version, list[list[str]]()
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        kb, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"sync": {"changes": "apply"}}))
        data(await add(client, src["id"], await stored(fake, files, tenant, "rates.pdf", THIRD_RATES)))

        async def index_version(self: KnowledgeStore, *a: Any, **k: Any) -> Any:
            monkeypatch.undo()
            # Another caller's request: its own context, so it shares no transaction with the sync.
            decided.append(await asyncio.create_task(_approve(client, held["id"]), context=contextvars.Context()))
            return await plain(self, *a, **k)

        monkeypatch.setattr(KnowledgeStore, "index_version", index_version)
        asked = await client.post(f"/v1/sources/{src['id']}/sync")
        first = (asked.json()["data"]["status"], asked.json()["data"].get("errors"))
        between = (await only_item(client, src["id"]))["version"]
        second = (await sync_run(client, src["id"]))["status"]
        item = await only_item(client, src["id"])
        text = " ".join(c["text"] for c in data(await client.get(f"/v1/items/{item['id']}"))["detail"]["chunks"])
    seen = (decided, first, between, second, item["version"], "6.42" in text)
    assert seen == ([["approved"]], ("success", []), "v3", "success", "v3", True), seen


async def test_an_approval_that_meets_a_version_written_since_it_looked_is_recorded_as_superseded(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The document takes its next version between an approval's look at it and the approval's write: the approval is
    refused because the document changed, the change is recorded as superseded and the version written first stands."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    plain = KnowledgeStore.index_version

    async def index_version(self: KnowledgeStore, tenant_id: str, item: Any, *a: Any, **k: Any) -> Any:
        async def other() -> None:
            with isolation.tenant_wide("test: another writer's version", tenant_id=tenant):
                async with isolation.isolated_tx(engine) as c:
                    mine = sa.update(kb_items).where(kb_items.c.tenant_id == tenant, kb_items.c.id == item["id"])
                    await c.execute(mine.values(version=2, title="Written first"))

        await asyncio.create_task(other(), context=contextvars.Context())
        return await plain(self, tenant_id, item, *a, **k)

    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        monkeypatch.setattr(KnowledgeStore, "index_version", index_version)
        answer = await client.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "approve"})
        monkeypatch.undo()
        item = await only_item(client, src["id"])
        status = data(await client.get(f"/v1/knowledge-changes/{held['id']}"))["status"]
    refused = (answer.status_code, answer.json().get("error", {}).get("code"))
    assert refused == (409, "document_changed"), answer.text
    seen = (status, item["version"], item["title"])
    assert seen == ("superseded", "v2", "Written first"), (status, item)


async def test_an_approval_stopped_to_break_a_deadlock_is_written_whole_the_second_time(
    engine: AsyncEngine, tenant: str
) -> None:
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        with stopped(engine, r"INSERT INTO kb_units\b", times=1):
            body = {"ids": [held["id"]], "decision": "approve"}
            decided = data(await client.post("/v1/knowledge-changes/decide", json=body))
        item = await only_item(client, src["id"])
    assert ([c["status"] for c in decided], item["version"]) == (["approved"], "v2"), (decided, item)


@pytest.mark.parametrize("deleted", ["the source", "the document"])
async def test_the_change_that_waits_on_a_deleted_document_is_closed_and_stays_readable(
    engine: AsyncEngine, tenant: str, deleted: str
) -> None:
    """A change waits for a decision when its document goes, alone or with its source: nothing is left to decide, so
    it leaves the open list and its count, and reads among the closed ones, with its texts."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)
        item = await only_item(client, src["id"])
        path = f"/v1/sources/{src['id']}" if deleted == "the source" else f"/v1/items/{item['id']}"
        assert (await client.delete(path)).status_code == 204
        waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))
        closed = data(await client.get("/v1/knowledge-changes", params={"view": "resolved"}))["data"]
        one = data(await client.get(f"/v1/knowledge-changes/{held['id']}"))
    assert (waiting["data"], waiting["viewCounts"]["open"]) == ([], 0), waiting
    assert [(c["id"], c["status"]) for c in closed] == [(held["id"], "superseded")], closed
    assert (one["status"], one["canDecide"], one["after"]) == ("superseded", False, held["after"]), one


@pytest.mark.parametrize("first", ["the delete", "the approval"])
async def test_a_change_decided_as_its_source_is_deleted_ends_in_the_state_written_first(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """The source is deleted between an approval's checks and its write: the change is closed as superseded, and the
    approval is refused because the document changed. An approval written first stays approved after the delete."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    plain, gone = KnowledgeService._apply_held, list[int]()  # pyright: ignore[reportPrivateUsage]
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)

        async def delete() -> int:
            return (await client.delete(f"/v1/sources/{src['id']}")).status_code

        async def apply_held(self: KnowledgeService, *a: Any, **k: Any) -> Any:
            if first == "the delete":
                gone.append(await asyncio.create_task(delete(), context=contextvars.Context()))
            return await plain(self, *a, **k)

        monkeypatch.setattr(KnowledgeService, "_apply_held", apply_held)
        body = {"ids": [held["id"]], "decision": "approve"}
        decided = await client.post("/v1/knowledge-changes/decide", json=body)
        answer = decided.json()["error"]["code"] if decided.is_error else [c["status"] for c in data(decided)]
        if first == "the approval":
            gone.append(await delete())
        status = data(await client.get(f"/v1/knowledge-changes/{held['id']}"))["status"]
    want = (409, "document_changed", "superseded") if first == "the delete" else (200, ["approved"], "approved")
    seen = (decided.status_code, answer, status)
    assert (gone, seen) == ([204], want), (gone, seen)
