"""A job whose worker keeps dying is failed with its reason once it lapses past the limit, rather than skipped for
ever. That holds when the last worker handed the job back instead of dying with it: a job at the limit that is snoozed
(the model was busy) or given back (the worker stopped) is queued again, and no claim takes it, so it is failed too."""

from __future__ import annotations

from typing import Any

import pytest

from .test_jobs import TTL, Rig, engine, enqueue, rig

__all__ = ["engine", "rig"]


async def claim_after_lapses(rig: Rig, q: Any, lapses: int) -> Any:
    """The claim that follows `lapses` lapsed leases of one job, which holds that many lapses."""
    job = await q.claim()
    for _ in range(lapses):
        assert job is not None
        rig.clock.advance(TTL * 1.5)
        job = await q.claim()
    assert job is not None and job.lapses == lapses, job
    return job


async def test_a_job_that_lapses_past_the_limit_is_failed_with_the_reason(rig: Rig) -> None:
    jobs, table, _ = await rig.build(17)
    q = rig.queue(jobs, table, "w1")
    row = await enqueue(q, rig.engine)
    for _ in range(jobs.MAX_LAPSES + 1):
        assert await q.claim() is not None
        rig.clock.advance(TTL * 1.5)
    assert await q.claim() is None, "a job past the lapse limit is not claimed again"
    ended = await rig.row(table, row["id"])
    assert ended["status"] == "failed" and ended["error"], dict(ended)


@pytest.mark.parametrize("hand_back", ["snooze", "give_back"])
async def test_a_job_at_the_lapse_limit_that_is_handed_back_is_failed_with_the_reason(rig: Rig, hand_back: str) -> None:
    jobs, table, _ = await rig.build(18)
    q = rig.queue(jobs, table, "w1")
    row = await enqueue(q, rig.engine)
    job = await claim_after_lapses(rig, q, jobs.MAX_LAPSES)
    if hand_back == "snooze":
        await q.snooze(job, 20)
    else:
        await q.give_back(job)
    rig.clock.advance(21)
    assert await q.claim() is None, "a job at the lapse limit is not claimed again"
    ended = await rig.row(table, row["id"])
    assert ended["status"] == "failed" and ended["error"], dict(ended)


async def test_a_job_under_the_lapse_limit_that_is_snoozed_is_claimed_again(rig: Rig) -> None:
    jobs, table, _ = await rig.build(19)
    q = rig.queue(jobs, table, "w1")
    row = await enqueue(q, rig.engine)
    job = await claim_after_lapses(rig, q, jobs.MAX_LAPSES - 1)
    await q.snooze(job, 20)
    rig.clock.advance(21)
    again = await q.claim()
    assert again is not None and again.id == row["id"], "a job one lapse under the limit still has a claim left"
