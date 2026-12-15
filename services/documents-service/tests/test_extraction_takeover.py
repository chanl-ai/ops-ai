"""An extraction job taken over by another worker: the worker that lost it writes nothing, so the extraction ends once,
with the answer of the worker that took it, and one extraction.finished event goes out. A worker that lost it cannot
count another attempt on it nor queue it again (what a busy model makes it do), and no caller can queue a finished
extraction again.

The seam is two documents processes over one database and one file store, each with its own job runner, and the
scripted model; a test lapses the first worker's lease while its model call is held. The attempt is counted through
the store, under each worker's claim of the job."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import extraction
from ops_documents.store.extractions import ExtractionRow, ExtractionsStore, service_outbox
from ops_documents.store.jobs import EXTRACTION, holding, jobs_for
from ops_documents.store.jobs import Held as HeldJob
from ops_store import isolation
from ops_store.jobs import LeaseLost

from .conftest import OPS, Make, Service, tenant_outbox
from .test_extractions import GOOD, NOTICE, Floor, Models, extract
from .test_reading_jobs import lapse_leases

FROM_A = {**GOOD, "invoice": {**GOOD["invoice"], "value": "INV-A"}}


class Held(Models):
    """A model whose first call waits until released, then answers `FROM_A`."""

    def __init__(self) -> None:
        super().__init__(FROM_A)
        self.asked, self.release = asyncio.Event(), asyncio.Event()

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        self.asked.set()
        await self.release.wait()
        return await super().structured(*args, **kwargs)


def process(make: Make, seed: Service, model: Models) -> Service:
    p = make(model, Floor())
    p.files.files, p.files.blobs = seed.files.files, seed.files.blobs
    return p


async def test_a_worker_that_lost_its_extraction_cannot_save_over_the_worker_that_took_it(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # read by the job loop
    seed = make(Models(), Floor())
    monkeypatch.setattr(seed.extractor, "_later", seed.extractor.store.queue_job)  # queued, read by no one yet
    async with seed.client as c:
        eid = (await extract(c, await seed.stored(NOTICE))).json()["data"]["id"]
    first = Held()
    a, b = process(make, seed, first), process(make, seed, Models())
    await a.extractor.resume()
    await asyncio.wait_for(first.asked.wait(), 10)
    await lapse_leases(engine, seed.tenant)
    await b.extractor.resume()
    await b.extractor.drain()
    first.release.set()
    await a.extractor.drain()
    async with b.client as c:
        got = (await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)).json()["data"]
    o = service_outbox
    q = sa.select(o.c.event_key).where(o.c.tenant_id == seed.tenant, o.c.name == "extraction.finished")
    events = await tenant_outbox(engine, seed.tenant, q)
    assert len(events) == 1, f"{len(events)} extraction.finished events: the lost worker wrote too"
    assert got["status"] == "done" and "INV-A" not in str(got), got


async def queued_extraction(make: Make, monkeypatch: pytest.MonkeyPatch) -> tuple[Service, str]:
    """An extraction asked for and left queued, read by no one yet."""
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # read by the job loop
    seed = make(Models(), Floor())
    monkeypatch.setattr(seed.extractor, "_later", seed.extractor.store.queue_job)
    async with seed.client as c:
        return seed, (await extract(c, await seed.stored(NOTICE))).json()["data"]["id"]


async def test_a_finished_extraction_cannot_be_queued_again(make: Make) -> None:
    seed = make(Models(), Floor())
    async with seed.client as c:
        asked = (await extract(c, await seed.stored(NOTICE))).json()["data"]
        assert asked["status"] == "done", asked
        # Whatever the call answers, the extraction it was made on stays as it was. A failed one is queued again by a
        # retry of its Idempotency-Key, so only a finished one is asked here.
        with isolation.scope(seed.tenant, "team_ops"), contextlib.suppress(Exception):
            await seed.extractor.store.requeue(asked["id"])
        got = (await c.get(f"/v1/documents/extractions/{asked['id']}", headers=OPS)).json()["data"]
    assert got["status"] == "done", f"a finished extraction was queued again, its answer cleared: {got}"


@dataclass
class Lost:
    """An extraction two workers held in turn: `mine` holds its job now, `lost` held it until its lease ran out."""

    store: ExtractionsStore
    tenant: str
    team: str
    id: str
    mine: HeldJob
    lost: HeldJob

    @contextlib.contextmanager
    def scope(self) -> Generator[None]:
        with isolation.scope(self.tenant, self.team):
            yield

    async def now(self) -> ExtractionRow:
        with self.scope():
            found = await self.store.get(self.id)
        assert found is not None
        return found


async def lost_extraction(make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine) -> Lost:
    """A queued extraction claimed by one worker, whose lease then lapses, and claimed by another."""
    seed, eid = await queued_extraction(make, monkeypatch)
    first, second = jobs_for(engine, "test:first"), jobs_for(engine, "test:second")
    lost = await first.claim([EXTRACTION])
    assert lost is not None
    await lapse_leases(engine, seed.tenant)
    mine = await second.claim([EXTRACTION])
    assert mine is not None and mine.key == eid and mine.generation > lost.generation, (lost, mine)
    return Lost(seed.extractor.store, mine.tenant_id, mine.team, eid, HeldJob(second, mine), HeldJob(first, lost))


async def test_a_worker_that_lost_its_extraction_cannot_count_an_attempt_on_the_worker_that_took_it(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    x = await lost_extraction(make, monkeypatch, engine)
    with x.scope():
        with holding(x.mine):
            assert await x.store.start(x.id, datetime.now(UTC))
        with holding(x.lost), contextlib.suppress(LeaseLost):
            await x.store.start(x.id, datetime.now(UTC))
    now = await x.now()
    assert now.attempts == 1, f"the worker that lost the extraction counted an attempt: {now.attempts} in all"


async def test_a_worker_that_lost_its_extraction_cannot_queue_it_again_while_the_worker_that_took_it_reads(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    x = await lost_extraction(make, monkeypatch, engine)
    with x.scope():
        with holding(x.mine):
            assert await x.store.start(x.id, datetime.now(UTC))
        # What the lost worker's model answering busy does: the extraction is queued again for its job to wait.
        with holding(x.lost), contextlib.suppress(LeaseLost):
            await x.store.requeue(x.id)
    now = await x.now()
    assert now.status == "running", f"the worker that lost the extraction put it back to {now.status!r}"
