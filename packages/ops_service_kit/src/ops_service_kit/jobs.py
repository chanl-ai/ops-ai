"""One record for a background job, and one list made of the jobs several services own.

An owner service keeps its jobs in its own tables and answers them in this shape:

  @router.get("", response_model=Envelope[JobsPage])
  async def list_jobs(p: CurrentPrincipal, _: Tx, q: JobsQuery, rt: Rt) -> JSONResponse:
      return ok(await jobs.list(rt, q))

It builds each id with `job_id("documents", "reading", row_id)`, words each failure with `job_error(code, SENTENCES)`,
so no exception text reaches a person. Rows come newest first by `queuedAt`, then by `id`, both descending.

Three rules hold for every owner:

- A waiting, running or stuck job is always listed. A finished one (done, failed, cancelled) is listed when it finished
  at or after `q.finished_since(now_iso())`: the caller's `since`, else `FINISHED_DAYS` ago.
- `pagination.total` counts the rows matching every filter. `counts.byState` and `counts.byKind` count the rows matching
  the team, `since` and `search`, whatever `state` and `kind` say, as a list's facets do.
- A page holds up to `OWNER_ROWS_MAX` rows, not `OPS_PAGE_SIZE_MAX`: the joining service asks an owner for all its first
  rows as one page.

The joining service asks every owner for page 1 of `owner_window(page, page_size)` rows, puts them together with
`merge_pages` and adds the counts with `add_counts`. An owner that did not answer is named in `JobsPage.unreachable`.
`split_job_id` says which owner a job's id belongs to.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, get_args

from fastapi import Depends, Query
from pydantic import BaseModel, Field, field_validator

from .errors import NotFound, ValidationFailed
from .http import Out, Pagination
from .listing import page_sizes

JobKind = Literal[
    "knowledge_sync",
    "knowledge_rebuild",
    "document_reading",
    "document_extraction",
    "packet_split",
    "workflow_run",
    "event_delivery",
]
JobState = Literal["waiting", "running", "done", "failed", "stuck", "cancelled"]
# What a waiting job waits for: a person's decision, a free worker, or the time of its next try.
JobStateReason = Literal["person", "worker", "next_try"]

JOB_KINDS: tuple[JobKind, ...] = get_args(JobKind)
JOB_STATES: tuple[JobState, ...] = get_args(JobState)
JOB_STATE_REASONS: tuple[JobStateReason, ...] = get_args(JobStateReason)

# The `team` value that asks for every team's jobs; the owner checks the right to it.
ALL_TEAMS = "all"
# The most rows one owner is asked for to make one joined page: each owner reads all the rows before the page again.
OWNER_ROWS_MAX = 1000
# How long a finished job stays on the list. A filter on the finish time; no row is deleted for it.
FINISHED_DAYS = 30
# What a person reads for a failure its owner has no sentence for, and the code sent with it.
UNKNOWN_ERROR_MESSAGE = "It did not finish. Try it again."
UNKNOWN_ERROR_CODE = "unknown"

_ID_SEPARATOR = ":"


class JobSubject(Out):
    """What the job works on: a source, a file, a workflow."""

    kind: str
    id: str
    name: str


class JobPerson(Out):
    id: str
    name: str


class JobProgress(Out):
    """How far the job is; `total` is null while it is not known."""

    done: int
    total: int | None
    unit: str


class JobError(Out):
    """Why the job failed; built with `job_error`, never from an exception's text."""

    code: str
    message: str


class JobOut(Out):
    """One background job. Times are ISO strings as `ops_service_kit.ids.now_iso` writes them, so they sort as text."""

    id: str
    kind: JobKind
    state: JobState
    state_reason: JobStateReason | None
    subject: JobSubject
    team_id: str | None
    team_name: str | None
    # Null for a job a schedule or an event started.
    started_by: JobPerson | None
    progress: JobProgress | None
    error: JobError | None
    queued_at: str
    started_at: str | None
    finished_at: str | None
    next_try_at: str | None
    attempt: int
    # Decided by the owner for this person and this state.
    can_retry: bool
    can_cancel: bool


class JobCounts(Out):
    """How many jobs are in each state and of each kind; a value with no jobs may be left out."""

    by_state: dict[str, int]
    by_kind: dict[str, int]


class JobsPage(Out):
    data: list[JobOut]
    pagination: Pagination
    counts: JobCounts
    # The owners that did not answer, whose jobs are missing from `data` and the counts; empty in an owner's own reply.
    unreachable: list[str]


