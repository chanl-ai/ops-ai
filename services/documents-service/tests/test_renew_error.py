"""A renewal that raises (the database blinks for a moment) is one missed renewal: the job runs on and settles, and
the runner's slot is freed, so a drain does not wait for ever.

The seam is the runner's job loop with a queue that refuses every renewal; nothing else of the queue is reached."""

from __future__ import annotations

import asyncio
from typing import Any

from ops_documents.job_runner import JobRunner
from ops_store.jobs import Job


class Blinking:
    """A queue whose renewals all fail, recording how the job was settled."""

    owner = "blinking"
    slots = 2

    def __init__(self) -> None:
        self.settled: list[str] = []
        self.renewals = 0
        self.missed_three = asyncio.Event()

    async def renew(self, job: Job) -> bool:
        self.renewals += 1
        if self.renewals >= 3:
            self.missed_three.set()
        raise ConnectionError("database went away for a moment")

    async def give_back(self, job: Job) -> None:
        self.settled.append("give_back")

    async def retry(self, job: Job, seconds: float, *, error: str | None = None) -> None:
        self.settled.append("retry")

    async def snooze(self, job: Job, seconds: float) -> None:
        self.settled.append("snooze")

    async def claim(self, kinds: Any = None) -> None:
        return None


async def test_a_renewal_that_raises_leaves_the_job_running_and_frees_the_slot() -> None:
    q = Blinking()
    finished = asyncio.Event()

    async def handler(job: Job) -> None:
        await q.missed_three.wait()  # the job outlives several failed renewals
        finished.set()

    async def at_once(_: float) -> None:
        await asyncio.sleep(0)

    runner = JobRunner(q, sleep=at_once)  # type: ignore[arg-type]
    runner.register("reading", handler)
    job = Job(1, "team_a", "k", 1, 0, 1, "t1", "reading")
    runner._held.add(job.id)  # pyright: ignore[reportPrivateUsage]  # as pump does when it claims
    outcome: object = None
    try:
        await asyncio.wait_for(runner._one(job), 5)  # pyright: ignore[reportPrivateUsage]
    except BaseException as e:
        outcome = e
    assert not runner.busy, f"the slot stays taken after {outcome!r}; settled with {q.settled}"
    assert finished.is_set() and outcome is None and q.settled == [], (outcome, q.settled)
    await asyncio.wait_for(runner.drain(), 1)
