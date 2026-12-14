"""A spent budget (models-service's 429 key_budget_exhausted) is not a busy model: waiting does not get past it, so a
job it stops ends with its reason and is not queued again with its try given back, where a busy model's job waits.

The seam is the process, as in test_job_outcomes.py: models-service's 429 on the wire for a reading, and the scripted
model raising the refusal its client raises for an extraction, with the job rows' own clock moved by the test."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import extraction
from ops_documents.extraction import REFUSALS
from ops_documents.picture_reading import REASONS
from ops_documents.store.jobs import EXTRACTION, READING
from ops_service_kit.model_calls import ModelCallError
from ops_store.conformance import LeaseClock
from ops_store.jobs import DONE, QUEUED

from .conftest import OPS, Make
from .test_extractions import NOTICE, Floor, Models, extract
from .test_job_outcomes import Busy, job_of
from .test_reading_jobs import process, queued, read_back, readings_of

SPENT = "key_budget_exhausted"


class SpentBudget(Models):
    """A model whose budget is spent: every call is refused as models-service refuses it."""

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((kwargs["step"], kwargs["tenant"]))
        raise ModelCallError("the budget is spent", code=SPENT, status=429)


@pytest.mark.lifespan_supervisor
async def test_a_spent_budget_fails_the_extraction_with_its_reason_and_does_not_wait(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # read by the job loop
    model = SpentBudget()
    s = make(model, Floor())
    clock = LeaseClock()
    runner = s.extractor.jobs
    runner.jobs.now = clock.sql
    clock.advance(60)  # the ask stamps the job on the database's clock
    async with s.client as c, s.app.router.lifespan_context(s.app):
        eid = (await extract(c, await s.stored(NOTICE))).json()["data"]["id"]
        await s.extractor.drain()
        got = (await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)).json()["data"]
    job = await job_of(engine, s.tenant, EXTRACTION)
    assert job["status"] != QUEUED and job["attempts"] == 1, f"the spent budget made the job wait: {job}"
    assert len(model.calls) == 1, model.calls
    code, message = REFUSALS[SPENT]
    assert got["status"] == "failed", got
    assert (got["error"]["code"], got["error"]["message"]) == (code, message), got


async def test_a_spent_budget_leaves_the_page_with_its_reason_and_the_job_done_without_waiting(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    seed, fid = await queued(make, monkeypatch, pages=1)
    wire = Busy([(SPENT, None)])  # models-service refuses the first picture as spent, then would answer
    p = process(make, seed, wire)
    runner, clock = readings_of(p).jobs, LeaseClock()
    runner.jobs.now = clock.sql
    clock.advance(60)  # the ask stamped the job on the database's clock
    await runner.pump()
    await readings_of(p).drain()
    job = await job_of(engine, seed.tenant, READING)
    assert job["status"] == DONE and job["attempts"] == 1, f"the spent budget made the job wait: {job}"
    assert wire.requests == 1, f"the model was asked {wire.requests} times"
    got = await read_back(p, fid)
    (page,) = got["pages"]
    assert got["status"] == "done" and page["source"] == "none", got
    assert REASONS[SPENT] in page["unreadReason"], page
