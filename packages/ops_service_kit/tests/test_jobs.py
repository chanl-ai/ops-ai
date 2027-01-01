"""One list of background jobs from several owners, by failure mode: a row missing from or repeated in the joined
pages, an owner asked for more rows than it should read, an error's raw text shown to a person, counts of one owner
only, and a filter of the query lost or misspelt."""

import importlib
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from ops_service_kit.errors import ValidationFailed
from ops_service_kit.http import install_error_handlers
from ops_service_kit.settings import Settings

NEWEST, MIDDLE, OLDEST = "2026-03-02T10:00:00.000Z", "2026-03-02T09:00:00.000Z", "2026-03-01T09:00:00.000Z"


def kit() -> Any:
    return importlib.import_module("ops_service_kit.jobs")


def job(jobs: Any, job_id: str, queued_at: str) -> Any:
    return jobs.JobOut(
        id=job_id,
        kind="workflow_run",
        state="done",
        state_reason=None,
        subject=jobs.JobSubject(kind="workflow", id="wf_1", name="Refund"),
        team_id="team_a",
        team_name="Team A",
        started_by=jobs.JobPerson(id="user_1", name="Member"),
        progress=jobs.JobProgress(done=1, total=None, unit="steps"),
        error=None,
        queued_at=queued_at,
        started_at=queued_at,
        finished_at=queued_at,
        next_try_at=None,
        attempt=1,
        can_retry=False,
        can_cancel=False,
    )


def test_merged_pages_have_no_gap_and_no_repeat() -> None:
    jobs = kit()
    # Each owner's rows as its own list gives them: newest first by queuedAt, then id. Seven of the eleven share a time.
    owners = [
        [
            job(jobs, "documents:reading:5", NEWEST),
            job(jobs, "documents:reading:4", MIDDLE),
            job(jobs, "documents:reading:3", MIDDLE),
            job(jobs, "documents:reading:2", MIDDLE),
            job(jobs, "documents:reading:1", OLDEST),
        ],
        [
            job(jobs, "kb:run_4", NEWEST),
            job(jobs, "kb:run_3", MIDDLE),
            job(jobs, "kb:run_2", MIDDLE),
            job(jobs, "kb:run_1", OLDEST),
        ],
        [job(jobs, "agents:run_2", MIDDLE), job(jobs, "agents:run_1", MIDDLE)],
    ]
    every = sorted((row for rows in owners for row in rows), key=lambda row: (row.queued_at, row.id), reverse=True)
    size = 3
    for page in (1, 2, 3, 4):
        asked = [rows[: page * size] for rows in owners]  # what each owner answers for its first page * pageSize rows
        merged = jobs.merge_pages(asked, page=page, page_size=size)
        assert [row.id for row in merged] == [row.id for row in every[(page - 1) * size : page * size]], page


def test_more_rows_than_an_owner_may_read_is_refused_with_narrow_the_list() -> None:
    jobs = kit()
    assert jobs.OWNER_ROWS_MAX == 1000
    assert jobs.owner_window(10, 100) == 1000
    with pytest.raises(ValidationFailed) as refused:
        jobs.owner_window(11, 100)
    assert "narrow the list" in refused.value.message.lower()


def test_an_unknown_error_code_gives_the_fixed_sentence_and_no_raw_text() -> None:
    jobs = kit()
    sentences = {"fetch_failed": "The site did not answer."}
    known = jobs.job_error("fetch_failed", sentences)
    assert (known.code, known.message) == ("fetch_failed", "The site did not answer.")
    raw = "ConnectError: all connection attempts failed for 10.0.0.3:8443"
    assert jobs.job_error(raw, sentences).message == "It did not finish. Try it again."
    assert jobs.job_error("timed_out", sentences).message == jobs.UNKNOWN_ERROR_MESSAGE


def test_counts_of_several_owners_are_added() -> None:
    jobs = kit()
    added = jobs.add_counts(
        [
            jobs.JobCounts(by_state={"failed": 2, "running": 1}, by_kind={"document_reading": 3}),
            jobs.JobCounts(by_state={"failed": 1, "stuck": 4}, by_kind={"workflow_run": 5}),
            jobs.JobCounts(by_state={"running": 6}, by_kind={"document_reading": 1, "workflow_run": 5}),
        ]
    )
    assert added.by_state == {"failed": 3, "running": 7, "stuck": 4}
    assert added.by_kind == {"document_reading": 4, "workflow_run": 10}


async def test_a_jobs_query_keeps_every_filter_and_refuses_an_unknown_state() -> None:
    jobs = kit()
    app = FastAPI()
    install_error_handlers(app)

    async def listed(q: Any) -> dict[str, Any]:
        return q.model_dump()

    listed.__annotations__["q"] = jobs.JobsQuery  # the module is loaded by name, so the route's type is set here
    app.get("/v1/jobs")(listed)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kit") as c:
        plain = await c.get("/v1/jobs")
        full = await c.get(
            "/v1/jobs?state=failed&state=stuck&kind=workflow_run&team=all&since=2026-03-01T00:00:00.000Z"
            "&search=refund&page=2&pageSize=5"
        )
        misspelt = await c.get("/v1/jobs?state=broken")
    assert plain.json() == {
        "state": [],
        "kind": [],
        "team": None,
        "since": None,
        "search": None,
        "page": 1,
        "page_size": Settings().page_size_default,
    }
    assert full.json() == {
        "state": ["failed", "stuck"],
        "kind": ["workflow_run"],
        "team": "all",
        "since": "2026-03-01T00:00:00.000Z",
        "search": "refund",
        "page": 2,
        "page_size": 5,
    }
    assert misspelt.status_code == 400, misspelt.text
