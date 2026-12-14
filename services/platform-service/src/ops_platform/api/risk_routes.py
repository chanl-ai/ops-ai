"""The Risk area's routes: GET /v1/risk/portfolio, /v1/risk/projects/{id}/hub and /v1/risk/assessments/{id}/draft.

Each acts in one team, chosen as every team route chooses it (`acting`: X-Team-Id among the caller's teams, else 403),
and reads through the source on `app.state.risk_source` (ops_platform.risk). The routes are always registered, so the
committed OpenAPI document does not depend on the install's flags; with risk_area off each answers 404, as a route that
does not exist would. The area adds no cell to the roles grid yet, so reading it needs `access.manage` in the acting
team (403 `admin_required` otherwise); a cell of its own comes with stored assessments.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Path

from ops_identity.fastapi import Tx
from ops_service_kit.errors import NotFound
from ops_service_kit.http import Envelope, error_responses, ok
from ops_service_kit.settings import Settings

from ..risk import RiskAssessmentDraft, RiskPortfolio, RiskProjectHub, RiskSource, risk_source
from ..store.members import Actor
from ..teams import Members

RecordId = Annotated[str, Path(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")]
Source = Annotated[RiskSource, Depends(risk_source)]


ERRORS = error_responses()


def install_risk_routes(
    app: FastAPI, acting: Callable[..., Awaitable[Actor]], settings: Settings, people: Members
) -> None:
    # Signed in first, so a caller with no credentials gets 401 as on every other route, never a 404 that
    # tells them whether the area is on. Tx comes first so `acting` reads inside the request's one transaction;
    # FastAPI caches both, so the route gets the same transaction and actor. The flag is checked before the cell, so
    # an install with the area off answers 404 to everyone and a refusal never says the area exists. The cell is read
    # from the roles the database holds now (`require_admin`), so a demoted admin loses the area at once.
    async def area_on(_tx: Tx, actor: Annotated[Actor, Depends(acting)]) -> None:
        if not settings.feature_flags.on("risk_area"):
            raise NotFound("Not found.")
        await people.require_admin(actor, "access", "manage")

    on = Depends(area_on)

    @app.get(
        "/v1/risk/portfolio",
        name="portfolio",
        tags=["risk"],
        response_model=Envelope[RiskPortfolio],
        responses=ERRORS,
        dependencies=[on],
    )
    async def portfolio(_: Tx, actor: Annotated[Actor, Depends(acting)], source: Source) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Every project the team's second line reviews: the headline numbers, the weekly trend, risk by business line
        and by category, what needs a decision, and the projects, highest residual risk first."""
        return ok((await source.portfolio(actor.tenant_id, actor.team_id)).model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/hub",
        name="project_hub",
        tags=["risk"],
        response_model=Envelope[RiskProjectHub],
        responses=ERRORS,
        dependencies=[on],
    )
    async def project_hub(_: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, project_id: RecordId) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One project's hub: its numbers, risk by category, documents by what triggers them, the latest activity, its
        assessments and the knowledge its drafts answer from. 404 when the team has no such project."""
        hub = await source.project_hub(actor.tenant_id, actor.team_id, project_id)
        if hub is None:
            raise NotFound("No risk project with that id in this team.")
        return ok(hub.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/assessments/{assessment_id}/draft",
        name="assessment_draft",
        tags=["risk"],
        response_model=Envelope[RiskAssessmentDraft],
        responses=ERRORS,
        dependencies=[on],
    )
    async def assessment_draft(
        _: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, assessment_id: RecordId
    ) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One assessment's draft: its questions, the drafted risks of the open question with their citations, and the
        cited passages. 404 when the team has no such assessment."""
        draft = await source.draft(actor.tenant_id, actor.team_id, assessment_id)
        if draft is None:
            raise NotFound("No risk assessment with that id in this team.")
        return ok(draft.model_dump(by_alias=True, mode="json"))
