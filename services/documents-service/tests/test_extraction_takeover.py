"""An extraction job taken over by another worker: the worker that lost it writes nothing, so the extraction ends once,
with the answer of the worker that took it, and one extraction.finished event goes out.

The seam is two documents processes over one database and one file store, each with its own job runner, and the
scripted model; a test lapses the first worker's lease while its model call is held."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import extraction
from ops_documents.store.extractions import service_outbox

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
