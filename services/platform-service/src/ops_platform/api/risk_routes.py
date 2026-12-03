"""The Risk area's routes under /v1/risk: the portfolio, the overview, one project's hub and one assessment's draft
(reads), the hub's question box, and a draft's actions: accept, rewrite or regenerate a drafted risk, ask about a
question.

Each acts in one team, chosen as every team route chooses it (`acting`: X-Team-Id among the caller's teams, else 403),
and goes through the source on `app.state.risk_source` (ops_platform.risk). Every route checks, in this order: signed
in (401), the risk_area flag (404, as a route that does not exist would), then its cell in the roles grid in the acting
team (403 `role_required`): `risk.view` for every read, `risk.run` for a question, `risk.edit` for a rewrite or
regenerate, `risk.decide` for an accept. Only then is the body read (400 `validation_failed`). A draft's action reads
the draft through the source for the acting team first, so another team's draft answers 404. The routes take a
person's session only: an API key holds no risk cell (ops_access KEY_GRANTS) and is refused first with 401
`person_required`, so a script author knows a different key will not help. An accept on a risk with no supporting
evidence is refused with 400 `validation_failed`: that risk goes to the business as a question instead. The routes are
always registered, so the committed OpenAPI document does not depend on the install's flags.
"""

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Path, Query, Request
from pydantic import Field, StringConstraints

from ops_identity.fastapi import Tx
from ops_service_kit.errors import NotFound, Unauthorized, ValidationFailed
from ops_service_kit.http import Envelope, In, error_responses, ok
from ops_service_kit.settings import Settings

from ..auth import KEY_PREFIX
from ..risk import (
    DraftRisk,
    Metric,
    RiskAnswer,
    RiskAssessmentDraft,
    RiskDecision,
    RiskDraftChange,
    RiskOverview,
    RiskPortfolio,
    RiskProjectHub,
    RiskSource,
    risk_source,
)
from ..store.members import Actor
from ..store.roles import RoleStore

RecordId = Annotated[str, Path(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")]
Source = Annotated[RiskSource, Depends(risk_source)]


class RiskQuestionIn(In):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)] = Field(
        description="The question, 1 to 500 characters."
    )


class RiskRewriteIn(In):
    instruction: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] = Field(
        description="How to rewrite the risk, 1 to 1000 characters."
    )


class RiskDecisionIn(In):
    decision: Literal["accept"]


ERRORS = error_responses()


