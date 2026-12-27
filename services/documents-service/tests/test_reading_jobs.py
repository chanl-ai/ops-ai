"""Readings that survive restarts and run once across servers, by failure mode: two processes read one file twice, a
model slower than a claim lets a second process take the reading and read its pages again, a stop counts
a try against the reading until a deploy fails it, a worker that lost its claim saves over the one that took
the reading over, a worker that lost its claim before it began marks the reading the other worker finished as reading
again, a worker that lost its claim after its last page ends the reading a second time, a worker that lost its claim
after it began rewrites what the one that took it recorded (the page count, the drawing, the end of drawing), a worker
that lost its claim and then meets a busy converter queues or fails a reading the one that took it already ended, and a
retaken reading pays the model again for a page it already paid for.

The seam is the process: two apps over one database and one set of files, each with its own model edge.
`Readings.resume()` starts a process's reading of what is queued and `drain()` waits for it, as today. A claim's
lease is the `lease_expires_at` column (float epoch seconds) of the `documents_jobs` row; a test lapses it with an
update, since no clock reaches a process from outside.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.picture_reading import PictureReading
from ops_documents.readings import Readings
from ops_documents.renditions import DOCX, HttpConverter
from ops_documents.store.extractions import service_outbox
from ops_documents.store.jobs import READING, Held, documents_jobs, jobs_for
from ops_documents.store.readings import FINISHED_EVENT, ReadingRow, ReadingsStore, documents_readings, reading_of_job
from ops_service_kit.model_calls import ModelCalls
from ops_store import isolation
from ops_store.jobs import LeaseLost

from .conftest import OPS, Make, Service, tenant_outbox
from .test_extractions import Floor, Models
from .test_picture_reading import PICTURES, Policy, pdf
from .test_renditions import note
from .test_renditions_busy import Worker, converter

# More than readings.SYNC_PAGES (5): a file this long is queued by the ask, not read inside it.
PAGES = 6
JOBS = sa.table("documents_jobs", sa.column("tenant_id", sa.String), sa.column("lease_expires_at", sa.Float))


@contextlib.contextmanager
def within(seconds: float) -> Generator[None]:
    """Fails the block with TimeoutError past `seconds`. asyncio.wait_for cannot bound `Readings.drain` here: with a row
    on `_queued` that nothing runs, drain loops without ever yielding, so the event loop never reaches a timer, while a
    signal is delivered to the main thread between bytecodes."""

    def fire(*_: object) -> None:
        raise TimeoutError(f"did not finish in {seconds} s")

    before = signal.signal(signal.SIGALRM, fire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


class Wire:
    """models-service as a process sees it: answers each page with `says`, and records the page asked and the
    X-Replay-Key sent. With `hold`, the first call waits until `release`, so the process is mid-read when the test
    acts."""

    def __init__(self, says: str, *, hold: bool = False) -> None:
        self.says, self.hold = says, hold
        self.calls: list[tuple[int, str | None]] = []
        self.asked, self.release = asyncio.Event(), asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)["messages"][1]["content"][0]["text"]  # "Page 2 of the document."
        self.calls.append((int(asked.split()[1]), request.headers.get("x-replay-key")))
        if self.hold and not self.asked.is_set():
            self.asked.set()
            await self.release.wait()
        answer = json.dumps({"text": "", "description": self.says})
        call = {"function": {"name": "final_result", "arguments": answer}}
        return httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [call]}}]})

    def models(self) -> ModelCalls:
        return ModelCalls(httpx.AsyncClient(base_url="http://models", transport=httpx.MockTransport(self)), "key")


async def _stopped(row: Any) -> None:
    return None


async def queued(make: Make, monkeypatch: pytest.MonkeyPatch, pages: int) -> tuple[Service, str]:
    """A file of `pages` picture pages asked to be read by a process that stops before it reads: queued, none read."""
    # Built with the picture reader, as the processes are: a reading asked of a service with none has no picture key.
    seed = make(Models(), Floor(), pictures=PictureReading(Wire("seed").models(), Policy()))
    monkeypatch.setattr(seed.extractor.readings, "_later", _stopped)
    async with seed.client as c:
        fid = await seed.stored(pdf(*["picture"] * pages), name="slides.pdf", mime="application/pdf")
        asked = await c.post("/v1/documents/readings", json={"fileId": fid, **PICTURES}, headers=OPS)
    assert asked.status_code == 202 and asked.json()["data"]["status"] == "queued", asked.text
    return seed, fid


def process(make: Make, seed: Service, wire: Wire) -> Service:
    """Another documents process over the seed's database and files, reading pictures through `wire`."""
    p = make(Models(), Floor(), pictures=PictureReading(wire.models(), Policy()))
    p.files.files, p.files.blobs = seed.files.files, seed.files.blobs
    return p


