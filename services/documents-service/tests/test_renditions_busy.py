"""A busy converter, by failure mode: a worker that turns the file away with 503 leaves the file read as text for a day
instead of being asked again at once; and one that stays busy ends the reading as failed with its reason rather than
as a reading that looks complete. The worker is faked at its HTTP edge, behind the real HttpConverter."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from ops_documents.renditions import DOCX, HttpConverter
from ops_identity import ServiceClient
from ops_service_kit.settings import Settings

from .conftest import OPS, Make
from .test_renditions import NOTE_PAGES, drawn, note


class Worker:
    """The converter worker answering 503 with Retry-After to its first `busy` requests, then the drawn pages."""

    def __init__(self, busy: int) -> None:
        self.busy, self.requests = busy, 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.requests <= self.busy:
            return httpx.Response(503, headers={"Retry-After": "0"}, json={"error": "the converter is busy"})
        return httpx.Response(200, content=drawn(*NOTE_PAGES), headers={"Content-Type": "application/pdf"})


def converter(worker: Worker) -> HttpConverter:
    settings = Settings(environment="dev", documents_converter_url="http://127.0.0.1:9")
    http = httpx.AsyncClient(transport=httpx.MockTransport(worker), base_url="http://converter")
    return HttpConverter(
        ServiceClient.for_settings(settings, http, service="documents", audience="documents_converter")
    )


async def settled(s: Any, c: httpx.AsyncClient, fid: str) -> dict[str, Any]:
    """A knowledge read of the file, asked once and followed until it is done or failed. A retry may wait before it
    asks the worker again, so the wait is long and ends as soon as the reading does."""
    asked = {"ocr": "off", "pictureSensitivity": "internal"}
    await c.post("/v1/documents/readings", json={"fileId": fid, **asked}, headers=OPS)
    got: dict[str, Any] = {}
    for _ in range(3000):
        await s.extractor.readings.drain()
        got = (await c.get(f"/v1/documents/readings/{fid}", params=asked, headers=OPS)).json()["data"]
        if got["status"] in ("done", "failed"):
            return got
        await asyncio.sleep(0.01)
    raise AssertionError(f"the reading never ended: {got}")


async def test_a_converter_that_stays_busy_fails_the_reading_with_converter_busy_after_three_tries(make: Make) -> None:
    worker = Worker(busy=99)
    s = make(converter=converter(worker))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await settled(s, c, fid)
    assert got["status"] == "failed" and got["error"]["code"] == "converter_busy", got
    assert "pages" not in got and "facts" not in got and "renditionId" not in got, got
    assert worker.requests == 3, f"the file is asked for three times, not {worker.requests}"


async def test_a_converter_that_is_busy_once_is_asked_again_and_the_reading_finishes_drawn(make: Make) -> None:
    worker = Worker(busy=1)
    s = make(converter=converter(worker))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await settled(s, c, fid)
    assert got["status"] == "done" and got["renditionId"], f"read as text only, not drawn: {got}"
    assert [[b["text"] for b in p["blocks"]] for p in got["pages"]] == [[NOTE_PAGES[0]], [NOTE_PAGES[1]]], got
    assert worker.requests == 2, f"the busy answer was not retried: {worker.requests} request(s)"
