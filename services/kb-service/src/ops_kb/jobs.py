"""Syncs and rebuilds as leased jobs on kb_jobs (`ops_store.jobs`), run by the shared runner: kinds `first_sync`, `sync`
and `rebuild`, keyed by the run's id, two at once in a process. The run row says what to do and keeps what came of
it. A fourth kind, `review_due`, is one a day per team, keyed by the team. A reading job (`reading_jobs`) indexes the
documents waiting on one file; it has a runner of its own (`readers`), so an upload and a sync never wait for each
other's slots. Every store write of a job holds its row
first (`store.knowledge.HELD`), so a worker that lost its lease writes nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import partial

from ops_identity import ServiceUnreachable
from ops_service_kit.errors import ApiError, Conflict
from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import ModelCallError
from ops_store import background, isolation
from ops_store.background import DbHeartbeats
from ops_store.job_runner import POLL_S, Busy, JobRunner, worker_name
from ops_store.jobs import DONE, Job, Jobs, LeaseLost

from . import questions
from .reading_jobs import READING_JOB, ReadingJob
from .service import REVIEW_DUE_JOB, SLOW_DOWNS, SLOWED, TRIES, KnowledgeService, Retry, SlowedDown, Who, passing
from .store import questions as stored
from .store.knowledge import DATABASE_AWAY, HELD, WAITING, JobRun, SourceGone, SourceRow, jobs_for

log = get_logger(__name__)

KINDS = ("first_sync", "sync", "rebuild")
SLOTS = 2
# The wait before the second try, the third, and any after a try the runner itself retries.
BACKOFF_S = (30.0, 120.0, 480.0)
# How long a job waits for a source another run holds; no try is used.
HELD_WAIT_S = 2.0
# Documents indexed at once in a process after their files were read, apart from the syncs' slots.
READING_SLOTS = 2
# The wait before a reading job's next try, the last one for every later try. While a service or the database is out of
# reach the job keeps trying at that pace, with none of the document's own tries used.
READING_WAITS_S = (30.0, 120.0, 480.0, 900.0)


def worker(service: KnowledgeService, *, beats: DbHeartbeats) -> JobRunner:
    jobs = jobs_for(service.store.engine, worker_name("kb"), slots=SLOTS)
    runner = JobRunner(
        jobs, slots=SLOTS, beats=beats, process="knowledge_job", jobs_process="knowledge_jobs", retry_s=BACKOFF_S,
        poll_s=background.BY_KEY["knowledge_jobs"].every_s or POLL_S,
    )  # fmt: skip
    for kind in KINDS:
        runner.register(kind, partial(run_job, service, jobs))
    runner.register(REVIEW_DUE_JOB, partial(tell_review_due, service, jobs))
    runner.register(questions.EXPIRE_JOB, partial(expire_questions, service, jobs))
    return runner


def readers(service: KnowledgeService, *, beats: DbHeartbeats) -> JobRunner:
    """The runner of the reading jobs: a worker of its own, reported beside the syncs' runner."""
    jobs = jobs_for(service.store.engine, worker_name("kb"), slots=READING_SLOTS)
    runner = JobRunner(
        jobs, slots=READING_SLOTS, beats=beats, process="knowledge_job", jobs_process="knowledge_jobs",
        retry_s=READING_WAITS_S, poll_s=background.BY_KEY["knowledge_jobs"].every_s or POLL_S,
    )  # fmt: skip
    runner.register(READING_JOB, partial(index_read_file, service, jobs))
    return runner


async def index_read_file(service: KnowledgeService, jobs: Jobs, job: Job) -> None:
    """Indexes the documents waiting on the job's file. One still being read leaves the job done: its event, or the
    knowledge schedule, queues it again."""
    asked = ReadingJob.of(job.key)
    who = Who(job.tenant_id, "documents-service", job.team)
    with isolation.scope(job.tenant_id, job.team):
        token = HELD.set((jobs, job))
        try:
            try:
                await service.finish_reading(who, asked.file_id, redescribed=asked.redescribed)
            except (LeaseLost, Busy):
                raise
            except SourceGone:
                log.info("kb_reading_dropped", job=job.id, code="source_deleted")
            except Exception as e:
                if not await _reading_ended(service, jobs, job, who, e):
                    return
            await jobs.finish(job, DONE)
        finally:
            HELD.reset(token)