def readings_of(p: Service) -> Readings:
    assert p.extractor.readings is not None
    return p.extractor.readings


async def read_back(p: Service, fid: str) -> dict[str, Any]:
    async with p.client as c:
        got = await c.get(f"/v1/documents/readings/{fid}", params=PICTURES, headers=OPS)
    return got.json()["data"]


async def lapse_leases(engine: AsyncEngine, tenant: str) -> None:
    """A worker that went quiet is one whose lease ran out. Where there is no jobs table there is no lease to lapse."""
    async with engine.connect() as c:
        has = await c.run_sync(lambda sync: sa.inspect(sync).has_table("documents_jobs"))
    if not has:
        return
    with isolation.tenant_wide("test: lapse a tenant's job leases", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            await conn.execute(sa.update(JOBS).where(JOBS.c.tenant_id == tenant).values(lease_expires_at=0.0))


@dataclass
class Takeover:
    """Process A starts a reading and goes quiet mid page 1; process B takes the reading over and finishes it; then A
    wakes and answers."""

    first: Wire
    second: Wire
    body: dict[str, Any]


async def took_over(make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine) -> Takeover:
    seed, fid = await queued(make, monkeypatch, pages=PAGES)
    first, second = Wire("from A", hold=True), Wire("from B")
    a, b = process(make, seed, first), process(make, seed, second)
    await readings_of(a).resume()
    await asyncio.wait_for(first.asked.wait(), 10)
    await lapse_leases(engine, seed.tenant)
    await readings_of(b).resume()
    await readings_of(b).drain()
    first.release.set()
    await readings_of(a).drain()
    return Takeover(first, second, await read_back(b, fid))


async def test_two_processes_read_each_page_once_and_in_order_while_the_model_is_slower_than_a_claim(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=PAGES)
    wire = Wire("a diagram", hold=True)
    first, second = process(make, seed, wire), process(make, seed, wire)
    runner = readings_of(first).jobs
    runner.jobs.ttl, runner.renew_s = 2.0, 0.2
    # The first process is held mid page 1 when the second starts, so the reading is unfinished when the second looks.
    # They never render a page at the same moment: two PDF renders in one Python process abort it (pdfium).
    await readings_of(first).resume()
    await asyncio.wait_for(wire.asked.wait(), 10)
    # Past the claim as it was made: only its renewals still hold the reading for the first process.
    await asyncio.sleep(runner.jobs.ttl + 0.2)
    await readings_of(second).resume()
    await readings_of(second).drain()
    wire.release.set()
    await readings_of(first).drain()
    pages = [page for page, _ in wire.calls]
    assert pages == list(range(1, PAGES + 1)), (
        f"the model was asked for pages {pages}: each page is read once across both processes, in order"
    )
    body = await read_back(first, fid)
    assert body["status"] == "done" and [p["source"] for p in body["pages"]] == ["model"] * PAGES, body


@pytest.mark.lifespan_supervisor
async def test_a_reading_stopped_by_restarts_loses_no_try_and_finishes_when_a_process_stays_up(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=PAGES)
    # The reading's try limit is 3 (readings.MAX_TRIES): each stop below used to count one, so a fourth start failed it.
    for _ in range(3):
        wire = Wire("a diagram", hold=True)
        p = process(make, seed, wire)
        async with p.client, p.app.router.lifespan_context(p.app):
            await asyncio.wait_for(wire.asked.wait(), 10)
        await asyncio.wait_for(readings_of(p).drain(), 10)
    last = process(make, seed, Wire("a diagram"))
    async with last.client as c, last.app.router.lifespan_context(last.app):
        await readings_of(last).drain()
        body = (await c.get(f"/v1/documents/readings/{fid}", params=PICTURES, headers=OPS)).json()["data"]
    assert body["status"] == "done" and body["pagesDone"] == PAGES, body


async def test_a_worker_that_lost_its_reading_cannot_save_over_the_worker_that_took_it(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    t = await took_over(make, monkeypatch, engine)
    texts = [p["text"] for p in t.body["pages"]]
    assert t.body["status"] == "done", t.body
    assert texts and all("from B" in x and "from A" not in x for x in texts), (
        f"the pages carry the worker that lost the reading, not the one that finished it: {texts}"
    )


async def test_a_worker_that_lost_its_reading_before_it_began_cannot_reopen_what_the_worker_that_took_it_finished(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=PAGES)
    a, b = process(make, seed, Wire("from A")), process(make, seed, Wire("from B"))
    # A holds the job and has read its reading as queued, then goes quiet (a paused process, a database call waiting
    # for a connection) before it marks the reading begun; the lease runs out meanwhile. Only the wait is added: the
    # call itself is the store's own.
    store = readings_of(a).store
    begin, quiet, wake = store.start, asyncio.Event(), asyncio.Event()

    async def begin_late(*args: Any, **kwargs: Any) -> Any:
        quiet.set()
        await wake.wait()
        return await begin(*args, **kwargs)

    monkeypatch.setattr(store, "start", begin_late)
    await readings_of(a).resume()
    await asyncio.wait_for(quiet.wait(), 10)
    await lapse_leases(engine, seed.tenant)
    await readings_of(b).resume()
    await readings_of(b).drain()
    wake.set()
    await readings_of(a).drain()
    body = await read_back(b, fid)
    assert body["status"] == "done", f"the worker that lost the reading put it back to {body['status']!r}: {body}"


async def test_a_retaken_reading_asks_the_model_for_a_page_under_the_key_it_already_used(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    t = await took_over(make, monkeypatch, engine)
    first_key, retaken = dict(t.first.calls), dict(t.second.calls)
    assert all(key for _, key in [*t.first.calls, *t.second.calls]), (
        f"every model call carries a replay key; sent: {t.first.calls + t.second.calls}"
    )
    assert retaken[1] == first_key[1], "the retaken page 1 repeats the key models-service has the answer under"
    assert retaken[1] != retaken[2], "two pages of one reading never share a key"


async def test_a_worker_that_lost_its_reading_after_its_last_page_cannot_end_it_again(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, _ = await queued(make, monkeypatch, pages=PAGES)
    a, b = process(make, seed, Wire("from A")), process(make, seed, Wire("from B"))
    # A saves every page, then goes quiet before it ends the reading; the lease runs out meanwhile and B ends it. Only
    # the wait is added: the call itself is the store's own.
    store = readings_of(a).store
    end, quiet, wake = store.finish, asyncio.Event(), asyncio.Event()

    async def end_late(*args: Any, **kwargs: Any) -> Any:
        quiet.set()
        await wake.wait()
        return await end(*args, **kwargs)

    monkeypatch.setattr(store, "finish", end_late)
    await readings_of(a).resume()
    await asyncio.wait_for(quiet.wait(), 10)
    await lapse_leases(engine, seed.tenant)
    await readings_of(b).resume()
    await readings_of(b).drain()
    wake.set()
    await readings_of(a).drain()
    o = service_outbox
    q = sa.select(o.c.event_key).where(o.c.tenant_id == seed.tenant, o.c.name == FINISHED_EVENT)
    events = await tenant_outbox(engine, seed.tenant, q)
    assert len(events) == 1, f"{len(events)} reading.finished events: the worker that lost the reading ended it too"


@dataclass
class Lost:
    """A reading two workers held in turn: `mine` is the worker that holds its job now, `lost` the one whose lease ran
    out and whose job another took over. Each calls the store as a job's handler does, under its own `Held`."""

    store: ReadingsStore
    row: ReadingRow
    mine: Held
    lost: Held

    @contextlib.contextmanager
    def scope(self) -> Generator[None]:
        with isolation.scope(self.row.tenant_id, self.row.team):
            yield

    async def now(self) -> ReadingRow:
        with self.scope():
            found = await self.store.get(self.row.team, self.row.digest, self.row.version, self.row.key)
        assert found is not None
        return found

    async def redraw_stopped(self) -> bool | None:
        t = documents_readings
        query = sa.select(t.c.redraw_stopped).where(t.c.file_digest == self.row.digest)
        with self.scope():
            async with self.store.tx() as c:
                return (await c.execute(query)).scalar_one()


async def lost_reading(make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine) -> Lost:
    """A queued reading claimed by one worker, whose lease then lapses, and claimed by another."""
    seed, _ = await queued(make, monkeypatch, pages=PAGES)
    first, second = jobs_for(engine, "test:first"), jobs_for(engine, "test:second")
    lost = await first.claim([READING])
    assert lost is not None
    await lapse_leases(engine, seed.tenant)
    mine = await second.claim([READING])
    assert mine is not None and mine.id == lost.id and mine.generation > lost.generation, (lost, mine)
    store = readings_of(seed).store
    digest, version, key = reading_of_job(mine.key)
    with isolation.scope(mine.tenant_id, mine.team):
        row = await store.get(mine.team, digest, version, key)
    assert row is not None
    return Lost(store, row, Held(second, mine), Held(first, lost))


async def test_a_worker_that_lost_its_reading_after_it_began_cannot_rewrite_the_page_count_of_the_worker_that_took_it(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    r = await lost_reading(make, monkeypatch, engine)
    with r.scope():
        await r.store.opened(r.row, pages_total=PAGES, facts={"pageCount": PAGES}, held=r.mine)
        with contextlib.suppress(LeaseLost):
            await r.store.opened(r.row, pages_total=99, facts={"pageCount": 99}, held=r.lost)
    now = await r.now()
    assert now.pages_total == PAGES, f"the worker that lost the reading set its page count to {now.pages_total}"


async def test_a_worker_that_lost_its_reading_after_it_began_cannot_name_the_drawing_of_the_worker_that_took_it(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    r = await lost_reading(make, monkeypatch, engine)
    with r.scope():
        await r.store.set_rendition(r.row, "file_from_B", held=r.mine)
        with contextlib.suppress(LeaseLost):
            await r.store.set_rendition(r.row, "file_from_A", held=r.lost)
    now = await r.now()
    assert now.rendition_id == "file_from_B", f"the worker that lost the reading named its drawing {now.rendition_id}"


async def test_a_worker_that_lost_its_reading_cannot_stop_the_reading_from_ever_being_drawn_again(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    r = await lost_reading(make, monkeypatch, engine)
    with r.scope(), contextlib.suppress(LeaseLost):
        await r.store.stop_redraw(r.row, held=r.lost)
    stopped = await r.redraw_stopped()
    assert not stopped, "the worker that lost the reading recorded that its file is never drawn again"


def process_drawing(make: Make, seed: Service, via: HttpConverter) -> Service:
    """Another documents process over the seed's database and files, drawing Word files through `via`."""
    p = make(converter=via)
    p.files.files, p.files.blobs = seed.files.files, seed.files.blobs
    return p


async def writes_of(engine: AsyncEngine, p: Service, fid: str) -> dict[str, Any]:
    """Every place a worker writes a reading to: what the reading says, what its job says, and the events sent."""
    jobs, outbox = documents_jobs, service_outbox
    job = sa.select(jobs.c.status, jobs.c.attempts, jobs.c.generation, jobs.c.lapses, jobs.c.error).where(
        jobs.c.tenant_id == p.tenant, jobs.c.kind == READING
    )
    with isolation.tenant_wide("test: read the tenant's reading job", tenant_id=p.tenant):
        async with isolation.isolated_tx(engine) as conn:
            row = dict((await conn.execute(job)).mappings().one())
    events = await tenant_outbox(engine, p.tenant, sa.select(outbox.c.name).where(outbox.c.tenant_id == p.tenant))
    got = (await p.client.get(f"/v1/documents/readings/{fid}", params=PICTURES, headers=OPS)).json()["data"]
    reading = {k: got.get(k) for k in ("status", "error", "pagesDone", "renditionId")}
    return {"reading": reading, "job": row, "events": sorted(e["name"] for e in events)}


@pytest.mark.parametrize(
    ("asks", "ended"), [(1, "done"), (3, "failed")], ids=["before the try limit", "at the try limit"]
)
async def test_a_worker_that_lost_its_reading_and_meets_a_busy_converter_writes_nothing(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine, asks: int, ended: str
) -> None:
    """A holds the reading's job and goes quiet on its `asks`-th ask of the converter; B takes the job over and ends
    the reading: done by drawing it, or failed because B's claim is past the try limit. A then gets its answer, a 503.
    Before the try limit it would queue the job to wait, at the limit it would fail the reading, and neither may land.
    Two cases, since one lost worker takes one of those two branches."""
    seed = make(converter=converter(Worker()))
    monkeypatch.setattr(seed.extractor.readings, "_later", _stopped)
    fid = await seed.stored(note(), name="decision.docx", mime=DOCX)
    async with seed.client as c:
        asked = await c.post("/v1/documents/readings", json={"fileId": fid, **PICTURES}, headers=OPS)
    assert asked.status_code == 202 and asked.json()["data"]["status"] == "queued", asked.text
    # A's converter answers 503 with no wait at all, so each try before the quiet one is made again at once; B's draws.
    busy, free = Worker(busy=99), Worker()
    converter_of_a = converter(busy)
    ask, quiet, wake, asked_of_a = converter_of_a.to_pdf, asyncio.Event(), asyncio.Event(), 0

    async def ask_late(*args: Any, **kwargs: Any) -> Any:
        nonlocal asked_of_a
        asked_of_a += 1
        if asked_of_a == asks:
            quiet.set()
            await wake.wait()
        return await ask(*args, **kwargs)

    monkeypatch.setattr(converter_of_a, "to_pdf", ask_late)
    a, b = process_drawing(make, seed, converter_of_a), process_drawing(make, seed, converter(free))
    await readings_of(a).jobs.pump()
    await asyncio.wait_for(quiet.wait(), 10)
    await lapse_leases(engine, seed.tenant)
    await readings_of(b).jobs.pump()
    # Bounded: a worker that queues the row again in the handler never drains, a stuck run instead of a red test.
    with within(10):
        await readings_of(b).drain()
    taken = await writes_of(engine, b, fid)
    assert taken["reading"]["status"] == ended, f"the worker that took the reading did not end it {ended}: {taken}"
    wake.set()
    with within(10):
        await readings_of(a).drain()
    assert busy.requests == asks, f"the worker that lost the reading asked the converter {busy.requests} times"
    now = await writes_of(engine, b, fid)
    assert now == taken, f"the worker that lost the reading wrote after it was answered busy: {taken} became {now}"
