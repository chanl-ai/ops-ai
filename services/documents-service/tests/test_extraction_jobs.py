"""Extractions on the job queue, by failure mode: thirty files asked at once all go to the model at once, and a
file that cannot be read is tried again on every ask of a workflow that keeps asking.

The seam is the extractions route and the scripted model. A process's own lifespan runs its job loop, which has
two slots, and `Extractor.drain()` waits for what is queued or running in the process, as today.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError

from ops_documents import extraction, job_runner

from .conftest import OPS, Make
from .test_extractions import NOTICE, Floor, Models, extract

FILES = 30
SLOTS = 2
# The plan names no number for the job's try limit (readings use 3, readings.MAX_TRIES). A workflow step asks again
# after each failed answer; by the SETTLED-th ask the file must have been read as often as it ever will be.
PASSES = 8
SETTLED = 5


class Holding(Models):
    """A model whose calls wait until released, counting how many are open at once. `full` is set when `SLOTS` are
    open, so the test releases only after the job loop has started the work it is going to start."""

    def __init__(self) -> None:
        super().__init__()
        self.open = self.most = 0
        self.release, self.full = asyncio.Event(), asyncio.Event()

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        self.open += 1
        self.most = max(self.most, self.open)
        if self.open >= SLOTS:
            self.full.set()
        try:
            await self.release.wait()
            return await super().structured(*args, **kwargs)
        finally:
            self.open -= 1


class Down(Models):
    """A model that is out of reach on every call, or whose call ends in `error`."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def structured(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((kwargs["step"], kwargs["tenant"]))
        raise self.error


@pytest.mark.lifespan_supervisor
async def test_thirty_files_asked_at_once_are_read_two_at_a_time_and_all_finish(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # every file is large: queued, read by the job loop
    model = Holding()
    s = make(model, Floor())
    async with s.client as c, s.app.router.lifespan_context(s.app):
        ids = [
            (await extract(c, await s.stored(NOTICE + str(i).encode(), name=f"notice-{i}.txt"))).json()["data"]["id"]
            for i in range(FILES)
        ]
        await asyncio.wait_for(model.full.wait(), 10)  # a loop that starts nothing until released would pass trivially
        model.release.set()
        await s.extractor.drain()
        states = [(await c.get(f"/v1/documents/extractions/{i}", headers=OPS)).json()["data"]["status"] for i in ids]
    assert model.most <= SLOTS, f"{model.most} model calls were open at once with {SLOTS} slots"
    assert states == ["done"] * FILES, sorted(set(states))


@pytest.mark.lifespan_supervisor
@pytest.mark.parametrize(
    ("error", "unasked"),
    [
        (RuntimeError("model down"), 1),
        # The job takes the read again by itself after another save went first.
        (DBAPIError("UPDATE", {}, Exception("42000", "Lock request time out. (1222) (SQLExecDirectW)")), SETTLED),
    ],
    ids=["model_down", "another_save_went_first"],
)
async def test_a_file_that_cannot_be_read_is_tried_no_more_than_the_job_limit_however_often_it_is_asked_for(
    make: Make, monkeypatch: pytest.MonkeyPatch, error: Exception, unasked: int
) -> None:
    monkeypatch.setattr(job_runner, "RETRY_S", 0.0)
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # read by the job loop, as a workflow's large files are
    model = Down(error)
    s = make(model, Floor())
    key = {**OPS, "Idempotency-Key": "run_1:read:invoice"}
    async with s.client as c, s.app.router.lifespan_context(s.app):
        fid = await s.stored(NOTICE)
        asked = (await extract(c, fid, headers=key)).json()["data"]["id"]
        reads: list[int] = []  # model calls so far, after each ask has been read
        for _ in range(PASSES):
            await s.extractor.drain()
            reads.append(len(model.calls))
            await extract(c, fid, headers=key)
        await s.extractor.drain()
        last = (await c.get(f"/v1/documents/extractions/{asked}", headers=OPS)).json()["data"]
    assert reads[0] == unasked, reads
    assert len(model.calls) == reads[SETTLED - 1], (
        f"model calls after each ask: {reads}; still growing past ask {SETTLED}"
    )
    assert last["status"] == "failed" and last["error"]["code"], last
