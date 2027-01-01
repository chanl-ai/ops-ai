# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Readings, extractions and packet splits as background jobs, in the record every service answers its jobs in
(`ops_service_kit.jobs`): the list, one job, try again and stop. Trying a failed reading again is asking for it again
(`Readings.ask`). Nothing here tries an extraction or a split again on its own, or stops any of the three, so those
answer 409."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, TypeAdapter, ValidationError

from ops_access import ANY_TEAM, can
from ops_documents.extraction import FAILED_WORDS, REFUSALS
from ops_documents.files import Who, _each  # pyright: ignore[reportPrivateUsage] - the one bound on calls to Files
from ops_documents.models import READING_WORDS
from ops_documents.readings import (
    CONVERTER_BUSY,
    CONVERTER_BUSY_SAID,
    PAST_LIMIT,
    POLICY_CHANGED,
    POLICY_CHANGED_SAID,
    WORKER_LOST,
    Readings,
    key_parts,
)
from ops_documents.splits import UNSPLIT
from ops_documents.store.jobs import READING
from ops_documents.store.jobs_page import KIND_OF, STATE_OF, WorkRow, WorkStore
from ops_files_client import FileInfo, FilesRefused, readable_by
from ops_identity import CurrentPrincipal, Principal, ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.errors import Conflict, Forbidden, NotFound
from ops_service_kit.http import Envelope, Pagination, error_responses, ok, pagination
from ops_service_kit.jobs import (
    ALL_TEAMS,
    JobCounts,
    JobError,
    JobOut,
    JobPerson,
    JobProgress,
    JobsPage,
    JobsParams,
    JobsQuery,
    JobStateReason,
    JobSubject,
    iso_time,
    job_error,
    job_id,
    split_job_id,
)
from ops_service_kit.listing import page_sizes
from ops_service_kit.logging import get_logger
from ops_service_kit.settings import Settings

log = get_logger(__name__)

# This service's name in a job's id.
SERVICE = "documents"
UNIT = "pages"
# The subject of a job whose file is deleted, is not the person's to read, or could not be asked about in time.
UNNAMED_FILE = "File name not available"
# The most files a search by name takes from files-service: each is a parameter of three selects, and SQL Server
# refuses a statement with more than 2,100.
SEARCH_FILES = 500
# The strictest page picture level (picture_reading.LEVELS). A reading made while the team's policy was off keeps no
# level, so asking again never sends a picture under a lower one than the first ask named.
STRICTEST = "restricted"
UNREADABLE = "unreadable"
NOT_CONFIGURED = "Reading with a model is not set up on this install. An admin sets it up."
# What a person reads for each code. The stored errors can carry a library's own text or a line of the file.
SENTENCES: dict[str, str] = {
    **dict(REFUSALS.values()),
    **READING_WORDS,
    WORKER_LOST: "The service stopped several times while it worked on this file. Try it again.",
    "too_many_tries": "It was tried several times and did not finish. Try it again later.",
    "file_unavailable": "The file was deleted, or it has not passed its scan.",
    "rendition_waiting": "The file's pages were still being scanned. Try it again in a few minutes.",
    POLICY_CHANGED: POLICY_CHANGED_SAID,
    CONVERTER_BUSY: CONVERTER_BUSY_SAID,
    PAST_LIMIT: "The file has more pages than the model reads. Read it with OCR on.",
    UNREADABLE: "The file could not be read, so no fields were found.",
    "failed": FAILED_WORDS,
    "not_configured": NOT_CONFIGURED,
    "model_unavailable": "The model could not answer. Try it again.",
    "schema_error": "The model's answer did not fit the fields that were asked for.",
    "page_out_of_range": "The read asks for a page the file does not have.",
    "no_types": "The team has no document types to split the file by.",
    "partition_invalid": UNSPLIT,
}

Caller = Callable[..., Awaitable[Who]]


_INSTANT = timedelta(milliseconds=1)


