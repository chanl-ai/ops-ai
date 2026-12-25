"""A document whose newest version is not indexed yet, by failure mode: the indexed version leaving keyword or meaning
search while the new one waits, cannot be read or holds no text; its citation opening the new version's file; a
connected source letting go of the file the answering version was built from; a change held for review, then rejected,
leaving the document out of search and shown as processing with the held version's page picture; and a skipped copy
answering once it changes. Readings are
readings_fake.LocalReadings, the embedding model is vectors_fake.ConceptEmbedder and the connected system is
test_tool_sources.FakeTools. Files is the files-service fake where a test reads what Files holds (the connected source
and the held change), and kb-service's local file store elsewhere, as the meaning-search fixture sets it up."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_identity.fastapi import DEV_TEAM
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import FilesServiceIntake, KnowledgeFiles
from ops_service_kit.settings import Settings

from . import test_tool_sources as tool_source
from .conftest import kb_client
from .files_fake import FakeFilesService
from .pdfs import DAMAGED_PDF, RATES, blank_scan_pdf, policy_pdf
from .readings_fake import LocalReadings
from .test_add_existing_files import Drawn, add, stored
from .test_bases_and_sources import data
from .test_cleaning import PAGE, html_file, source_in
from .test_files_service_intake import _ScannedAtOnce  # pyright: ignore[reportPrivateUsage]
from .test_meaning_search import HELP, PARAPHRASE, SECTIONS, Stack
from .test_meaning_search import stack as stack  # noqa: PLC0414 - the fixture
from .test_readings import documents
from .test_sync import upload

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
        schedule=False,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb") as client:
        yield _Connected(client, fake, readings), tools


async def test_a_connected_source_keeps_the_answering_versions_file_until_the_new_version_is_indexed(
    connected: tuple[_Connected, tool_source.FakeTools], tenant: str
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
    assert (await kb.client.post("/v1/events", json=event, headers=documents(tenant))).status_code == 202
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
        assert (await client.post("/v1/events", json=event, headers=documents(tenant))).status_code == 202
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
