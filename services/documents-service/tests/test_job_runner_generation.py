"""A run of a job that ended after this worker took the same row up again under a newer generation leaves the newer
run's slot taken: the process still counts the job as running, and a drain waits for it.

The seam is the runner's job loop with a queue that has nothing more to claim; the newer run is the one the runner holds
when the older one ends."""

from __future__ import annotations

import asyncio

from ops_documents.job_runner import JobRunner
from ops_store.jobs import Job


class Quiet:
    owner = "quiet"
    slots = 2

    async def renew(self, job: Job) -> bool:
        return True

    async def claim(self, kinds: object = None) -> None:
        return None


async def test_the_end_of_an_older_run_of_a_job_does_not_free_the_slot_of_its_newer_run() -> None:
    async def handler(job: Job) -> None:
        return None

    runner = JobRunner(Quiet(), sleep=asyncio.sleep)  # type: ignore[arg-type]
    runner.register("reading", handler)
    older, newer = Job(1, "team_a", "k", 1, 0, 1, "t1", "reading"), Job(1, "team_a", "k", 2, 1, 2, "t1", "reading")
    # The row was taken up again as `newer` while the run of `older` still unwinds; `pump` records what it claims.
    runner._held.add(newer.id)  # pyright: ignore[reportPrivateUsage]
    runner._generations[newer.id] = newer.generation  # pyright: ignore[reportPrivateUsage]
    await asyncio.wait_for(runner._one(older), 5)  # pyright: ignore[reportPrivateUsage]
    assert runner.busy, "the older run's end freed the slot of the newer run of the same job"
    await asyncio.wait_for(runner._one(newer), 5)  # pyright: ignore[reportPrivateUsage]
    assert not runner.busy, "the newer run's own end left its slot taken"
