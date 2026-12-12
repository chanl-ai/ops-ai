# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""One documents process's job loop: claims due rows of documents_jobs through ops_store.jobs (the one holder of claim
and lease), up to `slots` at once, and runs each with the handler registered for its kind, on the lifespan's
supervisor. While a job runs its lease is renewed; a job whose lease was lost is dropped without a write, a job this
process stops on is given back with its try returned, and a kind with no handler here is left for a worker that has
one, its tries unchanged.

Each runner is its own worker (`worker_name`), so two processes, or two apps in one test process, never share a claim.
`pump` claims at once and starts what it claimed, so the caller knows the work is this process's when it returns;
`poll` keeps claiming what other servers queued and what lapsed, and `drain` waits until nothing runs here."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field

from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import ModelCallError
from ops_store import background
from ops_store.background import DbHeartbeats, NoSupervisor
from ops_store.jobs import Job, Jobs, LeaseLost

log = get_logger("ops_documents.job_runner")

Handler = Callable[[Job], Awaitable[None]]

# Jobs run at once in one process.
SLOTS = 2
# A claim lasts this long unless renewed, and is renewed this often (the plan's 90 s lease, renewed every 30 s).
LEASE_S = 90.0
RENEW_S = 30.0
# How often an idle process looks for work other servers queued or whose worker was lost.
POLL_S = 5.0
# A job whose handler raised is due again after this long, its try used.
RETRY_S = 30.0
# models-service's answer when a model or provider is busy, and how long a job waits when it named no time. A spent
# budget is a 429 too, with its own code; it waits for a reset no retry gets past, so it is not busy.
BUSY_STATUS = 429
BUSY_CODES = frozenset({"rate_limited", "provider_rate_limited"})
BUSY_WAIT_S = 30.0
# The process every reading, extraction and type test reports under on /health/background.
PROCESS = "document_reading"
# The claim loop of each server, judged per server on /health/background.
JOBS_PROCESS = "document_jobs"


class Busy(Exception):
    """Raised by a handler whose model answered busy (429): nothing failed, so the job waits `wait` seconds (or
    BUSY_WAIT_S) and its try is given back."""

    def __init__(self, wait: float | None) -> None:
        super().__init__(f"the model is busy; wait {wait if wait is not None else BUSY_WAIT_S:.0f} s")
        self.wait = wait


def busy(e: ModelCallError) -> Busy | None:
    """The Busy a job handler raises for models-service's busy answer (429, rate_limited or provider_rate_limited);
    None for any other refusal, which is the handler's to settle."""
    return Busy(e.retry_after) if e.status == BUSY_STATUS and e.code in BUSY_CODES else None


def worker_name() -> str:
    """A name no other runner holds, in this process or another."""
    return f"documents:{uuid.uuid4().hex[:12]}"


