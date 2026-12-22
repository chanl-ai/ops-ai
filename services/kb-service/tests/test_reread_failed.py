"""Files whose stored reading lost why a page was not read, by failure mode: Retry failed leaves the drawing failed; a
full sync reads a fine file again and pays for its pictures twice; a re-read stopped part way never finishes, or runs
twice.

The seam is kb-service's sync and retry routes, into a real documents-service in this process through the client
kb-service deploys with. The old reading is made by documents-service itself, with `not_described` writing what it
wrote before pages carried a code, under the reader version that was current then."""

from __future__ import annotations

import asyncio
import contextvars
import io
import shutil
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

import ops_documents.readings as documents_readings
from ops_documents import picture_reading
from ops_documents.app import create_documents_app
from ops_documents.document_types import DocumentTypes
from ops_documents.extraction import Extractor
from ops_documents.files import Files
from ops_documents.readings import Readings
from ops_documents.store import DocumentTypesStore, ExtractionsStore, ReadingsStore
from ops_documents.store.extractions import service_outbox
from ops_documents.store.readings import FINISHED_EVENT
from ops_documents_client import DocumentsClient
from ops_identity import Auth, ServiceClient, dev_service_signer
from ops_ingest.reading import Page
from ops_kb.files import FilesServiceIntake
from ops_kb.readings import DocumentsReadings
from ops_service_kit.model_calls import ModelCallError
from ops_service_kit.settings import Settings
from ops_store import background, isolation

from .conftest import ROOT, kb_client
from .files_fake import FakeFilesService
from .pdfs import blank_scan_pdf
from .test_bases_and_sources import data
from .test_readings import documents

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="a page is only a drawing once OCR looked")


@pytest.fixture(scope="module", autouse=True)
def documents_tables(database_url: str) -> None:
    command.upgrade(Config(str(ROOT.parent / "documents-service" / "alembic.ini")), "head")


@pytest.fixture(autouse=True)
async def _supervisor() -> AsyncIterator[None]:
    async with background.supervisor():
        yield


class Seeing:
    """The model edge: describes each page picture it is sent, except the calls in `refuse`."""

    def __init__(self, refuse: set[int] | None = None) -> None:
        self.refuse, self.calls = refuse or set(), 0

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> Any:
        self.calls += 1
        if self.calls in self.refuse:
            raise ModelCallError("refused", code="upstream_failed", status=502)
        return {"text": "", "description": "Three boxes joined by arrows."}


class Policy:
    def __init__(self, on: bool) -> None:
        self.on = on

    async def read(self, tenant: str, team: str) -> bool:
        return self.on


class _OwnContext(httpx.AsyncBaseTransport):
    """Each call runs in a context of its own, as in another process: kb-service's open transaction and tenant scope
    do not reach documents-service."""

    def __init__(self, app: Any) -> None:
        self.inner, self.context = httpx.ASGITransport(app=app), contextvars.copy_context()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await asyncio.create_task(self.inner.handle_async_request(request), context=self.context.copy())


