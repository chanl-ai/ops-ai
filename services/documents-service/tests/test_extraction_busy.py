"""An extraction run as a job whose model answers busy (429) waits as long as models-service asked and is read again,
as a reading's job does: nothing fails and the try is given back. That holds when the busy answer follows a reply that
was cut off: the read waits, where it would otherwise end for a person to fill in.

The seam is the extractions route with the job loop of the process's lifespan, the scripted model raising the
refusal models-service's client raises, and the job rows' own clock (a LeaseClock the test moves on)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import extraction
from ops_documents.store.jobs import EXTRACTION
from ops_service_kit.model_calls import CUT_OFF, ModelCallError
from ops_store.conformance import LeaseClock
from ops_store.jobs import DONE, QUEUED

from .conftest import OPS, Make
from .test_extractions import NOTICE, Floor, Models, extract
from .test_job_outcomes import job_of

WAIT_S = 20.0


class BusyOnce(Models):
    """A model that answers busy, with Retry-After, on its first call and answers after that."""

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((kwargs["step"], kwargs["tenant"]))
        if len(self.calls) == 1:
            e = ModelCallError("the model is busy", code="provider_rate_limited", status=429)
            e.retry_after = WAIT_S
            raise e
        return await super().structured(*args, **kwargs)


class BusyAfterCutOff(Models):
    """A model whose first reply is cut off and whose asked-again reply answers busy, then answers."""

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((kwargs["step"], kwargs["tenant"]))
        if len(self.calls) == 1:
            raise ModelCallError("the reply was cut off", code=CUT_OFF)
        if len(self.calls) == 2:
            e = ModelCallError("the model is busy", code="provider_rate_limited", status=429)
            e.retry_after = WAIT_S
            raise e
        return await super().structured(*args, **kwargs)


@pytest.mark.lifespan_supervisor
@pytest.mark.parametrize(
    ("scripted", "asks_before_the_wait"),
    [(BusyOnce, 1), (BusyAfterCutOff, 2)],
    ids=["first-ask", "after-a-cut-off-reply"],
)
async def test_a_busy_model_delays_the_extraction_job_and_fails_nothing(
    make: Make,
    monkeypatch: pytest.MonkeyPatch,
    engine: AsyncEngine,
    scripted: type[Models],
    asks_before_the_wait: int,
) -> None:
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # read by the job loop
    model = scripted()
    s = make(model, Floor())
    clock = LeaseClock()
    runner = s.extractor.jobs
    runner.jobs.now = clock.sql
    clock.advance(60)  # the ask stamps the job on the database's clock
    async with s.client as c, s.app.router.lifespan_context(s.app):
        eid = (await extract(c, await s.stored(NOTICE))).json()["data"]["id"]
        await s.extractor.drain()
        assert len(model.calls) == asks_before_the_wait, model.calls
        job = await job_of(engine, s.tenant, EXTRACTION)
        assert job["status"] == QUEUED and job["attempts"] == 0, job
        assert job["available_at"] == pytest.approx(clock.now + WAIT_S, abs=1), job
        mid = (await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)).json()["data"]
        assert mid["status"] in ("queued", "running"), mid
        clock.advance(WAIT_S - 1)
        await runner.pump()
        await s.extractor.drain()
        assert len(model.calls) == asks_before_the_wait, "the job did not wait the time the model was busy for"
        clock.advance(1)
        await runner.pump()
        await s.extractor.drain()
        got = (await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)).json()["data"]
    job = await job_of(engine, s.tenant, EXTRACTION)
    assert job["status"] == DONE and job["attempts"] == 1, job
    # A busy model after a cut-off reply must not end the read for a person (outcome "review"): it is read again.
    assert (got["status"], got.get("outcome")) == ("done", "ok"), got
