"""The background jobs of several services as one list, for the person who asked.

Each service in `OPS_JOBS_OWNERS` keeps its own jobs and answers them at its `/v1/jobs` in one shape
(`ops_service_kit.jobs`). Every call is made as the person (`ops_platform.as_person`), so each owner decides what they
may see, try again or stop; this service keeps no job. An owner has `OPS_JOBS_OWNER_TIMEOUT_S` for its whole answer and
is asked once, reads too. No transaction may be open while a call is out, so the routes take none.

A list or the counts name an owner that did not answer in `unreachable` and leave its jobs out. One job is asked of the
owner its id names: the owner's refusal is answered as it is, and no answer is a 503.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ValidationError

from ops_access import ANY_TEAM
from ops_identity import ServiceClient
from ops_identity.client import ServiceCallError, ServiceUnreachable, segment
from ops_service_kit.errors import NotFound, Unauthorized
from ops_service_kit.http import Out, Pagination, pagination
from ops_service_kit.jobs import (
    ALL_TEAMS,
    JobCounts,
    JobOut,
    JobsPage,
    JobsParams,
    add_counts,
    merge_pages,
    owner_window,
    split_job_id,
)
from ops_service_kit.listing import page_sizes
from ops_service_kit.logging import get_logger

from .as_person import Person, acting_as
from .store.members import Actor
from .store.roles import RoleStore

log = get_logger(__name__)

JOBS = "/v1/jobs"
# How far back the counts look for failed jobs; running and stuck ones are counted however old they are.
RECENT_FAILURES = timedelta(hours=24)
NO_ANSWER = "The service that runs this job did not answer in time. Open the job again to see whether it changed."

SIGN_IN_AGAIN = "Your sign-in has ended. Sign in again to see the jobs."

JobAction = Literal["retry", "cancel"]


class JoinedJobsPage(JobsPage):
    """One page of every owner's jobs. `sources` are the services asked, `unreachable` those of them left out."""

    sources: list[str]


class JobTotals(Out):
    """The acting team's jobs that need a look: running and stuck now, and failed in the last 24 hours."""

    running: int
    failed: int
    stuck: int
    unreachable: list[str]


@dataclass(frozen=True)
class Answers:
    pages: list[JobsPage]
    unreachable: list[str]


# What an owner that refuses the person its jobs adds to the list: nothing.
NONE_READABLE = JobsPage(
    data=[],
    pagination=Pagination.model_validate(pagination(0, 1, 1)),
    counts=JobCounts(by_state={}, by_kind={}),
    unreachable=[],
)
# What an owner answers with when it does not accept the person's sign-in (401): the whole list answers 401.
SIGNED_OUT = NONE_READABLE.model_copy()