@dataclass
class Stack:
    kb: httpx.AsyncClient
    readings: Readings
    files: FakeFilesService
    model: Seeing
    engine: AsyncEngine
    tenant: str
    base: str
    source: str

    async def add(self, name: str, body: bytes) -> None:
        f = await self.files.client().write(
            self.tenant, "team_ops", body, name=name, mime="application/pdf", purpose="knowledge_source",
            uploaded_by="james",
        )  # fmt: skip
        await self.files.client(service="scanner", scopes=["files:decide"]).report_scan(
            self.tenant, f.file.id, status="clean", engine="clamav"
        )
        data(await self.kb.post(f"/v1/sources/{self.source}/files", json={"fileIds": [f.file.id]}))

    async def sync(self, *, full: bool = False) -> dict[str, Any]:
        return data(await self.kb.post(f"/v1/sources/{self.source}/sync", json={"full": full}))

    async def read_and_told(self) -> None:
        """documents-service finishes what is queued, and kb-service hears it as reading.finished."""
        await self.readings.drain()
        for fid in data(await self.kb.get(f"/v1/sources/{self.source}"))["config"]["fileIds"]:
            event = {"name": "reading.finished", "key": f"reading.finished:{fid}", "teamId": "team_ops"}
            told = await self.kb.post(
                "/v1/events", json={**event, "payload": {"fileId": fid}}, headers=documents(self.tenant, "team_ops")
            )
            assert told.status_code == 202, told.text

    async def retry_failed(self) -> None:
        data(await self.kb.post(f"/v1/knowledge-bases/{self.base}/retry-failed"))

    async def item(self) -> dict[str, Any]:
        return data(await self.kb.get(f"/v1/sources/{self.source}/items"))["data"][0]

    async def readings_finished(self) -> int:
        """How many times documents-service finished a reading for this tenant."""
        o = service_outbox
        q = sa.select(o.c.event_key).where(o.c.tenant_id == self.tenant, o.c.name == FINISHED_EVENT)
        with isolation.tenant_wide("test: the tenant's outbox rows", tenant_id=self.tenant):
            async with isolation.isolated_tx(self.engine) as conn:
                return len((await conn.execute(q)).all())


def documents_app(engine: AsyncEngine, tenant: str, files: Files, reader: Readings) -> Any:
    extractor = Extractor(files, ExtractionsStore(engine), None, None, readings=reader)
    types = DocumentTypes(DocumentTypesStore(engine), files, extractor, None)
    extractor.types = types
    auth = Auth.for_dev(Settings(), audience="documents", name="james", email="j@x", tenant_id=tenant)
    return create_documents_app(engine=engine, extractor=extractor, document_types=types, auth=auth, readings=reader)


@pytest.fixture
def model() -> Seeing:
    return Seeing(refuse={2})


@pytest.fixture
def policy() -> Policy:
    return Policy(on=False)


@pytest.fixture
async def stack(engine: AsyncEngine, tenant: str, model: Seeing, policy: Policy) -> AsyncIterator[Stack]:
    files = FakeFilesService()
    seen = Files(files.client(service="documents", scopes=["files:view", "files:edit"]))
    readings = Readings(
        seen, ReadingsStore(engine), pictures=picture_reading.PictureReading(model, policy)
    )  # fmt: skip
    app = documents_app(engine, tenant, seen, readings)
    http = httpx.AsyncClient(transport=_OwnContext(app), base_url="http://documents")
    client = DocumentsClient(
        ServiceClient(http, dev_service_signer(), "kb", "documents", ["documents:view", "documents:run"])
    )
    async with (
        http,
        kb_client(engine, tenant, files=FilesServiceIntake(files.client()), readings=DocumentsReadings(client)) as kb,
    ):
        made = await kb.post("/v1/knowledge-bases", json={"name": "Plans", "owner": "james@harborpine.example"})
        base = data(made, 201)["id"]
        body = {"type": "file", "name": "Site plans", "owner": "james@harborpine.example", "kbIds": [base]}
        source = data(await kb.post("/v1/sources", json=body), 201)["id"]
        yield Stack(kb, readings, files, model, engine, tenant, base, source)


@pytest.fixture
def as_before() -> Iterator[pytest.MonkeyPatch]:
    """documents-service as it stored readings before pages carried a code, until `undo()`: a picture's note with no
    code, under reader version reading-7."""

    def old(page: Page, why: str) -> Page:
        reason = f"{picture_reading.NOT_DESCRIBED}{why}."
        if page.source == "none":
            return page.model_copy(update={"unread_reason": reason, "unread_code": None})
        return page.model_copy(update={"warnings": [*page.warnings, reason]})

    patch = pytest.MonkeyPatch()
    patch.setattr(picture_reading, "not_described", old)
    patch.setattr(documents_readings, "READER_VERSION", "reading-7")
    yield patch
    patch.undo()