def out_of_reach(e: Exception) -> bool:
    """Whether a service, a model or the database did not answer, which says nothing about the document."""
    if isinstance(e, ApiError):
        return e.status >= 500
    return isinstance(e, (ServiceUnreachable, ModelCallError, OSError, *DATABASE_AWAY))


async def _reading_ended(service: KnowledgeService, jobs: Jobs, job: Job, who: Who, e: Exception) -> bool:
    """After a try that failed: True once the document used its tries and is failed with a reason; else the job is
    queued again. The job's error keeps how many of the document's own tries failed, as `<n> <class>`, since the
    row's `attempts` also counts the tries made while something was out of reach."""
    name = type(e).__name__
    before = (await service.store.job_error(job) or "0").split(" ")[0]
    failed = int(before) if before.isdecimal() else 0
    if not out_of_reach(e):
        failed += 1
    if failed >= TRIES:
        log.error("kb_reading_failed", job=job.id, error=name)
        await service.fail_reading(who, ReadingJob.of(job.key))
        return True
    log.warning("kb_reading_waits", job=job.id, error=name, failed=failed)
    await jobs.retry(job, READING_WAITS_S[min(job.attempts, len(READING_WAITS_S)) - 1], error=f"{failed} {name}")
    return False


async def tell_review_due(service: KnowledgeService, jobs: Jobs, job: Job) -> None:
    """Tells each owner once of a document of the job's team whose review date passed."""
    with isolation.scope(job.tenant_id, job.team):
        token = HELD.set((jobs, job))
        try:
            who = Who(job.tenant_id, "knowledge schedule", job.team)
            for i in await service.store.review_due(job.tenant_id, datetime.now(UTC).date()):
                await service.tell_review_due(who, i)
            await jobs.finish(job, DONE)
        finally:
            HELD.reset(token)


async def expire_questions(service: KnowledgeService, jobs: Jobs, job: Job) -> None:
    """Drops the job's team's questions nobody has asked for 90 days."""
    with isolation.scope(job.tenant_id, job.team):
        await stored.expire(service.store, job.tenant_id, datetime.now(UTC) - questions.KEPT)
        await jobs.finish(job, DONE)


async def run_job(service: KnowledgeService, jobs: Jobs, job: Job) -> None:
    with isolation.scope(job.tenant_id, job.team):
        token = HELD.set((jobs, job))
        try:
            run = await service.store.job_run(job.tenant_id, job.key)
            found = await service.store.sources(job.tenant_id, [run.source_id]) if run else []
            if run is None or run.status not in WAITING or not found:
                await jobs.finish(job, DONE)
                return
            ran = await _run(service, jobs, job, run, found[0])
        finally:
            HELD.reset(token)
        if ran:
            # What queued behind this run is due now, not after its wait for a held source.
            await service.store.due_now(job.tenant_id, run.source_id)


async def _run(service: KnowledgeService, jobs: Jobs, job: Job, run: JobRun, s: SourceRow) -> bool:
    """Does the job; False when it was put back to wait for another run of the source."""
    who = Who(job.tenant_id, run.started_by, job.team)
    try:
        if job.kind == "rebuild":
            await service.rebuild(who, s, run)
        elif s.type == "tool":
            await service.sync_tool(who, s, full=run.trigger == "full", trigger=run.trigger)
        else:
            await service.sync_files(who, s, trigger=run.trigger)
    except LeaseLost:
        raise
    except Conflict as e:
        if e.code == "sync_running":
            await jobs.snooze(job, HELD_WAIT_S)
            return False
        else:
            await _failed(service, job, run, s, who, type(e).__name__, e.message)
    except Retry as e:
        await _again(service, jobs, job, run, s, who, e)
    except SlowedDown as e:
        await _carry_on(service, jobs, job, run, e)
    except ModelCallError as e:
        if e.status == 429 and e.code in ("rate_limited", "provider_rate_limited"):
            raise Busy(e.retry_after) from e
        await _failed(service, job, run, s, who, type(e).__name__, "A model call was refused.")
    except Exception as e:
        name = type(e).__name__
        # A refusal's message is written for a person; any other error's text can carry a document's content.
        message = e.message if isinstance(e, ApiError) else f"Stopped on an unexpected error ({name})."
        if passing(e) and job.attempts < TRIES:
            await _again(service, jobs, job, run, s, who, Retry(name, message, []))
        else:
            log.error("kb_job_failed", job=job.id, kind=job.kind, error=name)
            await _failed(service, job, run, s, who, name, message)
    return True