class _Person(BaseModel):
    id: str
    email: str
    name: str


class _Team(BaseModel):
    id: str
    name: str


PEOPLE = TypeAdapter(list[_Person])
TEAMS = TypeAdapter(list[_Team])


class _Named:
    """The files of a page by team and id, and the names of its people and teams, as far as they were told."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], FileInfo] = {}
        self.people: dict[str, str] = {}
        self.teams: dict[str, str] = {}


class _Names:
    """The names a page of jobs shows, each kept by files-service or platform-service. All are asked for at once with
    no transaction open, and one not told in time is left out, so a slow service never costs the page."""

    def __init__(self, readings: Readings, settings: Settings) -> None:
        self.files = readings.files.client
        # Half of what the joined list waits for this service's whole answer.
        self.wait_s = settings.jobs_owner_timeout_s / 2
        self.platform: ServiceClient | None = None
        if settings.platform is not None:
            try:
                self.platform = ServiceClient.for_settings(
                    settings, service=SERVICE, audience="platform", scopes=["settings:view"]
                )
            except ValueError as e:  # no service signing key outside dev
                log.warning("jobs_names_unavailable", error=str(e))

    async def of(self, p: Principal, tenant: str, work: list[WorkRow]) -> _Named:
        named = _Named()
        files = list(dict.fromkeys((row.team, row.file_id) for row in work))

        async def file(at: tuple[str, str]) -> None:
            team, file_id = at
            try:
                named.files[at] = readable_by(p, await self.files.get(tenant, team, file_id), team=team)
            except (Forbidden, FilesRefused):
                return  # not this person's to read, or gone
            except ServiceUnreachable as e:
                log.warning("jobs_file_name_unavailable", error=type(e).__name__)

        try:
            async with asyncio.timeout(self.wait_s), asyncio.TaskGroup() as group:
                group.create_task(self._people(tenant, {row.asked_by for row in work if _is_person(row)}, named))
                group.create_task(self._teams(tenant, {row.team for row in work}, named))
                group.create_task(_each(files, file))
        except TimeoutError:
            log.warning("jobs_names_late", files=len(files), told=len(named.files))
        return named

    async def _people(self, tenant: str, keys: set[str], named: _Named) -> None:
        if self.platform is None or not keys:
            return
        asked = {"emails": sorted(k.lower() for k in keys if "@" in k), "ids": sorted(k for k in keys if "@" not in k)}
        try:
            found = PEOPLE.validate_python(await self.platform.get("/v1/people-names", params=asked, tenant=tenant))
        except (ServiceCallError, ServiceUnreachable, ValidationError) as e:
            log.warning("people_names_unavailable", error=type(e).__name__)
            return
        named.people.update({key: one.name for one in found for key in (one.email.lower(), one.id)})

    async def _teams(self, tenant: str, ids: set[str], named: _Named) -> None:
        if self.platform is None or not ids:
            return
        try:
            asked = {"ids": sorted(ids)}
            found = TEAMS.validate_python(await self.platform.get("/v1/team-names", params=asked, tenant=tenant))
        except (ServiceCallError, ServiceUnreachable, ValidationError) as e:
            log.warning("team_names_unavailable", error=type(e).__name__)
            return
        named.teams.update({t.id: t.name for t in found})

    async def files_called(self, p: Principal, me: Who, teams: list[str], words: str) -> list[str]:
        """The files of `teams` whose name holds `words`, the newest of each team first. A person who may not read
        knowledge in a team is told of none of its knowledge files, so a search never confirms the name of one."""

        async def of_team(team: str) -> list[str]:
            found = await self.files.find(me.tenant_id, team, words, limit=page_sizes()[1])
            if _holds(p, team, "knowledge", "view"):
                return [f.id for f in found]
            # A list names no references, which are what makes some files knowledge files; one file's detail does.
            detail = await _each(found, lambda f: self.files.get(me.tenant_id, team, f.id))
            return [f.id for f in detail if not f.knowledge]

        return [file_id for ids in await _each(teams, of_team) for file_id in ids][:SEARCH_FILES]


def jobs_router(readings: Readings, settings: Settings, *, who: Caller, scope: Callable[[str], Any]) -> APIRouter:
    """`who` and `scope` are the app's own: the caller, checked on the documents action the route names. The jobs are
    for people, so a service token is refused (`CurrentPrincipal`)."""
    router = APIRouter(prefix="/v1/jobs", tags=["jobs"], responses=error_responses())
    store, names = WorkStore(readings.store.engine), _Names(readings, settings)

    async def jobs(p: Principal, me: Who, work: list[WorkRow], *, every_team: bool = False) -> list[JobOut]:
        """Each row as a job for this caller."""
        if not work:
            return []
        unfinished = [row.key for row in work if STATE_OF[row.status] in ("waiting", "running")]
        due = await store.due(unfinished, every_team=every_team) if unfinished else {}
        named = await names.of(p, me.tenant_id, work)
        runs = _holds(p, me.team, "documents", "run")
        return [_job(row, due.get((row.work, row.key)), named, may_retry=runs and row.team == me.team) for row in work]

    async def held(job: str) -> WorkRow:
        """The acting team's work the id names; another team's is not found, as a made-up id is."""
        owner, rest = split_job_id(job)
        word, _, key = rest.partition(":")
        row = await store.one(word, key) if owner == SERVICE else None
        if row is None:
            raise NotFound("Job")
        return row

    async def answer(p: Principal, me: Who, row: WorkRow) -> JSONResponse:
        [job] = await jobs(p, me, [row])
        return ok(job.model_dump(mode="json", by_alias=True))

    async def files_named(p: Principal, me: Who, q: JobsParams, *, every_team: bool) -> list[str]:
        words = (q.search or "").strip()
        if not words:
            return []
        return await names.files_called(p, me, await store.teams() if every_team else [me.team], words)

    @router.get("", name="list", response_model=Envelope[JobsPage], dependencies=[scope("view")])
    async def list_jobs(  # pyright: ignore[reportUnusedFunction]
        q: JobsQuery, p: CurrentPrincipal, me: Annotated[Who, Depends(who)]
    ) -> JSONResponse:
        """The acting team's readings, extractions and packet splits as jobs, newest first, then by id. Waiting and
        running ones are always listed; `since` (30 days ago when left out) narrows the finished ones. `team=all` lists
        every team's and needs activity.view in every team. `search` matches a file's name or an id. The total counts
        under every filter; `counts` leave `state` and `kind` out. A file the person may not read is not named."""
        every_team = q.team == ALL_TEAMS
        if every_team:
            can(p, "activity", "view", team=ANY_TEAM, from_any_team=True, what="every team's jobs")
        elif q.team is not None and q.team != me.team:
            raise NotFound(f"Team {q.team}")
        files = await files_named(p, me, q, every_team=every_team)
        found = await store.page(q, files=files, every_team=every_team)
        page = JobsPage(
            data=await jobs(p, me, found.rows, every_team=every_team),
            pagination=Pagination.model_validate(pagination(found.total, found.page, q.page_size)),
            counts=JobCounts(by_state=found.by_state, by_kind=found.by_kind),
            unreachable=[],
        )
        return ok(page.model_dump(mode="json", by_alias=True))

    @router.get("/{job_id}", name="get", response_model=Envelope[JobOut], dependencies=[scope("view")])
    async def get_job(job_id: str, p: CurrentPrincipal, me: Annotated[Who, Depends(who)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One reading, extraction or packet split as a job; another team's is not found."""
        return await answer(p, me, await held(job_id))

    @router.post("/{job_id}/retry", name="retry", response_model=Envelope[JobOut], dependencies=[scope("run")])
    async def retry_job(job_id: str, p: CurrentPrincipal, me: Annotated[Who, Depends(who)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Asks for a failed reading again, under the settings it was first asked with, and answers the reading that
        makes: the same job, unless the file or the team's picture policy changed since. 409 `reading_not_failed` for a
        reading in any other state, 409 `job_not_retryable` for an extraction or a split."""
        row = await held(job_id)
        if row.work != READING:
            raise Conflict("Only a reading can be tried again from here.", code="job_not_retryable")
        if row.status != "failed":
            raise Conflict("Only a failed reading can be tried again.", code="reading_not_failed")
        settings, pictures, level = key_parts(row.settings or "")
        _, asked = await readings.ask(me, row.file_id, settings, pictures=(level or STRICTEST) if pictures else None)
        return await answer(p, me, await store.newest_reading(str(asked["digest"])) or row)

    @router.post("/{job_id}/cancel", name="cancel", response_model=Envelope[JobOut], dependencies=[scope("run")])
    async def cancel_job(job_id: str, _: CurrentPrincipal, me: Annotated[Who, Depends(who)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """409 `job_not_cancellable`: a reading, an extraction and a split run to their end."""
        del me
        await held(job_id)
        raise Conflict("This job cannot be stopped. It ends by itself.", code="job_not_cancellable")

    return router


def _holds(p: Principal, team: str, area: str, action: str) -> bool:
    try:
        can(p, area, action, team=team, what=area)
    except Forbidden:
        return False
    return True


def _is_person(row: WorkRow) -> bool:
    """Whether a person asked: an email, or the user id of one with none. A service asks under its own name."""
    return "@" in row.asked_by or row.asked_by.startswith("usr_")


def _started(row: WorkRow) -> datetime | None:
    """When the work started. A finished reading kept with one instant for its start and end has its start worked
    out from its duration, at least 1 ms: one instant reads as never timed, and a short text is read in under that."""
    if (
        row.started_at is None
        or row.finished_at is None
        or not timedelta(0) <= row.finished_at - row.started_at < _INSTANT
    ):
        return row.started_at
    return row.finished_at - max(timedelta(milliseconds=row.duration_ms or 0), _INSTANT)


def _job(row: WorkRow, due: float | None, named: _Named, *, may_retry: bool) -> JobOut:
    state = STATE_OF[row.status]
    ended = state in ("done", "failed")
    file = named.files.get((row.team, row.file_id))
    later = due if due is not None and due > time.time() else None
    reason: JobStateReason | None = None
    if state == "waiting":
        reason = "next_try" if later is not None else "worker"
    asker = row.asked_by
    started = _started(row)
    name = named.people.get(asker.lower() if "@" in asker else asker, asker)
    return JobOut(
        id=job_id(SERVICE, row.work, row.key),
        kind=KIND_OF[row.work],
        state=state,
        state_reason=reason,
        subject=JobSubject(kind="file", id=row.file_id, name=file.name if file else UNNAMED_FILE),
        team_id=row.team,
        team_name=named.teams.get(row.team),
        started_by=JobPerson(id=asker, name=name) if _is_person(row) else None,
        progress=JobProgress(done=row.pages_done or 0, total=row.pages_total, unit=UNIT)
        if row.work == READING
        else None,
        error=_error(row) if state == "failed" else None,
        queued_at=iso_time(min(row.queued_at, started) if started else row.queued_at),
        started_at=iso_time(started) if started and state != "waiting" else None,
        finished_at=iso_time(row.finished_at) if row.finished_at and ended else None,
        next_try_at=iso_time(datetime.fromtimestamp(later, UTC)) if later is not None else None,
        attempt=max(1, row.attempts),
        # Asking again reads the file as this person, so one they may not read, or not scanned clean, is not offered.
        can_retry=(
            may_retry
            and row.work == READING
            and row.status == "failed"
            and file is not None
            and file.scan.status == "clean"
        ),
        can_cancel=False,
    )


def _error(row: WorkRow) -> JobError:
    return job_error(UNREADABLE if row.status == UNREADABLE else row.error_code or "", SENTENCES)
