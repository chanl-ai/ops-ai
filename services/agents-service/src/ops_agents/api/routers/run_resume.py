"""POST /v1/runs/{run_id}/steps/{step}/resume: an outside system hands a workflow step it was given the work of
its result, and the run carries on.

No person calls it: the bearer token is the step's own resume token (api/engine_resume.py), bound to the run, step,
pass, interrupt and team, so it resumes that one pause and nothing else. 401 for a token this service did not sign or
one that expired, 404 for a run its team does not see, 409 `already_resumed` once the pause has been resumed (by
another answer, its event or its time limit), 409 `run_not_waiting` when the time limit has passed and the run has
not left the step yet, 409 `not_answered_by_link` for a step other than Wait for or Ask, which goes on waiting.
"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ops_engine.store import DefinitionStore, RunStore
from ops_service_kit.errors import Conflict, NotFound, Unauthorized
from ops_service_kit.http import Envelope, Json, Out
from ops_store import isolation

from ...store.engine import EngineTransactions
from ..deps import Runtime, runtime
from ..engine_resume import (
    TOO_LATE,
    BadResumeToken,
    ResumeClaim,
    TimeLimitPassedError,
    answered_with,
    answers_by_link,
    read_token,
    resumed,
)
from ..envelope import ok

router = APIRouter(prefix="/v1/runs")
Rt = Annotated[Runtime, Depends(runtime)]


class ResumeBody(BaseModel):
    """The outside system's result, whatever its fields: the step goes on with it as its output, and a step that sets
    an answer schema names the fields later steps read."""

    model_config = ConfigDict(extra="allow")


class ResumeOut(Out):
    run_id: str
    status: str


# The kind of context a resume token sets: an outside system holding one step's token, not a person or a service.
RESUME_CALLBACK = "resume-callback"


async def resume_caller(
    rt: Rt, run_id: str, step: str, authorization: Annotated[str | None, Header()] = None
) -> ResumeClaim:
    """How an outside system authenticates a resume: the step's own signed token, which enters the run's team for the
    request (check_standards rule 5 counts it as an auth dependency). A person's token or a service token is refused,
    since either could resume any step its team can see."""
    token = (authorization or "").removeprefix("Bearer ").strip()
    try:
        claim = read_token(rt.settings.session_token_key.get_secret_value(), token)
    except BadResumeToken as e:
        raise Unauthorized(f"Not a resume token for this step: {e}.", code="bad_resume_token") from e
    if claim.run_id != run_id or claim.node != step:
        raise Unauthorized("This token resumes another step.", code="bad_resume_token")
    isolation.enter(claim.tenant, claim.team, kind=RESUME_CALLBACK)
    return claim


@router.post(
    "/{run_id}/steps/{step}/resume",
    name="resume_step",
    tags=["runs"],
    status_code=202,
    response_model=Envelope[ResumeOut],
)
async def resume_step(
    rt: Rt, run_id: str, step: str, body: ResumeBody, claim: Annotated[ResumeClaim, Depends(resume_caller)]
) -> JSONResponse:
    """Resumes the step parked on outside work with the posted result, which the step goes on with. The same result
    posted again gets the first reply, so a caller whose reply got lost sends it again. No request
    transaction: resuming queues the run for the worker, and folding that commit into the request's would change when
    the worker sees it."""
    tx = EngineTransactions(rt.db)
    run = await RunStore(tx).row(run_id)
    if run is None:
        raise NotFound("The run")
    waiting = run.waiting or {}
    current = (
        run.status == "waiting"
        and waiting.get("interruptId") == claim.interrupt_id
        and str(waiting.get("node")) == claim.node
        and int(cast(int, waiting.get("iteration") or 0)) == claim.iteration
    )
    answer: Json = {"callback": body.model_dump()}
    if current and not await answers_by_link(DefinitionStore(tx), run):
        raise Conflict("Only a Wait for or Ask step is answered through a link.", code="not_answered_by_link")
    try:
        went_on = current and await resumed(rt.db, run.id, run.team_id, waiting, answer, source="callback")
    except TimeLimitPassedError as e:
        raise Conflict(TOO_LATE, code="run_not_waiting") from e
    if not went_on and not await answered_with(rt.db, run_id, claim.interrupt_id, answer):
        raise Conflict("This step was already resumed.", code="already_resumed")
    return ok({"runId": run_id, "status": "queued"}, status=202)
