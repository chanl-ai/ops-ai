"""A job whose worker keeps dying is failed with its reason once it lapses past the limit, rather than skipped for
ever with its status still claimed."""

from __future__ import annotations

from .test_jobs import TTL, Rig, engine, enqueue, rig

__all__ = ["engine", "rig"]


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