class JobsParams(BaseModel):
    state: list[JobState] = Field(default_factory=list[JobState])
    kind: list[JobKind] = Field(default_factory=list[JobKind])
    # None is the acting team, `ALL_TEAMS` every team.
    team: str | None = None
    # Narrows finished jobs only, by the time they finished; written as `now_iso` writes it.
    since: str | None = None
    search: str | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default_factory=lambda: page_sizes()[0], ge=1)

    @field_validator("page_size")
    @classmethod
    def _capped(cls, size: int) -> int:
        return min(size, OWNER_ROWS_MAX)

    @field_validator("since")
    @classmethod
    def _iso_time(cls, since: str | None) -> str | None:
        if since is None:
            return None
        try:
            at = datetime.fromisoformat(since)
            return iso_time(at if at.tzinfo else at.replace(tzinfo=UTC))
        except (ValueError, OverflowError) as e:
            # Not a ValueError: the query is read in a dependency, where pydantic's own error would answer 500.
            raise ValidationFailed("`since` must be an ISO time, such as 2026-03-01T00:00:00Z.") from e

    def finished_since(self, now_iso: str) -> str:
        """The finish time from which finished jobs are listed."""
        return self.since or shown_since(now_iso)


def jobs_params(
    *,
    state: Annotated[list[JobState] | None, Query()] = None,
    kind: Annotated[list[JobKind] | None, Query()] = None,
    team: str | None = None,
    since: str | None = None,
    search: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int | None, Query(alias="pageSize", ge=1)] = None,
) -> JobsParams:
    given = {} if page_size is None else {"page_size": page_size}
    return JobsParams(
        state=state or [],
        kind=kind or [],
        team=team or None,
        since=since or None,
        search=search or None,
        page=page,
        **given,
    )


JobsQuery = Annotated[JobsParams, Depends(jobs_params)]


def owner_window(page: int, page_size: int) -> int:
    """How many of its first rows each owner must give for this joined page; refused above `OWNER_ROWS_MAX`."""
    rows = page * page_size
    if rows > OWNER_ROWS_MAX:
        raise ValidationFailed(
            f"Only the first {OWNER_ROWS_MAX} jobs can be paged through. Narrow the list with a filter or a search."
        )
    return rows


def merge_pages(pages: Iterable[Iterable[JobOut]], *, page: int, page_size: int) -> list[JobOut]:
    """The joined page, from each owner's first `owner_window(page, page_size)` rows. The id breaks a tie of times, so
    every page sees the same order and no job is missed or shown twice."""
    rows = sorted((row for rows in pages for row in rows), key=lambda row: (row.queued_at, row.id), reverse=True)
    return rows[(page - 1) * page_size : page * page_size]


def add_counts(counts: Iterable[JobCounts]) -> JobCounts:
    by_state: Counter[str] = Counter()
    by_kind: Counter[str] = Counter()
    for one in counts:
        by_state.update(one.by_state)
        by_kind.update(one.by_kind)
    return JobCounts(by_state=dict(by_state), by_kind=dict(by_kind))


def job_error(code: str, sentences: Mapping[str, str]) -> JobError:
    """The owner's sentence for `code`. A code it has no sentence for may be raw exception text, so neither the code
    nor any part of it is sent on."""
    message = sentences.get(code)
    if message is None:
        return JobError(code=UNKNOWN_ERROR_CODE, message=UNKNOWN_ERROR_MESSAGE)
    return JobError(code=code, message=message)


def job_id(owner: str, *parts: str) -> str:
    """`job_id("documents", "reading", "5")` is `documents:reading:5`."""
    return _ID_SEPARATOR.join((owner, *parts))


def split_job_id(job_id: str) -> tuple[str, str]:
    """The owner of a job and the rest of its id, which only that owner reads."""
    owner, _, rest = job_id.partition(_ID_SEPARATOR)
    if not owner or not rest:
        raise NotFound("Job")
    return owner, rest


def shown_since(now_iso: str) -> str:
    """The finish time from which finished jobs are listed: `FINISHED_DAYS` before now, written as `now_iso` is."""
    return iso_time(datetime.fromisoformat(now_iso) - timedelta(days=FINISHED_DAYS))


def iso_time(at: datetime) -> str:
    """`at` as `ops_service_kit.ids.now_iso` writes a time, so the two compare as text."""
    return at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


__all__ = [
    "ALL_TEAMS",
    "FINISHED_DAYS",
    "JOB_KINDS",
    "JOB_STATES",
    "JOB_STATE_REASONS",
    "OWNER_ROWS_MAX",
    "UNKNOWN_ERROR_CODE",
    "UNKNOWN_ERROR_MESSAGE",
    "JobCounts",
    "JobError",
    "JobKind",
    "JobOut",
    "JobPerson",
    "JobProgress",
    "JobState",
    "JobStateReason",
    "JobSubject",
    "JobsPage",
    "JobsParams",
    "JobsQuery",
    "add_counts",
    "iso_time",
    "job_error",
    "job_id",
    "jobs_params",
    "merge_pages",
    "owner_window",
    "shown_since",
    "split_job_id",
]
