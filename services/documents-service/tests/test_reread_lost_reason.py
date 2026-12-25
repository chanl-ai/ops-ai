"""Stored readings that lost why a page was not read, by failure mode: a drawing is served the old reading for ever, so
it can never be told from a page nobody looked at; a fine file is read again and pays for its pictures twice; a re-read
stopped part way never finishes, or runs twice; looking at a reading spends a model call; an old drawing refused
again while it is looked at is marked as refused for good, so Retry never reads it again.

The seam is the readings route. The old reading is made by this service, with `not_described` writing what it wrote
before pages carried a code, under the reader version that was current then."""

from __future__ import annotations

import asyncio
import io
import shutil
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncEngine

import ops_documents.readings as readings_module
from ops_documents import picture_reading
from ops_documents.store.extractions import service_outbox
from ops_documents.store.readings import FINISHED_EVENT
from ops_ingest.reading import Page

from .conftest import OPS, Make, Service, tenant_outbox
from .test_extractions import Floor, Models
from .test_picture_reading import Policy, Seeing, later, pdf

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="a page is only a drawing once OCR looked")

ASKED = {"ocr": "auto", "pictureSensitivity": "internal"}


def blank_scan() -> bytes:
    """A page that is only a blank picture: no text, even by OCR."""
    out = io.BytesIO()
    Image.new("L", (620, 877), 255).save(out, "PDF", resolution=75.0)
    return out.getvalue()


@pytest.fixture
def as_before() -> Iterator[pytest.MonkeyPatch]:
    """This service as it stored readings before pages carried a code, until `undo()`."""

    def old(page: Page, why: str) -> Page:
        reason = f"{picture_reading.NOT_DESCRIBED}{why}."
        if page.source == "none":
            return page.model_copy(update={"unread_reason": reason, "unread_code": None})
        return page.model_copy(update={"warnings": [*page.warnings, reason]})

    patch = pytest.MonkeyPatch()
    patch.setattr(picture_reading, "not_described", old)
    patch.setattr(readings_module, "READER_VERSION", "reading-7")
    yield patch
    patch.undo()


async def ask(s: Service, c: httpx.AsyncClient, file_id: str) -> dict[str, Any]:
    """A knowledge read asked for, what it queued finished, and the reading as it then stands."""
    await c.post("/v1/documents/readings", json={"fileId": file_id, **ASKED}, headers=OPS)
    assert s.extractor.readings is not None
    await s.extractor.readings.drain()
    return (await c.get(f"/v1/documents/readings/{file_id}", params=ASKED, headers=OPS)).json()["data"]


async def view(s: Service, c: httpx.AsyncClient, file_id: str) -> None:
    """The reading looked at, as it is, and whatever that started finished."""
    await c.get(f"/v1/documents/readings/{file_id}", params=ASKED, headers=OPS)
    assert s.extractor.readings is not None
    await s.extractor.readings.drain()


async def finished(engine: AsyncEngine, tenant: str) -> int:
    """How many times a reading has finished for this tenant."""
    o = service_outbox
    q = sa.select(o.c.event_key).where(o.c.tenant_id == tenant, o.c.name == FINISHED_EVENT)
    return len(await tenant_outbox(engine, tenant, q))


async def test_a_drawing_stored_without_why_is_read_again_once(
    make: Make, engine: AsyncEngine, tenant: str, as_before: pytest.MonkeyPatch
) -> None:
    s = make(Models(), Floor(), pictures=picture_reading.PictureReading(Seeing(), Policy(on=False)))
    async with s.client as c:
        fid = await s.stored(blank_scan(), name="floor-plan.pdf", mime="application/pdf")
        old = await ask(s, c, fid)
        assert old["pages"][0]["unreadCode"] is None, old["pages"][0]
        as_before.undo()
        before = await finished(engine, tenant)
        new = await ask(s, c, fid)
        await ask(s, c, fid)
    page = new["pages"][0]
    assert page["unreadCode"] == "no_words", page
    assert page["unreadReason"].startswith(picture_reading.NOT_DESCRIBED), page
    again = await finished(engine, tenant) - before
    assert again == 1, f"the file was read again {again} times"


