"""What a job's outcome does to the reading it carries, by failure mode: a busy model uses up a healthy file's tries, a
worker that does not know a job's kind fails the job for the workers that do, and a job whose workers were lost past the
limit leaves its reading, or its extraction, waiting for ever, and a short outage uses up every try of a reading.

The seam is the process, as in test_reading_jobs.py: models-service's answer on the wire (a 429, with or without
Retry-After), the job rows' own clock (`Jobs.now`, a LeaseClock the test moves on, so nothing sleeps), and the
reading as its asker reads it back."""

from __future__ import annotations

import secrets
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import extraction
from ops_documents.job_runner import JobRunner, worker_name
from ops_documents.readings import WORKER_LOST
from ops_documents.store.jobs import EXTRACTION, READING, documents_jobs, jobs_for, queue_job
from ops_store import isolation
from ops_store.conformance import LeaseClock
from ops_store.jobs import CLAIMED, DONE, FAILED, MAX_LAPSES, QUEUED, Job

from .conftest import OPS, Make, Service
from .test_extractions import NOTICE, Floor, Models, extract
from .test_reading_jobs import Wire, process, queued, read_back, readings_of

# What models-service says when a model is busy: the provider's limit with its Retry-After, then its own limit and the
# provider's again with no wait time (a local model sends none).
BUSY: list[tuple[str, str | None]] = [
    ("provider_rate_limited", "20"),
    ("rate_limited", None),
    ("provider_rate_limited", None),
]
# How long a job waits when the busy answer names no time.
NO_WAIT_S = 30.0


class Busy(Wire):
    """models-service answering busy for its first calls, then each page as `Wire` does."""

    def __init__(self, busy: list[tuple[str, str | None]]) -> None:
        super().__init__("a diagram")
        self.busy, self.requests = busy, 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.requests > len(self.busy):
            return await super().__call__(request)
        code, wait = self.busy[self.requests - 1]
        refusal = {"error": {"code": code, "message": "the model is busy"}}
        return httpx.Response(429, json=refusal, headers={"Retry-After": wait} if wait else {})


