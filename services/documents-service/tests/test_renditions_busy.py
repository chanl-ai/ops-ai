"""A busy converter, by failure mode: a worker that turns the file away with 503 leaves the file read as text for a day
instead of being asked again at once; and one that stays busy ends the reading as failed with its reason rather than
as a reading that looks complete. The wait between asks is the time the worker names, never past a cap, and long enough
for a conversion to end. The worker is faked at its HTTP edge, behind the real HttpConverter.

The wait is the reading's job queued to be due again, holding no slot and no lease. No clock reaches a process from
outside, so a test reads how long the job waits from its row (`documents_jobs.available_at`), passes that time by
moving the due time back (as test_reading_jobs lapses a lease), and has the process claim the job as its poll does."""

from __future__ import annotations

import asyncio
import importlib.util
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.renditions import DOCX, HttpConverter
from ops_documents.store.jobs import READING, documents_jobs
from ops_identity import ServiceClient
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.dialect import db_epoch
from ops_store.jobs import QUEUED

from .conftest import OPS, Make
from .test_renditions import NOTE_PAGES, ask, drawn, note, read_all

# The longest three asks can span: two waits at the cap of 30 s the reading never waits past. A conversion runs up to
# the worker's own timeout (90 s), which three asks cannot cover; this is the part of it they can.
LONG_CONVERSION_S = 60.0
# Most times a test asks the worker for one file: the reading's own limit is three.
MOST_ASKS = 6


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
    """The reading's waits on a clock of its own: `said` holds each whole-second wait its job was queued for, and `now`
    the sum of them, which is the time that has passed for the worker."""

    now: float = 0.0
    said: list[float] = field(default_factory=lambda: [])


async def job_wait(engine: AsyncEngine, tenant: str) -> tuple[str, float]:
    """The tenant's reading job as the database holds it: its status, and the seconds until it is due on the
    database's own clock (negative once due). A test makes one file, so the tenant has one reading job."""
    t = documents_jobs
    q = sa.select(t.c.status, t.c.available_at - db_epoch()).where(t.c.tenant_id == tenant, t.c.kind == READING)
    with isolation.tenant_wide("test: read the tenant's reading job", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            status, due_in = (await conn.execute(q)).one()
    return str(status), float(due_in)


async def pass_the_wait(s: Any, engine: AsyncEngine) -> None:
    """The waiting job's time comes, and this process claims it and reads on, as its poll does."""
    t = documents_jobs
    q = (
        sa.update(t)
        .where(t.c.tenant_id == s.tenant, t.c.kind == READING, t.c.status == QUEUED)
        .values(available_at=0.0)
    )
    with isolation.tenant_wide("test: the tenant's waiting reading job comes due", tenant_id=s.tenant):
        async with isolation.isolated_tx(engine) as conn:
            await conn.execute(q)
    await s.extractor.readings.jobs.pump()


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
    """A knowledge read of the file, asked once and followed until it is done or failed. For a worker that names no
    wait: the job is due again at once, so this process asks again without a pause."""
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


async def waited_out(
    s: Any, engine: AsyncEngine, c: httpx.AsyncClient, fid: str, *, worker: Worker, waits: Waits
) -> dict[str, Any]:
    """`settled` for a worker that names a wait: each time the reading's job is queued to wait, the seconds it waits
    are recorded (`waits.said`, rounded up to the second since they are read a moment after they were set) and passed
    on the worker's clock, and the file must not have been asked for again before then."""
    asked = {"ocr": "off", "pictureSensitivity": "internal"}
    await c.post("/v1/documents/readings", json={"fileId": fid, **asked}, headers=OPS)
    got: dict[str, Any] = {}
    for _ in range(MOST_ASKS):
        await s.extractor.readings.drain()
        status, due_in = await job_wait(engine, s.tenant)
        got = (await c.get(f"/v1/documents/readings/{fid}", params=asked, headers=OPS)).json()["data"]
        if got["status"] in ("done", "failed"):
            return got
        assert status == QUEUED, f"the job of a reading that is waiting is {status!r}, not queued: {got}"
        assert worker.requests == len(waits.said) + 1, (
            f"the file was asked for {worker.requests} times with {len(waits.said)} wait(s) passed: asked again early"
        )
        waits.said.append(float(math.ceil(due_in)))
        waits.now += waits.said[-1]
        await pass_the_wait(s, engine)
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
    make: Make, engine: AsyncEngine, said: int, waited: float
) -> None:
    """The reading's job is due again after the worker's Retry-After and no later than the cap."""
    waits, worker = Waits(), Worker(busy=99, retry_after=said)
    s = make(converter=converter(worker))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await waited_out(s, engine, c, fid, worker=worker, waits=waits)
    assert got["error"]["code"] == "converter_busy", got
    assert waits.said == [waited, waited], f"a Retry-After of {said} s was queued as {waits.said}"


async def test_three_asks_spaced_by_what_the_converter_says_last_as_long_as_a_conversion_in_front_of_them(
    make: Make, engine: AsyncEngine
) -> None:
    """A busy worker has room again when the conversion in front ends. This one is busy for LONG_CONVERSION_S on the
    reading's clock and asks to be tried again after the seconds the converter really says
    (deploy/images/converter/server.py): a reading that gives up sooner fails with the worker about to have room."""
    said, waits = converter_says(), Waits()
    worker = Worker(retry_after=said, busy_now=lambda: waits.now < LONG_CONVERSION_S)
    s = make(converter=converter(worker))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await waited_out(s, engine, c, fid, worker=worker, waits=waits)
    assert got["status"] == "done" and got["renditionId"], (
        f"the converter says to wait {said} s; the reading asked 3 times over {waits.now:.0f} s ({waits.said}) and "
        f"gave up with a conversion of {LONG_CONVERSION_S:.0f} s still running: {got.get('error')}"
    )


@pytest.mark.parametrize("status", [502, 504])
async def test_a_502_or_504_from_the_converter_reads_the_file_as_text_and_draws_it_on_a_later_ask(
    make: Make, status: int
) -> None:
    """A proxy in front of the worker (502) or a conversion past its time (504) is neither a busy worker nor a refused
    file: the reading is not failed or asked again at once, even with a Retry-After, and the file is drawn later."""
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(status, headers={"Retry-After": "0"}, content=b"<html>gateway error</html>")
        return httpx.Response(200, content=drawn(*NOTE_PAGES), headers={"Content-Type": "application/pdf"})

    settings = Settings(environment="dev", documents_converter_url="http://127.0.0.1:9")
    http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://converter")
    s = make(
        converter=HttpConverter(
            ServiceClient.for_settings(settings, http, service="documents", audience="documents_converter")
        )
    )
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    readings = s.extractor.readings
    assert readings is not None
    start = readings.clock()
    async with s.client as c:
        text = await read_all(s, c, fid)
        asked_first = len(requests)
        await ask(s, c, fid, after_h=25, start=start)
        await readings.drain()
        later = await read_all(s, c, fid)
    assert text["status"] == "done" and text["renditionId"] is None, text
    assert [b["text"] for p in text["pages"] for b in p["blocks"]] == list(NOTE_PAGES)
    assert asked_first == 1, f"a {status} was asked again at once: {asked_first} requests"
    assert later["renditionId"] and len(requests) == 2, f"never drawn after the {status}: {later}"
