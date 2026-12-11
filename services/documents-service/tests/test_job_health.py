"""/health/background across servers, by failure mode: the claim loop of one server stopped without a word (killed,
its machine gone) while another runs, and the health answer of the running one says all is well.

The seam is the route: two apps over one database, each with its own job loop beating to documents_heartbeats. A
server that stopped is one whose last beat is old; its loop is given a clock ten minutes behind."""

from __future__ import annotations

import asyncio
import time

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_documents.store.jobs import heartbeats
from ops_store.testing import loop_reports_failure

from .conftest import Make
from .test_extractions import Floor, Models
from .test_reading_jobs import readings_of


async def test_health_on_one_server_reports_the_stopped_reader_of_another(make: Make, engine: AsyncEngine) -> None:
    running, stopped = make(Models(), Floor()), make(Models(), Floor())
    readings_of(stopped).jobs.clock = lambda: time.time() - 600
    await readings_of(stopped).resume()
    await readings_of(running).resume()
    workers = {readings_of(p).jobs.jobs.owner for p in (running, stopped)}
    for _ in range(100):  # each loop beats on its first pass, on its own task
        if workers <= {b.instance for b in await heartbeats(engine).read() if b.process == "document_jobs"}:
            break
        await asyncio.sleep(0.05)
    async with running.client as c:
        rows = {p["key"]: p for p in (await c.get("/health/background")).json()["processes"]}
    assert rows["document_jobs"]["state"] == "stopped", rows["document_jobs"]


async def test_a_claim_pass_that_fails_shows_on_health(make: Make) -> None:
    s = make(Models(), Floor())
    runner = readings_of(s).jobs
    gone = create_async_engine("sqlite+aiosqlite://")
    try:
        async with s.client as c:
            await readings_of(s).resume()
            # The database goes away for claims: the loop's next pass cannot read the job table.
            await loop_reports_failure(c, "document_jobs", lambda: setattr(runner.jobs, "engine", gone))
    finally:
        await gone.dispose()
