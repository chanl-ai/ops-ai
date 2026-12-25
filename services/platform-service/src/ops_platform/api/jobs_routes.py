"""The Jobs routes: GET /v1/jobs, /v1/jobs/counts and /v1/jobs/{id}, POST /v1/jobs/{id}/retry and /v1/jobs/{id}/cancel.

Each acts in one team, chosen as every team route chooses it (`acting`), and calls the services that own the jobs as
the person (`ops_platform.jobs`). None takes a request transaction: no other service is called while one is open.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Path, Request

from ops_identity import ServiceClient
from ops_service_kit.http import Envelope, error_responses, ok
from ops_service_kit.jobs import JobOut, JobsQuery
from ops_service_kit.settings import Settings

from ..as_person import Person
from ..jobs import Jobs, JobTotals, JoinedJobsPage
from ..store.members import Actor
from ..store.roles import RoleStore

ERRORS = error_responses()
# The owner's prefix and its own id, sent on as one path segment, which holds no slash.
JobId = Annotated[str, Path(min_length=1, max_length=200, pattern=r"^[^/\\]+$")]


def install_jobs_routes(
    app: FastAPI, acting: Callable[..., Awaitable[Actor]], settings: Settings, roles: RoleStore
) -> None:
    def client(owner: str) -> ServiceClient:
        """Built on first use and kept on `app.state.jobs_owner_clients`, by owner name."""
        clients: dict[str, ServiceClient] | None = getattr(app.state, "jobs_owner_clients", None)
        if clients is None:
            clients = app.state.jobs_owner_clients = {}
        if owner not in clients:
            clients[owner] = ServiceClient.for_settings(settings, service="platform", audience=owner)
        return clients[owner]

    async def person_of(request: Request, actor: Annotated[Actor, Depends(acting)]) -> Person:
        return Person(request.headers.get("authorization", ""), actor.tenant_id, actor.team_id)

    jobs = Jobs(roles, settings.jobs_owners, client, settings.jobs_owner_timeout_s)

    @app.get("/v1/jobs", name="list", tags=["jobs"], response_model=Envelope[JoinedJobsPage], responses=ERRORS)
    async def list_jobs(  # pyright: ignore[reportUnusedFunction]
        q: JobsQuery, actor: Annotated[Actor, Depends(acting)], person: Annotated[Person, Depends(person_of)]
    ) -> Any:
        """One page of the background jobs of every service in `sources`, newest first by `queuedAt`, then `id`.
        Waiting, running and stuck jobs are always listed; `since` (30 days ago when left out) narrows the finished
        ones by when they finished. The acting team's jobs, or every team's with `team=all`, which needs activity.view
        in every team (403 otherwise). The total counts under every filter; `counts` leave `state` and `kind` out. A
        service that did not answer in time is named in `unreachable` and its jobs are missing from the page, the
        total and the counts. 400 past the first 1,000 jobs: narrow the list."""
        return ok((await jobs.page(actor, person, q)).model_dump(by_alias=True, mode="json"))

    # Before /v1/jobs/{job_id}, which would take "counts" as an id.
    @app.get("/v1/jobs/counts", name="counts", tags=["jobs"], response_model=Envelope[JobTotals], responses=ERRORS)
    async def job_counts(person: Annotated[Person, Depends(person_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """How many of the acting team's jobs are running and stuck now, and how many failed in the last 24 hours. A
        service that did not answer in time is named in `unreachable` and not counted."""
        return ok((await jobs.totals(person)).model_dump(by_alias=True, mode="json"))

    @app.get("/v1/jobs/{job_id}", name="get", tags=["jobs"], response_model=Envelope[JobOut], responses=ERRORS)
    async def get_job(job_id: JobId, person: Annotated[Person, Depends(person_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One job, from the service its id names. 404 for a job the caller may not see; 503 when that service did not
        answer in time."""
        return ok((await jobs.one(person, job_id)).model_dump(by_alias=True, mode="json"))

    @app.post("/v1/jobs/{job_id}/retry", name="retry", tags=["jobs"], response_model=Envelope[JobOut], responses=ERRORS)
    async def retry_job(job_id: JobId, person: Annotated[Person, Depends(person_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Tries a failed or stuck job again, through the service that owns it, and answers the job as it is now. 409
        with that service's code when the job's state does not allow it. Sent to it once: on a 503 the job may have
        been started again, so read it before trying once more."""
        return ok((await jobs.act(person, job_id, "retry")).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/jobs/{job_id}/cancel", name="cancel", tags=["jobs"], response_model=Envelope[JobOut], responses=ERRORS
    )
    async def cancel_job(job_id: JobId, person: Annotated[Person, Depends(person_of)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Stops a job that has not ended, through the service that owns it, and answers the job as it is now. 409
        with that service's code when the job's state does not allow it. Sent to it once: on a 503 the job may have
        been stopped, so read it before trying once more."""
        return ok((await jobs.act(person, job_id, "cancel")).model_dump(by_alias=True, mode="json"))