def install_risk_routes(
    app: FastAPI, acting: Callable[..., Awaitable[Actor]], settings: Settings, roles: RoleStore
) -> None:
    # Signed in first, so a caller with no credentials gets 401 as on every other route, never a 404 that
    # tells them whether the area is on. Tx comes first so `acting` reads inside the request's one transaction;
    # FastAPI caches both, so the route gets the same transaction and actor.
    # Before the session is read, so a key gets its own code rather than the bare 401 an unknown session gets.
    # Headers read from the request, not declared, so the OpenAPI document does not offer a key as a way in.
    def person_only(request: Request) -> None:
        bearer = request.headers.get("authorization", "").partition(" ")[2]
        if request.headers.get("x-api-key") or bearer.startswith(KEY_PREFIX):
            raise Unauthorized("The AI Risk area takes a person's sign-in, not an API key.", code="person_required")

    def area_on(_tx: Tx, _actor: Annotated[Actor, Depends(acting)]) -> None:
        if not settings.feature_flags.on("risk_area"):
            raise NotFound("Not found.")

    def cell(action: str) -> Any:
        # Read from the database's roles now, not the token's, so a person whose role changed is decided by the new one.
        async def holds(_tx: Tx, actor: Annotated[Actor, Depends(acting)]) -> None:
            p, access = await roles.live(actor.tenant_id, actor.user_id, team=actor.team_id)
            access.can(p, "risk", action, team=actor.team_id, what="the AI Risk area")

        return Depends(holds)

    reads = [Depends(person_only), Depends(area_on), cell("view")]

    async def draft_of(source: RiskSource, actor: Actor, assessment_id: str) -> RiskAssessmentDraft:
        found = await source.draft(actor.tenant_id, actor.team_id, assessment_id)
        if found is None:
            raise NotFound("No risk assessment with that id in this team.")
        return found

    def risk_in(draft: RiskAssessmentDraft, risk_id: str) -> DraftRisk:
        found = next((r for r in draft.risks if r.id == risk_id), None)
        if found is None:
            raise NotFound("No drafted risk with that id in this assessment.")
        return found

    @app.get(
        "/v1/risk/portfolio",
        name="portfolio",
        tags=["risk"],
        response_model=Envelope[RiskPortfolio],
        responses=ERRORS,
        dependencies=reads,
    )
    async def portfolio(_: Tx, actor: Annotated[Actor, Depends(acting)], source: Source) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Every project the team's second line reviews: the headline numbers, the weekly trend, risk by business line
        and by category, what needs a decision, and the projects, highest residual risk first."""
        return ok((await source.portfolio(actor.tenant_id, actor.team_id)).model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/overview",
        name="overview",
        tags=["risk"],
        response_model=Envelope[RiskOverview],
        responses=ERRORS,
        dependencies=reads,
    )
    async def overview(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        source: Source,
        start: Annotated[date | None, Query(alias="from", description="First day of the range")] = None,
        end: Annotated[date | None, Query(alias="to", description="Last day of the range")] = None,
        metric: Annotated[Metric, Query(description="What the heat map counts")] = "open",
    ) -> Any:
        """The team's risk over a range of at most 13 months (the sample's own weeks when none is given): the headline
        numbers, the weekly opened and closed trend, the 5x5 residual heat map counting `metric`, and risk by business
        line and by category. 400 when the range runs backwards, is too long or the metric is unknown."""
        found = await source.overview(actor.tenant_id, actor.team_id, start=start, end=end, metric=metric)
        return ok(found.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/hub",
        name="project_hub",
        tags=["risk"],
        response_model=Envelope[RiskProjectHub],
        responses=ERRORS,
        dependencies=reads,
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
        dependencies=reads,
    )
    async def assessment_draft(
        _: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, assessment_id: RecordId
    ) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One assessment's draft: its questions, the drafted risks of the open question with their citations, and the
        cited passages. 404 when the team has no such assessment."""
        return ok((await draft_of(source, actor, assessment_id)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/knowledge/answers",
        name="knowledge_answer",
        tags=["risk"],
        response_model=Envelope[RiskAnswer],
        responses=ERRORS,
        dependencies=[Depends(person_only), Depends(area_on), cell("run")],
    )
    async def knowledge_answer(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, body: RiskQuestionIn
    ) -> Any:
        """Answers a question from the team's risk knowledge (policies, the taxonomy, standards, past assessments) with
        the passages it cites; every [n] in the text is a citation in the reply. Keeps nothing."""
        return ok((await source.answer(actor.tenant_id, actor.team_id, body.question)).model_dump(by_alias=True))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/questions/{question_id}/asks",
        name="question_ask",
        tags=["risk"],
        response_model=Envelope[RiskAnswer],
        responses=ERRORS,
        dependencies=[Depends(person_only), Depends(area_on), cell("run")],
    )
    async def question_ask(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        source: Source,
        assessment_id: RecordId,
        question_id: RecordId,
        body: RiskQuestionIn,
    ) -> Any:
        """Answers a question about one of the draft's questions, with the passages it cites. 404 when the team has no
        such assessment or the draft no such question."""
        draft = await draft_of(source, actor, assessment_id)
        if all(q.id != question_id for q in draft.questions):
            raise NotFound("No question with that id in this assessment.")
        found = await source.ask(actor.tenant_id, actor.team_id, draft, question_id, body.question)
        return ok(found.model_dump(by_alias=True))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/risks/{risk_id}/decision",
        name="decision",
        tags=["risk"],
        response_model=Envelope[RiskDecision],
        responses=ERRORS,
        dependencies=[Depends(person_only), Depends(area_on), cell("decide")],
    )
    async def risk_decision(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        source: Source,
        assessment_id: RecordId,
        risk_id: RecordId,
        body: RiskDecisionIn,
    ) -> Any:
        """Accepts a drafted risk. 400 when it has no supporting evidence; 404 when the team has no such assessment or
        the draft no such risk."""
        del body  # accept is the one decision
        draft = await draft_of(source, actor, assessment_id)
        if risk_in(draft, risk_id).evidence == "none":
            raise ValidationFailed("A risk with no supporting evidence cannot be accepted; send it as a question.")
        return ok((await source.decide(actor.tenant_id, actor.team_id, draft, risk_id)).model_dump(by_alias=True))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/risks/{risk_id}/rewrite",
        name="rewrite",
        tags=["risk"],
        response_model=Envelope[RiskDraftChange],
        responses=ERRORS,
        dependencies=[Depends(person_only), Depends(area_on), cell("edit")],
    )
    async def risk_rewrite(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        source: Source,
        assessment_id: RecordId,
        risk_id: RecordId,
        body: RiskRewriteIn,
    ) -> Any:
        """Rewrites a drafted risk as the instruction says and returns the new version, with its citations. 404 when
        the team has no such assessment or the draft no such risk."""
        draft = await draft_of(source, actor, assessment_id)
        risk_in(draft, risk_id)
        found = await source.rewrite(actor.tenant_id, actor.team_id, draft, risk_id, body.instruction)
        return ok(found.model_dump(by_alias=True))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/risks/{risk_id}/regenerate",
        name="regenerate",
        tags=["risk"],
        response_model=Envelope[RiskDraftChange],
        responses=ERRORS,
        dependencies=[Depends(person_only), Depends(area_on), cell("edit")],
    )
    async def risk_regenerate(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, assessment_id: RecordId, risk_id: RecordId
    ) -> Any:
        """Drafts a drafted risk again from its sources and returns the new version. 404 when the team has no such
        assessment or the draft no such risk."""
        draft = await draft_of(source, actor, assessment_id)
        risk_in(draft, risk_id)
        return ok((await source.regenerate(actor.tenant_id, actor.team_id, draft, risk_id)).model_dump(by_alias=True))
