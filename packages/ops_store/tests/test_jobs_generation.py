"""A run that lost its lease to its own worker is refused by its generation. The row still names the same worker and is
still claimed, so only the generation tells the older run from the one that took the job again."""

from __future__ import annotations

import pytest

from .test_jobs import TTL, Rig, engine, enqueue, rig

__all__ = ["engine", "rig"]


async def test_a_run_whose_lease_lapsed_is_refused_once_its_own_worker_took_the_job_again(rig: Rig) -> None:
    jobs, table, _ = await rig.build(2)
    q = rig.queue(jobs, table, "w1")
    await enqueue(q, rig.engine)
    first = await q.claim()
    assert first is not None
    rig.clock.advance(TTL * 1.5)  # the first run stalls past its lease; the worker's next poll takes the job again
    second = await q.claim()
    assert second is not None and second.id == first.id and second.generation == first.generation + 1
    row = await rig.row(table, first.id)
    assert (row["status"], row["claimed_by"], row["generation"]) == ("claimed", "w1", second.generation), dict(row)
    async with rig.engine.begin() as conn:
        with pytest.raises(jobs.LeaseLost):
            await q.hold(conn, first)
    async with rig.engine.begin() as conn:
        await q.hold(conn, second)