async def failed_the_old_way(s: Stack, as_before: pytest.MonkeyPatch) -> None:
    """A drawing whose stored reading lost why, so the item failed as no_text; documents-service is today's after."""
    await s.add("floor-plan.pdf", blank_scan_pdf())
    await s.sync()
    await s.read_and_told()
    item = await s.item()
    assert (item["status"], item.get("errorClass")) == ("failed", "no_text"), item
    as_before.undo()


def shown(item: dict[str, Any]) -> tuple[Any, ...]:
    return (item["status"], item.get("errorClass"), item.get("error"), item.get("warning"))


async def test_retry_failed_reads_a_no_text_drawing_again_once_and_indexes_it_with_a_note(
    stack: Stack, as_before: pytest.MonkeyPatch
) -> None:
    await failed_the_old_way(stack, as_before)
    before = await stack.readings_finished()
    await stack.retry_failed()
    await stack.read_and_told()
    item = await stack.item()
    assert item["status"] == "indexed" and "No text was found" in str(item.get("warning")), shown(item)
    await stack.sync(full=True)
    await stack.readings.drain()
    again = await stack.readings_finished() - before
    assert again == 1, f"the file was read again {again} times"


@pytest.mark.parametrize("policy", [Policy(on=True)])
async def test_a_full_sync_does_not_read_a_fine_file_again_or_call_the_model(
    stack: Stack, as_before: pytest.MonkeyPatch
) -> None:
    """A fine file that could be picked by mistake: a page of text, a described drawing, and a drawing the model
    refused whose reason carries no code."""
    await stack.add("review.pdf", _text_then_two_drawings())
    await stack.sync()
    await stack.read_and_told()
    item = await stack.item()
    assert item["status"] == "indexed", shown(item)
    as_before.undo()
    read, asked = await stack.readings_finished(), stack.model.calls
    assert asked == 2, f"{asked} pictures were sent on the first reading"
    await stack.sync(full=True)
    await stack.readings.drain()
    now = (await stack.readings_finished() - read, stack.model.calls - asked)
    assert now == (0, 0), f"new readings and model calls on a full sync: {now}"


async def test_a_reread_stopped_part_way_finishes_on_the_next_attempt_and_runs_once(
    stack: Stack, as_before: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    await failed_the_old_way(stack, as_before)
    before = await stack.readings_finished()
    store, stops = stack.readings.store, list[int]()
    finish = store.finish

    async def stopped_once(*args: Any, **kwargs: Any) -> Any:
        if not stops:
            stops.append(1)
            raise asyncio.CancelledError  # the process stops after the page is read and before the reading ends
        return await finish(*args, **kwargs)

    monkeypatch.setattr(store, "finish", stopped_once)
    await stack.retry_failed()
    await stack.readings.drain()
    assert stops and await stack.readings_finished() == before, "the re-read was not stopped part way"
    await stack.sync(full=True)  # asked again while unfinished
    await stack.readings.resume()
    await stack.read_and_told()
    item = await stack.item()
    assert item["status"] == "indexed" and "No text was found" in str(item.get("warning")), shown(item)
    await stack.sync(full=True)
    await stack.readings.drain()
    again = await stack.readings_finished() - before
    assert again == 1, f"the file was read again {again} times"


def _text_then_two_drawings() -> bytes:
    """A page of text, then two pages holding only a drawing of boxes and arrows."""
    img = Image.new("RGB", (900, 500), "white")
    draw = ImageDraw.Draw(img)
    for x in (60, 340, 620):
        draw.rectangle([x, 200, x + 200, 300], outline="black", width=3)
    draw.line([260, 250, 340, 250], fill="black", width=3)
    draw.line([540, 250, 620, 250], fill="black", width=3)
    png = io.BytesIO()
    img.save(png, "PNG")
    out = io.BytesIO()
    c = Canvas(out)
    c.drawString(72, 700, "Claims intake review: the event queue went live in three regions.")
    c.showPage()
    for _ in range(2):
        png.seek(0)
        c.drawImage(ImageReader(png), 72, 300, width=450, height=250)  # pyright: ignore[reportUnknownMemberType]
        c.showPage()
    c.save()
    return out.getvalue()
