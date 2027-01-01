"""Sync runs and rebuilds as background jobs, in the record every service answers its jobs in
(`ops_service_kit.jobs`): the list, one job, try again and stop. Each decision is the source and run routes' own
(`service.py`): who sees a run, who may sync its source or cancel it, and what those do."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ops_access import ANY_TEAM, can
from ops_identity.fastapi import CurrentPrincipal
from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import Envelope, Pagination, error_responses, ok, pagination
from ops_service_kit.jobs import (
    ALL_TEAMS,
    JobCounts,
    JobError,
    JobOut,
    JobPerson,
    JobProgress,
    JobsPage,
    JobsQuery,
    JobSubject,
    iso_time,
    job_error,
    job_id,
    split_job_id,
)

from .people import is_person_key
from .service import KnowledgeService, Who
from .store.jobs import FAILED, PARTIAL, REBUILD, SKIPPED, STATE_OF, SYNC, JobRun, job_page, job_run
from .store.knowledge import WAITING

# This service's name in a job's id.
SERVICE = "kb"
SOME_FAILED = "some_failed"
APP_OFF = "app_off"
FAILED_CODE = {SYNC: "sync_failed", REBUILD: "rebuild_failed"}
# What a person reads for each code. The run's stored errors and log can carry a reader's or a site's own text.
SENTENCES = {
    SOME_FAILED: "It finished, but some documents were left out. Open the source to see which ones.",
    APP_OFF: "Nothing was read, because the source's app is off for this team or not installed.",
    FAILED_CODE[SYNC]: "The sync did not finish. Open the source to see what went wrong, then try it again.",
    FAILED_CODE[REBUILD]: "The rebuild stopped before it finished. Try it again to update the remaining documents.",
}
UNIT = "documents"

Caller = Callable[..., Awaitable[Who]]


def jobs_router(service: KnowledgeService, *, person: Caller, who: Caller, knowledge_reader: Caller) -> APIRouter:
    """The app's own dependencies: `person` and `who` resolve the caller of a read and of a write, and
    `knowledge_reader` refuses whom search refuses."""
    router = APIRouter(prefix="/v1/jobs", tags=["jobs"], responses=error_responses())

    @router.get("", name="list", response_model=Envelope[JobsPage], dependencies=[Depends(knowledge_reader)])
    async def list_jobs(  # pyright: ignore[reportUnusedFunction]
        q: JobsQuery, p: CurrentPrincipal, me: Annotated[Who, Depends(person)]
    ) -> JSONResponse:
        """The acting team's sync runs and rebuilds as jobs, newest first, then by id. Unfinished ones are
        always listed; `since` (30 days ago when left out) narrows the finished ones. `team=all` lists every team's and
        needs activity.view in every team. The total counts under every filter; `counts` leave `state` and `kind`
        out."""
        every_team = q.team == ALL_TEAMS
        if every_team:
            can(p, "activity", "view", team=ANY_TEAM, from_any_team=True, what="every team's jobs")
        elif not every_team and q.team is not None and q.team != me.team_id:
            raise NotFound(f"Team {q.team}")
        found = await job_page(service.store, me.tenant_id, q, every_team=every_team)
        page = JobsPage(
            data=await _jobs(service, me, found.rows),
            pagination=Pagination.model_validate(pagination(found.total, found.page, q.page_size)),
            counts=JobCounts(by_state=found.by_state, by_kind=found.by_kind),
            unreachable=[],
        )
        return ok(page.model_dump(mode="json", by_alias=True))

    @router.get("/{job_id}", name="get", response_model=Envelope[JobOut], dependencies=[Depends(knowledge_reader)])
    async def get_job(job_id: str, me: Annotated[Who, Depends(person)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One sync run or rebuild as a job; a run the caller may not see is not found."""
        return await _answer(service, me, _run_id(job_id))

    @router.post("/{job_id}/retry", name="retry", response_model=Envelope[JobOut])
    async def retry_job(job_id: str, me: Annotated[Who, Depends(who)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Syncs the failed run's source again, reading the documents that failed too, and answers the new run as a
        job: the failed one stays as it is. 409 `run_not_failed` for a run in any other state, and the sync's own 409
        when the source cannot sync now."""
        run = await job_run(service.store, me.tenant_id, _run_id(job_id))
        # A person who may not read the source gets the made-up id's answer, as from the sync.
        if run is None or not me.reads(run.team_id):
            raise NotFound("Job")
        if run.status != FAILED:
            raise Conflict("Only a failed run can be tried again.", code="run_not_failed")
        again = await service.sync(me, run.source_id, retry=True)
        return await _answer(service, me, again["id"])

    @router.post("/{job_id}/cancel", name="cancel", response_model=Envelope[JobOut])
    async def cancel_job(job_id: str, me: Annotated[Who, Depends(who)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Ends a waiting job, or asks a running one to stop between two documents, so it may still read as running;
        409 `run_not_running` when it is neither or was asked already."""
        run_id = _run_id(job_id)
        await service.cancel_run(me, run_id)
        return await _answer(service, me, run_id)

    return router


def _run_id(job: str) -> str:
    owner, run_id = split_job_id(job)
    if owner != SERVICE:
        raise NotFound("Job")
    return run_id


async def _answer(service: KnowledgeService, me: Who, run_id: str) -> JSONResponse:
    run = await job_run(service.store, me.tenant_id, run_id)
    if run is None:
        raise NotFound("Job")
    [job] = await _jobs(service, me, [run])
    return ok(job.model_dump(mode="json", by_alias=True))


async def _jobs(service: KnowledgeService, me: Who, runs: list[JobRun]) -> list[JobOut]:
    """Each run as a job for this caller; the names of people and teams are asked at once, with no transaction open."""
    starters = {run.started_by for run in runs}
    async with asyncio.TaskGroup() as group:
        people = group.create_task(service._owner_names(me, starters))  # pyright: ignore[reportPrivateUsage]
        teams = group.create_task(_team_names(service, me, {run.team_id for run in runs}))
    return [_job(service, me, run, people.result(), teams.result().get(run.team_id)) for run in runs]


async def _team_names(service: KnowledgeService, me: Who, ids: set[str]) -> dict[str, str]:
    return await service.people.team_names(me.tenant_id, ids) if service.people is not None and ids else {}


def _job(service: KnowledgeService, me: Who, run: JobRun, people: dict[str, str], team_name: str | None) -> JobOut:
    state = STATE_OF[run.status]
    # The check the sync and cancel routes make on the source.
    rights = service._rights(me, run.team_id, run.source_name, None)  # pyright: ignore[reportPrivateUsage]
    ended = run.ended_at
    return JobOut(
        id=job_id(SERVICE, run.id),
        kind=run.kind,
        state=state,
        state_reason=("next_try" if run.next_try_at else "worker") if state == "waiting" else None,
        subject=JobSubject(kind="source", id=run.source_id, name=run.source_name),
        team_id=run.team_id,
        team_name=team_name,
        # The schedule and other services start runs under a name of their own, which is no person.
        started_by=JobPerson(id=run.started_by, name=people.get(run.started_by, run.started_by))
        if is_person_key(run.started_by)
        else None,
        progress=_progress(run),
        error=_error(run),
        queued_at=iso_time(run.started_at),
        started_at=None if state == "waiting" else iso_time(run.started_at),
        finished_at=iso_time(ended) if ended else None,
        next_try_at=iso_time(run.next_try_at) if run.next_try_at else None,
        attempt=1,
        can_retry=run.status == FAILED and rights["canEdit"],
        can_cancel=run.status in WAITING and run.cancelled_by is None and rights["canEdit"],
    )


def _progress(run: JobRun) -> JobProgress | None:
    """A rebuild counts the documents it looked at, a sync those it listed less the ones still being read; None for a
    run that found no document."""
    counts = run.counts
    if run.kind == REBUILD:
        total, done = counts.get("total", 0), counts.get("checked", 0)
    else:
        total = counts.get("listed", 0)
        done = max(0, total - counts.get("reading", 0))
    return JobProgress(done=done, total=total, unit=UNIT) if total else None


def _error(run: JobRun) -> JobError | None:
    code = {PARTIAL: SOME_FAILED, SKIPPED: APP_OFF, FAILED: FAILED_CODE[run.kind]}.get(run.status)
    return job_error(code, SENTENCES) if code else None