@dataclass
class JobRunner:
    jobs: Jobs
    slots: int = SLOTS
    renew_s: float = RENEW_S
    poll_s: float = POLL_S
    # How the runner waits between renewals and polls; a test passes its own clock's wait.
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    # Where the poll loop beats (the service's heartbeat table), and the clock its beats are timed by.
    beats: DbHeartbeats | None = None
    clock: Callable[[], float] = time.time
    handlers: dict[str, Handler] = field(default_factory=dict[str, Handler])
    # The jobs running here, by id, and the generation each runs under: this worker can take a row up again (a new
    # generation) while its earlier run still unwinds, and that run's end must not free the slot of the new one.
    _held: set[int] = field(default_factory=set[int])
    _generations: dict[int, int] = field(default_factory=dict[int, int])
    _claiming: asyncio.Lock = field(default_factory=asyncio.Lock)
    _idle: asyncio.Event = field(default_factory=asyncio.Event)
    _polling: bool = False

    def register(self, kind: str, handler: Handler) -> None:
        self.handlers[kind] = handler

    @property
    def busy(self) -> bool:
        """Whether a job runs in this process."""
        return bool(self._held)

    async def pump(self) -> int:
        """Claims due jobs into this process's free slots and starts each; the number started. Without a lifespan to
        run them on, a claimed job is given back and nothing more is claimed."""
        started = 0
        async with self._claiming:
            while len(self._held) < self.slots and self.handlers:
                job = await self.jobs.claim(tuple(self.handlers))
                if job is None:
                    break
                self._held.add(job.id)
                self._generations[job.id] = job.generation
                try:
                    await background.start(self._one(job), key=PROCESS)
                except BaseException as e:
                    # Never started: the job is due again with its try returned, and no slot stays taken by it.
                    self._free(job)
                    if not self._held:
                        self._idle.set()
                    await self.jobs.give_back(job)
                    if isinstance(e, NoSupervisor):
                        break
                    raise
                started += 1
        return started

    async def poll(self) -> None:
        """Claims every `poll_s` until the process stops (cancelled with the lifespan's supervisor), beating to
        `beats` under JOBS_PROCESS as this worker, so /health/background on any server shows this one stopping. A
        clean stop removes the beat: only a server that died is reported stopped."""
        if self._polling:
            return
        self._polling = True
        try:
            if self.beats is None:
                while True:
                    await self.pump()
                    await self.sleep(self.poll_s)
            await background.run(
                JOBS_PROCESS, self.pump, stop=asyncio.Event(), store=self.beats, every_s=self.poll_s,
                clock=self.clock, instance=self.jobs.owner,
            )  # fmt: skip
        finally:
            self._polling = False
            if self.beats is not None:
                with suppress(Exception):
                    await self.beats.forget(JOBS_PROCESS, self.jobs.owner)

    async def drain(self) -> None:
        """Waits until no job runs in this process (tests and shutdown)."""
        while self._held:
            self._idle.clear()
            await self._idle.wait()

    async def _one(self, job: Job) -> None:
        me = asyncio.current_task()
        assert me is not None
        lost = asyncio.Event()
        caught: BaseException | None = None
        stopping = False
        try:
            # The renewal is a child of the job's own TaskGroup. The handler's outcome is caught inside the group and
            # settled after it, so a failure reaches the branches below as itself, not wrapped in an exception group;
            # anything the group itself raises still reaches them, and the finally below frees the slot either way.
            async with asyncio.TaskGroup() as group:
                renewing = group.create_task(self._renew(job, me, lost))
                try:
                    await self._handle(job)
                except BaseException as e:
                    caught = e
                finally:
                    renewing.cancel()
            if caught is not None:
                raise caught
        except asyncio.CancelledError:
            if lost.is_set():
                return  # another worker holds the job; nothing more is written for it here
            stopping = True
            # The process stops: the job is due again at once and this try does not count.
            with suppress(LeaseLost):
                await self.jobs.give_back(job)
            raise
        except LeaseLost:
            log.info("job_lease_lost", job=job.id, kind=job.kind)
        except Busy as e:
            with suppress(LeaseLost):
                await self.jobs.snooze(job, e.wait if e.wait is not None else BUSY_WAIT_S)
        except Exception as e:
            # A handler settles its own job; one that escapes is tried again after RETRY_S, its try used.
            with suppress(LeaseLost):
                await self.jobs.retry(job, RETRY_S, error=f"{type(e).__name__}: {e}")
            raise
        finally:
            self._free(job)
            try:
                if not stopping:
                    # The next due job is claimed before this process counts as idle, so a drain waits for it too.
                    with suppress(NoSupervisor):
                        await self.pump()
            finally:
                if not self._held:
                    self._idle.set()

    def _free(self, job: Job) -> None:
        """The slot of this run, unless a newer generation of the same row holds it by now."""
        if self._generations.get(job.id, job.generation) == job.generation:
            self._held.discard(job.id)
            self._generations.pop(job.id, None)

    async def _handle(self, job: Job) -> None:
        handler = self.handlers.get(job.kind)
        if handler is None:
            await self.jobs.snooze(job, self.poll_s)
        else:
            await handler(job)

    async def _renew(self, job: Job, task: asyncio.Task[None], lost: asyncio.Event) -> None:
        while True:
            await self.sleep(self.renew_s)
            try:
                held = await self.jobs.renew(job)
            except Exception as e:
                # One missed renewal (the database blinked): the job runs on. Missed until the lease runs out, another
                # worker may take it; the next renewal that reaches the database then finds it lost, as below.
                log.warning("job_renew_failed", job=job.id, kind=job.kind, error=type(e).__name__)
                continue
            if not held:
                # Another worker took the job: this one stops; its fenced writes would be refused anyway.
                lost.set()
                task.cancel()
                return


__all__ = [
    "BUSY_STATUS", "BUSY_WAIT_S", "LEASE_S", "PROCESS", "SLOTS", "Busy", "Handler", "JobRunner", "busy", "worker_name",
]  # fmt: skip