async def job_of(engine: AsyncEngine, tenant: str, kind: str) -> dict[str, Any]:
    """The tenant's one job row of `kind`, read across its teams."""
    t = documents_jobs
    q = sa.select(t).where(t.c.tenant_id == tenant, t.c.kind == kind)
    with isolation.tenant_wide("test: read a tenant's job row", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            rows = [dict(r) for r in (await conn.execute(q)).mappings()]
    assert len(rows) == 1, rows
    return rows[0]


async def test_a_busy_model_delays_the_job_and_fails_nothing(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=1)
    wire = Busy(BUSY)
    p = process(make, seed, wire)
    runner, clock = readings_of(p).jobs, LeaseClock()
    runner.jobs.now = clock.sql
    clock.advance(60)  # the ask stamped the job on the database's clock
    for answered, wait in enumerate((20.0, NO_WAIT_S, NO_WAIT_S), start=1):
        await runner.pump()
        await readings_of(p).drain()
        assert wire.requests == answered, f"the model was asked {wire.requests} times after {answered} busy answers"
        job = await job_of(engine, seed.tenant, READING)
        assert job["status"] == QUEUED and job["available_at"] == pytest.approx(clock.now + wait, abs=1), job
        clock.advance(wait - 1)
        await runner.pump()
        await readings_of(p).drain()
        assert wire.requests == answered, f"the job did not wait the {wait:.0f} seconds the model was busy for"
        clock.advance(1)
    await runner.pump()
    await readings_of(p).drain()
    job = await job_of(engine, seed.tenant, READING)
    assert job["status"] == DONE and job["attempts"] == 1, job
    got = await read_back(p, fid)
    assert got["status"] == "done" and [page["text"] for page in got["pages"]] == ["a diagram"], got


@pytest.mark.parametrize("down", ["files", "database"])
async def test_a_reading_waits_longer_after_each_unexpected_error_and_then_fails(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine, down: str
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=1)
    p = process(make, seed, Wire("a diagram"))
    readings, clock = readings_of(p), LeaseClock()

    async def refused(*_: Any, **__: Any) -> Any:
        raise httpx.ConnectError("no answer")

    # The file's bytes are asked for before the reading opens; the page count is saved once it is open.
    monkeypatch.setattr(*((readings.files, "read") if down == "files" else (readings.store, "opened")), refused)
    readings.jobs.jobs.now = clock.sql
    clock.advance(60)  # the ask stamped the job on the database's clock
    waits: list[int] = []
    for _ in range(6):
        await readings.jobs.pump()
        await readings.drain()
        job = await job_of(engine, seed.tenant, READING)
        if job["status"] != QUEUED:
            break
        waits.append(round(job["available_at"] - clock.now))
        clock.advance(waits[-1])
    assert waits == [30, 120], f"the tries were spaced by {waits} seconds"
    got = await read_back(p, fid)
    assert got["status"] == "failed" and got["error"]["code"] == "too_many_tries", got


async def test_a_worker_with_no_handler_for_a_kind_leaves_the_job_to_one_that_has_it(
    engine: AsyncEngine, tenant: str
) -> None:
    kind = f"newer_{secrets.token_hex(4)}"  # a kind only a newer build handles
    clock, handled = LeaseClock(), list[int]()
    older, newer = JobRunner(jobs_for(engine, worker_name())), JobRunner(jobs_for(engine, worker_name()))
    older.jobs.now = newer.jobs.now = clock.sql

    async def known_to_both(job: Job) -> None:
        await older.jobs.finish(job, DONE)

    async def only_newer_knows(job: Job) -> None:
        handled.append(job.attempts)
        await newer.jobs.finish(job, DONE)

    older.register("older_kind", known_to_both)
    newer.register(kind, only_newer_knows)
    with isolation.scope(tenant, "team_ops"):
        async with isolation.isolated_tx(engine) as conn:
            await queue_job(conn, older.jobs, team="team_ops", kind=kind, key="one")
    await older.pump()
    await older.drain()
    job = await job_of(engine, tenant, kind)
    assert job["status"] == QUEUED and job["attempts"] == 0 and job["lapses"] == 0 and not job["error"], job
    clock.advance(older.poll_s + 1)  # whatever the older worker did to the job, it is due again
    await newer.pump()
    await newer.drain()
    job = await job_of(engine, tenant, kind)
    assert job["status"] == DONE and handled == [1], (job, handled)


async def lose_job(engine: AsyncEngine, tenant: str, kind: str = READING) -> None:
    """The tenant's job of `kind` as its sixth lost worker leaves it: claimed, its lease long gone, lapsed as often as
    the limit allows."""
    lost: dict[str, Any] = {
        "status": CLAIMED, "claimed_by": "documents:gone", "lease_expires_at": 0.0, "lapses": MAX_LAPSES, "attempts": 1,
    }  # fmt: skip
    t = documents_jobs
    with isolation.tenant_wide("test: leave a tenant's job to a lost worker", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            await conn.execute(sa.update(t).where(t.c.tenant_id == tenant, t.c.kind == kind).values(**lost))


async def test_a_job_lost_past_the_limit_fails_its_reading_with_the_reason(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=1)
    await lose_job(engine, seed.tenant)
    wire = Wire("never asked")
    live = process(make, seed, wire)
    await readings_of(live).jobs.pump()  # a running server's next look for work
    await readings_of(live).drain()
    got = await read_back(live, fid)
    job = await job_of(engine, seed.tenant, READING)
    assert got["status"] == "failed" and got["error"] == {"code": WORKER_LOST, "message": job["error"]}, (got, job)
    assert job["status"] == FAILED and job["error"], job
    assert wire.calls == [], "a reading whose job ended is not read again"


async def never_read(row: Any) -> None:
    return None


async def lost_extraction(make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine) -> tuple[Service, str]:
    """A large file asked for as an extraction by a process that stops before it reads, with the job its sixth lost
    worker left lapsed as often as the limit allows. Returns the process and the extraction's id."""
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # a large file: queued, read by the job loop
    seed = make(Models(), Floor())
    monkeypatch.setattr(seed.extractor, "_later", never_read)
    async with seed.client as c:
        asked = await extract(c, await seed.stored(NOTICE))
    assert asked.status_code == 202 and asked.json()["data"]["status"] == "queued", asked.text
    extraction_id: str = asked.json()["data"]["id"]
    with isolation.scope(seed.tenant, "team_ops"):
        async with isolation.isolated_tx(engine) as conn:
            await queue_job(conn, jobs_for(engine, worker_name()), team="team_ops", kind=EXTRACTION, key=extraction_id)
    await lose_job(engine, seed.tenant, EXTRACTION)
    return seed, extraction_id


async def test_a_job_lost_past_the_limit_fails_its_extraction_with_the_reason(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, extraction_id = await lost_extraction(make, monkeypatch, engine)
    model = Models()
    live = make(model, Floor())
    live.files.files, live.files.blobs = seed.files.files, seed.files.blobs
    await live.extractor.jobs.pump()  # a running server's next look for work
    await live.extractor.drain()
    async with live.client as c:
        got = (await c.get(f"/v1/documents/extractions/{extraction_id}", headers=OPS)).json()["data"]
    job = await job_of(engine, seed.tenant, EXTRACTION)
    assert job["status"] == FAILED and job["error"], job
    # The job has ended with its reason; the extraction a person is waiting on has to say so too.
    assert got["status"] == "failed" and got["error"]["code"] and got["error"]["message"], (got, job)
    assert model.calls == [], "an extraction whose job ended is not read again"


async def test_a_restart_after_a_job_was_lost_past_the_limit_ends_its_reading_failed(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=1)
    await lose_job(engine, seed.tenant)
    running = process(make, seed, Wire("never asked"))
    await readings_of(running).jobs.pump()  # the job fails here, before anyone has asked the reading again
    await readings_of(running).drain()
    wire = Wire("never asked")
    restarted = process(make, seed, wire)
    await readings_of(restarted).resume()
    await readings_of(restarted).drain()
    got = await read_back(restarted, fid)
    job = await job_of(engine, seed.tenant, READING)
    where = {k: job[k] for k in ("status", "attempts", "lapses", "error")}
    assert got["status"] == "failed" and got["error"]["code"] == WORKER_LOST, (got["status"], where)
    assert wire.calls == [], "a reading whose job ended is not read again"
