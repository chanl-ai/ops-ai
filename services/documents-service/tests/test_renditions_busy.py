"""A busy converter, by failure mode: a worker that turns the file away with 503 leaves the file read as text for a day
instead of being asked again at once; and one that stays busy ends the reading as failed with its reason rather than
as a reading that looks complete. The wait between asks is the time the worker names, never past a cap, and long enough
for a conversion to end. The worker is faked at its HTTP edge, behind the real HttpConverter."""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from ops_documents.renditions import DOCX, HttpConverter
from ops_identity import ServiceClient
from ops_service_kit.settings import Settings

from .conftest import OPS, Make
from .test_renditions import NOTE_PAGES, drawn, note

# The longest three asks can span: two waits at the cap of 30 s the reading never waits past. A conversion runs up to
# the worker's own timeout (90 s), which three asks cannot cover; this is the part of it they can.
LONG_CONVERSION_S = 60.0


class Worker:
    """The converter worker answering 503 with Retry-After to its first `busy` requests, and to every request while
    `busy_now` says so, then the drawn pages."""

    def __init__(
        self, busy: int = 0, *, retry_after: int | str = 0, busy_now: Callable[[], bool] | None = None
    ) -> None:
        self.busy, self.retry_after, self.busy_now, self.requests = busy, str(retry_after), busy_now, 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.requests <= self.busy or (self.busy_now is not None and self.busy_now()):
            return httpx.Response(
                503, headers={"Retry-After": self.retry_after}, json={"error": "the converter is busy"}
            )
        return httpx.Response(200, content=drawn(*NOTE_PAGES), headers={"Content-Type": "application/pdf"})


@dataclass
class Waits:
    """The reading's waits on a clock of its own: `said` holds each wait of a second or more, and `now` the sum of
    them, which is the time that has passed for the worker."""

    now: float = 0.0
    said: list[float] = field(default_factory=lambda: [])


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Waits:
    """Waits of a second or more are counted, not slept; the short polls of the test itself still run."""
    clock, real_sleep = Waits(), asyncio.sleep

    async def sleep(delay: float, result: Any = None) -> Any:
        if delay >= 1:
            clock.said.append(delay)
            clock.now += delay
            delay = 0
        return await real_sleep(delay, result)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return clock


def converter_says() -> int:
    """The seconds the converter worker tells a turned-away client to wait, read from the worker's own module (it uses
    only the standard library) so a change there changes what the reading is tested against."""
    path = Path(__file__).resolve().parents[3] / "deploy" / "images" / "converter" / "server.py"
    spec = importlib.util.spec_from_file_location("converter_server", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return int(module.RETRY_AFTER_S)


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


@pytest.mark.parametrize(("said", "waited"), [(7, 7.0), (120, 30.0)], ids=["the time named", "capped at 30 s"])
async def test_a_busy_converter_is_asked_again_after_the_wait_it_names_and_never_after_more_than_30_s(
    make: Make, waits: Waits, said: int, waited: float
) -> None:
    """The wait holds one of the reading slots, so it is the worker's Retry-After and no longer than the cap."""
    s = make(converter=converter(Worker(busy=99, retry_after=said)))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await settled(s, c, fid)
    assert got["error"]["code"] == "converter_busy", got
    assert waits.said == [waited, waited], f"a Retry-After of {said} s was waited as {waits.said}"


async def test_three_asks_spaced_by_what_the_converter_says_last_as_long_as_a_conversion_in_front_of_them(
    make: Make, waits: Waits
) -> None:
    """A busy worker has room again when the conversion in front ends. This one is busy for LONG_CONVERSION_S on the
    reading's clock and asks to be tried again after the seconds the converter really says
    (deploy/images/converter/server.py): a reading that gives up sooner fails with the worker about to have room."""
    said = converter_says()
    s = make(converter=converter(Worker(retry_after=said, busy_now=lambda: waits.now < LONG_CONVERSION_S)))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await settled(s, c, fid)
    assert got["status"] == "done" and got["renditionId"], (
        f"the converter says to wait {said} s; the reading asked 3 times over {waits.now:.0f} s ({waits.said}) and "
        f"gave up with a conversion of {LONG_CONVERSION_S:.0f} s still running: {got.get('error')}"
    )