@dataclass(frozen=True)
class Jobs:
    roles: RoleStore
    # The owner services in the order they are shown, and the client each is called with.
    owners: Sequence[str]
    client: Callable[[str], ServiceClient]
    timeout_s: float

    async def page(self, actor: Actor, person: Person, q: JobsParams) -> JoinedJobsPage:
        if q.team == ALL_TEAMS:
            p, access = await self.roles.live(actor.tenant_id, actor.user_id, team=ANY_TEAM)
            access.can(p, "activity", "view", team=ANY_TEAM, what="every team's jobs")
        elif q.team is not None and q.team != actor.team_id:
            # As each owner answers it; asked, their 404s would read as services that are down.
            raise NotFound(f"Team {q.team}")
        size = min(q.page_size, page_sizes()[1])
        window = owner_window(q.page, size)
        found = await self._ask_all(person, q.model_copy(update={"page": 1, "page_size": window}))
        total = sum(page.pagination.total for page in found.pages)
        return JoinedJobsPage(
            data=merge_pages((page.data for page in found.pages), page=q.page, page_size=size),
            pagination=Pagination.model_validate(pagination(total, q.page, size)),
            counts=add_counts(page.counts for page in found.pages),
            unreachable=found.unreachable,
            sources=list(self.owners),
        )

    async def totals(self, person: Person) -> JobTotals:
        since = (datetime.now(UTC) - RECENT_FAILURES).isoformat()
        found = await self._ask_all(person, JobsParams(since=since, page_size=1))
        by_state = add_counts(page.counts for page in found.pages).by_state
        return JobTotals(
            running=by_state.get("running", 0),
            failed=by_state.get("failed", 0),
            stuck=by_state.get("stuck", 0),
            unreachable=found.unreachable,
        )

    async def one(self, person: Person, job_id: str) -> JobOut:
        owner = self._owner_of(job_id)
        return _read(JobOut, await self._call(owner, person, "GET", f"{JOBS}/{segment(job_id)}"))

    async def act(self, person: Person, job_id: str, action: JobAction) -> JobOut:
        """Sent to the owner once: it may have acted although its answer did not arrive."""
        owner = self._owner_of(job_id)
        return _read(JobOut, await self._call(owner, person, "POST", f"{JOBS}/{segment(job_id)}/{action}"))

    def _owner_of(self, job_id: str) -> str:
        owner, _ = split_job_id(job_id)
        if owner not in self.owners:
            raise NotFound("Job")
        return owner

    async def _ask_all(self, person: Person, q: JobsParams) -> Answers:
        """Every owner's page, asked at the same time, so the wait is one owner's limit and not their sum."""
        async with asyncio.TaskGroup() as group:
            asked = {owner: group.create_task(self._ask(owner, person, q)) for owner in self.owners}
        found = {owner: task.result() for owner, task in asked.items()}
        if any(page is SIGNED_OUT for page in found.values()):
            # The owner is up and does not accept the person's sign-in: they sign in again, the list is not shortened.
            raise Unauthorized(SIGN_IN_AGAIN)
        return Answers(
            pages=[page for page in found.values() if page is not None],
            unreachable=[owner for owner, page in found.items() if page is None],
        )

    async def _ask(self, owner: str, person: Person, q: JobsParams) -> JobsPage | None:
        """One owner's page; None when it did not answer, SIGNED_OUT when it refused the person's sign-in."""
        try:
            return _read(JobsPage, await self._call(owner, person, "GET", JOBS, _query(q)))
        except ServiceUnreachable as e:
            log.warning("jobs_owner_unreachable", owner=owner, reason=type(e.__cause__).__name__)
        except ServiceCallError as e:
            # The person may not read jobs there: none to show, and the service is not down.
            if e.status == 403:
                return NONE_READABLE
            if e.status == 401:
                return SIGNED_OUT
            log.warning("jobs_owner_refused", owner=owner, status=e.status, code=e.code)
        return None

    async def _call(
        self, owner: str, person: Person, method: str, path: str, params: dict[str, str | int | list[str]] | None = None
    ) -> object:
        """The owner's `data`. ServiceCallError for its refusal (4xx), ServiceUnreachable (503) for anything else."""
        try:
            once = replace(self.client(owner), retries=0)
        except ValueError as e:
            # The install names this owner without its address: left out and named, as one that is down.
            raise ServiceUnreachable(NO_ANSWER) from e
        try:
            async with asyncio.timeout(self.timeout_s):
                return await once.request(method, path, params=params, **acting_as(person))
        except (TimeoutError, ServiceUnreachable) as e:
            raise ServiceUnreachable(NO_ANSWER) from e
        except ServiceCallError as e:
            if 400 <= e.status < 500:
                raise
            raise ServiceUnreachable(NO_ANSWER) from e


def _query(q: JobsParams) -> dict[str, str | int | list[str]]:
    given: dict[str, str | int | list[str]] = {"page": q.page, "pageSize": q.page_size}
    if q.state:
        given["state"] = [*q.state]
    if q.kind:
        given["kind"] = [*q.kind]
    named = {"team": q.team, "since": q.since, "search": q.search}
    return given | {name: value for name, value in named.items() if value is not None}


def _read[M: BaseModel](model: type[M], found: object) -> M:
    """An owner's reply; one of another shape is no answer."""
    try:
        return model.model_validate(found)
    except ValidationError as e:
        raise ServiceUnreachable(NO_ANSWER) from e