async def _ended(service: KnowledgeService, job: Job, error: str) -> bool:
    """Whether the job's run has already ended: what fails after that is logged, and the run is never put back to
    queued or failed, which would leave it waiting with no job to run it."""
    found = await service.store.job_run(job.tenant_id, job.key)
    if found is None or found.status in WAITING:
        return False
    log.error("kb_job_failed_after_run", job=job.id, kind=job.kind, run_status=found.status, error=error)
    return True


async def _again(  # noqa: PLR0917 - the job, its run and why it failed
    service: KnowledgeService, jobs: Jobs, job: Job, run: JobRun, s: SourceRow, who: Who, e: Retry
) -> None:
    if await _ended(service, job, e.name):
        return
    if by := await service.cancelled_by(job.tenant_id, job.key):
        # Asked to stop: it is not tried again.
        await service.settle_run(who, s, "cancelled", activate=False)
        await service.store.update_run(
            job.tenant_id,
            job.key,
            {
                "status": "cancelled",
                "finished_at": datetime.now(UTC),
                "next_try_at": None,
                "log": [*run.log, e.message, f"Cancelled by {by}."],
            },
        )
        return
    wait = BACKOFF_S[min(job.attempts, len(BACKOFF_S)) - 1]
    await service.store.update_run(
        job.tenant_id,
        job.key,
        {
            "status": "queued",
            "attempt": job.attempts,
            "next_try_at": datetime.now(UTC) + timedelta(seconds=wait),
            "log": [*run.log, f"Try {job.attempts} of {TRIES}: {e.message}"],
            "errors": e.errors,
        },
        # The job is put back in the same transaction: a run that names its error has a job that names it too.
        again=(wait, e.name),
    )
    if HELD.get() is not None:
        # The write was not this job's own (no run of its key): put it back by itself.
        await jobs.retry(job, wait, error=e.name)


async def _carry_on(service: KnowledgeService, jobs: Jobs, job: Job, run: JobRun, e: SlowedDown) -> None:
    """Queues the run again after the wait the app asked for, on the same run and job, with the try given back."""
    # Read again: the part of the run that just stopped may have kept what it indexed on the options.
    now = await service.store.job_run(job.tenant_id, job.key)
    said = f"The app asked to slow down; carrying on in {e.wait_s:g} seconds (wait {e.waits} of {SLOW_DOWNS})."
    await service.store.update_run(
        job.tenant_id,
        job.key,
        {
            "status": "queued",
            "next_try_at": datetime.now(UTC) + timedelta(seconds=e.wait_s),
            "job_options": {**((now.job_options if now else None) or {}), SLOWED: e.waits},
            "log": [*run.log, *e.log, said],
            "errors": e.errors,
        },
    )
    await jobs.snooze(job, e.wait_s)


async def _failed(  # noqa: PLR0917 - the job, its run and why it failed
    service: KnowledgeService,
    job: Job,
    run: JobRun,
    s: SourceRow,
    who: Who,
    name: str,
    message: str,
) -> None:
    if await _ended(service, job, name):
        return
    await service.settle_run(who, s, "failed", activate=False)
    await service.store.update_run(
        job.tenant_id,
        job.key,
        {
            "status": "failed",
            "finished_at": datetime.now(UTC),
            "next_try_at": None,
            "log": [*run.log, message],
            "errors": [{"phase": "finish", "errorClass": name, "message": message}],
        },
    )
