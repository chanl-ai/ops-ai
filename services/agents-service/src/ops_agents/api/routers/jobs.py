"""Workflow runs as background jobs, in the record every service answers its jobs in (`ops_service_kit.jobs`): the
list, one job, try again and stop. Each decision is the run routes' own (`engine.py`): who sees a run, who may retry or
cancel it, and what those do."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, TypeAlias

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ops_access import ANY_TEAM, can
from ops_contracts.errors import CODES
from ops_service_kit.errors import NotFound
from ops_service_kit.http import Envelope, Json, Pagination, pagination
from ops_service_kit.jobs import (
    ALL_TEAMS,
    JobCounts,
    JobError,
    JobOut,
    JobPerson,
    JobsPage,
    JobsQuery,
    JobStateReason,
    JobSubject,
    job_error,
    job_id,
    split_job_id,
)
from ops_store import isolation

from ...store.actor_names import UNNAMED_WORKFLOW
from ...store.jobs import KIND, STATE_OF, JobRun, JobRuns, JobRunStore
from ..actors import NamedActors, actor_reads, named_actors, parse, started_by_of
from ..auth import Principal, caller_of, key_scope, principal, reader_of
from ..deps import Runtime, runtime
from ..engine_reviews import PAYLOAD, WAITING, connect_wait
from ..envelope import ok
from ..team_names import team_names
from .engine import can_cancel, can_redrive, can_retry, cancel_run, redrive_run, retry_run, visible_run

router = APIRouter(prefix="/v1/jobs", dependencies=[Depends(principal)])

Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040
Reader: TypeAlias = Annotated[Principal, Depends(reader_of("workflows"))]  # noqa: UP040

# This service's name in a job's id.
SERVICE = "agents"
# The error model's sentence for each code an engine run fails with, safe for anyone to read.
SENTENCES = {code: row.user_message for code, row in CODES.items()}
# The pauses no person ends (ops_engine compiler): outside work, the runs a step started, a time. Any other is a
# review; a wait for a person to connect their account is outside work too, told apart by `connect_wait`.
NOT_A_PERSON = frozenset({"external", "children", "wait"})
# Who a job names as its starter; a schedule, an event, a mailbox, an agent or another run is no person.
PEOPLE = ("person", "key")


@router.get("", name="list", response_model=Envelope[JobsPage])
async def list_jobs(rt: Rt, me: Reader, q: JobsQuery) -> JSONResponse:
    """The acting team's workflow runs as jobs, newest first, then by id. Waiting, running and stuck runs are always
    listed; `since` (30 days ago when left out) narrows the finished ones. `team=all` lists every team's and needs
    activity.view in every team. The total counts under every filter; `counts` leave `state` and `kind` out. An API
    key scoped to one workflow lists that workflow's runs only.
    One transaction for this service's reads; the names of people and teams come from platform-service after it."""
    every_team = q.team == ALL_TEAMS
    if every_team:
        can(caller_of(me), "activity", "view", team=ANY_TEAM, from_any_team=True, what="every team's jobs")
    elif q.team is not None and q.team != me.team_id:
        raise NotFound(f"Team {q.team}")
    scope = key_scope(me)
    if scope is not None and scope[0] != "workflow":
        found = JobRuns([], 0, 1, {})
        jobs: list[JobOut] = []
    else:
        async with isolation.request_transaction():
            found = await JobRunStore(rt.db).page(q, workflow_id=scope[1] if scope else None, every_team=every_team)
            people = await actor_reads(rt, _starters(found.rows))
        jobs = await _jobs(rt, me, found.rows, await named_actors(rt, people))
    counts = JobCounts(by_state=found.by_state, by_kind={KIND: n} if (n := sum(found.by_state.values())) else {})
    window = Pagination.model_validate(pagination(found.total, found.page, q.page_size))
    page = JobsPage(data=jobs, pagination=window, counts=counts, unreachable=[])
    return ok(page.model_dump(mode="json", by_alias=True))


@router.get("/{job_id}", name="get", response_model=Envelope[JobOut])
async def get_job(rt: Rt, me: Reader, job_id: str) -> JSONResponse:
    """One workflow run as a job; a run the caller may not see is not found."""
    return await _answer(rt, me, _run_id(job_id))