async def test_a_fine_file_is_not_read_again_and_no_picture_is_sent_twice(
    make: Make, engine: AsyncEngine, tenant: str, as_before: pytest.MonkeyPatch
) -> None:
    """A fine file that could be picked by mistake: a page of text, a described drawing, and a drawing the model
    refused whose reason carries no code."""
    model = Seeing("images_not_cleared", on_calls={2})
    s = make(Models(), Floor(), pictures=picture_reading.PictureReading(model, Policy()))
    async with s.client as c:
        fid = await s.stored(pdf("text", "picture", "picture"), name="review.pdf", mime="application/pdf")
        old = await ask(s, c, fid)
        assert [p["source"] for p in old["pages"]] == ["text", "model", "none"], old["pages"]
        as_before.undo()
        read, asked = await finished(engine, tenant), len(model.calls)
        await ask(s, c, fid)
    now = (await finished(engine, tenant) - read, len(model.calls) - asked)
    assert now == (0, 0), f"new readings and model calls on asking again: {now}"


async def test_a_reread_stopped_part_way_finishes_on_the_next_attempt_and_runs_once(
    make: Make, engine: AsyncEngine, tenant: str, as_before: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = make(Models(), Floor(), pictures=picture_reading.PictureReading(Seeing(), Policy(on=False)))
    async with s.client as c:
        fid = await s.stored(blank_scan(), name="floor-plan.pdf", mime="application/pdf")
        await ask(s, c, fid)
        as_before.undo()
        before = await finished(engine, tenant)
        readings = s.extractor.readings
        assert readings is not None
        finish, stops = readings.store.finish, list[int]()

        async def stopped_once(*args: Any, **kwargs: Any) -> Any:
            if not stops:
                stops.append(1)
                raise asyncio.CancelledError  # the process stops after the page is read and before the reading ends
            return await finish(*args, **kwargs)

        monkeypatch.setattr(readings.store, "finish", stopped_once)
        await ask(s, c, fid)
        assert stops and await finished(engine, tenant) == before, "the re-read was not stopped part way"
        await c.post("/v1/documents/readings", json={"fileId": fid, **ASKED}, headers=OPS)  # asked while unfinished
        await readings.resume()
        new = await ask(s, c, fid)
    assert new["status"] == "done" and new["pages"][0]["unreadCode"] == "no_words", new
    again = await finished(engine, tenant) - before
    assert again == 1, f"the file was read again {again} times"


async def test_looking_at_a_reading_with_a_picture_retry_due_calls_no_model(make: Make) -> None:
    model = Seeing("rate_limited", on_calls={1})
    s = make(Models(), Floor(), pictures=picture_reading.PictureReading(model, Policy()))
    async with s.client as c:
        fid = await s.stored(blank_scan(), name="floor-plan.pdf", mime="application/pdf")
        await ask(s, c, fid)
        later(s, 11)
        await view(s, c, fid)
    assert len(model.calls) == 1, f"looking at the reading made {len(model.calls) - 1} model calls"


async def test_an_old_drawing_refused_again_keeps_no_words_and_retry_reads_it_once(
    make: Make, as_before: pytest.MonkeyPatch
) -> None:
    model = Seeing("rate_limited")
    s = make(Models(), Floor(), pictures=picture_reading.PictureReading(model, Policy()))
    async with s.client as c:
        fid = await s.stored(blank_scan(), name="floor-plan.pdf", mime="application/pdf")
        await ask(s, c, fid)
        as_before.undo()
        model.refuse = "images_not_cleared"  # refused for good from here on
        later(s, 11)
        await view(s, c, fid)
        seen = len(model.calls)
        retried = await ask(s, c, fid)
        first = len(model.calls) - seen
        await ask(s, c, fid)
    got = (retried["pages"][0]["unreadCode"], first, len(model.calls) - seen - first)
    assert got == ("no_words", 1, 0), f"code, model calls on Retry and on the next Retry: {got}"