@router.post("/{job_id}/retry", name="retry", response_model=Envelope[JobOut])
async def retry_job(rt: Rt, me: Me, job_id: str) -> JSONResponse:
    """Tries the run again: a Failed run from its failed step (redrive), a Stuck one from its last recorded step
    (retry). No second run is made and recorded steps are not run again. A run in any other state is refused (409).
    No request transaction: the run's change commits first, as on the run routes, so a worker can claim it."""
    run_id = _run_id(job_id)
    run = await visible_run(rt, run_id, me)
    if run.status == "stuck":
        await retry_run(rt, me, run_id)
    else:
        await redrive_run(rt, me, run_id)
    return await _answer(rt, me, run_id)


@router.post("/{job_id}/cancel", name="cancel", response_model=Envelope[JobOut])
async def cancel_job(rt: Rt, me: Me, job_id: str) -> JSONResponse:
    """Cancels a run that has not ended; a cancelled run is returned as it is, one that succeeded or failed is refused
    (409 run_finished). No request transaction: the run's change commits first, as on the run routes."""
    run_id = _run_id(job_id)
    await cancel_run(rt, me, run_id)
    return await _answer(rt, me, run_id)


def _run_id(job: str) -> str:
    service, run_id = split_job_id(job)
    if service != SERVICE:
        raise NotFound("Job")
    return run_id


async def _answer(rt: Runtime, me: Principal, run_id: str) -> JSONResponse:
    async with isolation.request_transaction():
        await visible_run(rt, run_id, me)
        run = await JobRunStore(rt.db).one(run_id)
        if run is None:
            raise NotFound("Job")
        people = await actor_reads(rt, _starters([run]))
    [job] = await _jobs(rt, me, [run], await named_actors(rt, people))
    return ok(job.model_dump(mode="json", by_alias=True))


def _starter(run: JobRun) -> str:
    return started_by_of({"created_by": run.created_by, "started_via": run.started_via})


def _starters(listed: Iterable[JobRun]) -> list[str]:
    """The starters to name; the others are not shown, so nothing is read for them."""
    return [who for who in map(_starter, listed) if parse(who).kind in PEOPLE]


async def _jobs(rt: Runtime, me: Principal, listed: list[JobRun], people: NamedActors) -> list[JobOut]:
    """Each run as a job for this caller; the teams' names are asked with no transaction open."""
    teams = await team_names(rt, (run.team_id for run in listed))
    return [_job(me, run, teams.get(run.team_id), people.get(_starter(run))) for run in listed]


def _job(me: Principal, run: JobRun, team_name: str | None, starter: Json | None) -> JobOut:
    return JobOut(
        id=job_id(SERVICE, run.id),
        kind=KIND,
        state=STATE_OF[run.status],
        state_reason=_reason(run),
        subject=JobSubject(kind="workflow", id=run.workflow_id, name=run.workflow_name or UNNAMED_WORKFLOW),
        team_id=run.team_id,
        team_name=team_name,
        started_by=JobPerson(id=str(starter["id"]), name=str(starter["name"])) if starter else None,
        progress=None,
        error=_error(run),
        queued_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        next_try_at=None,
        attempt=run.retries + 1,
        # What `retry_job` calls for the run's status: the engine's retry for a Stuck run, redrive for a Failed one.
        can_retry=can_retry(me, run) or can_redrive(me, run),
        can_cancel=can_cancel(me, run),
    )


def _reason(run: JobRun) -> JobStateReason | None:
    """What a waiting run waits for: a free worker, a person, or (None) a time, an event or the runs it started."""
    if run.status == "queued":
        return "worker"
    if run.status != "waiting" or run.waiting is None:
        return None
    paused = PAYLOAD(WAITING(run.waiting).get("payload") or {})
    if paused.get("kind") in NOT_A_PERSON and connect_wait(paused) is None:
        return None
    return "person"


def _error(run: JobRun) -> JobError | None:
    """The sentence for the code the run failed with. One that failed before codes were kept reads as the run page
    reads it (`run_failure`)."""
    if STATE_OF[run.status] not in ("failed", "stuck"):
        return None
    code = (run.failure or {}).get("code") or ("stuck" if run.status == "stuck" else "internal_error")
    return job_error(str(code), SENTENCES)
