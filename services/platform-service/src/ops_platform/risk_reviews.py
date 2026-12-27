"""Sending a risk project for sign-off: the request, its review on the latest assessment and the project's move to In
review. The review is decided in the Reviews queue; tools-service's system tool hands the decision back to the
decision route for the person who decided it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from pydantic import StringConstraints

from ops_service_kit.errors import Conflict, Forbidden, NotFound
from ops_service_kit.http import In, Json, Out
from ops_service_kit.ids import now_iso

from .risk_projects import RiskProject, project_out
from .risk_register import sample_refusal
from .store.members import Actor
from .store.risk_assessments import Decided, RiskAssessments
from .store.risk_projects import RiskProjects

ReviewId = Annotated[str, StringConstraints(pattern=r"^rr_[A-Za-z0-9_-]{1,60}$")]
RecordId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]

_NO_PROJECT = "No risk project with that id in this team."
_REFUSED = {
    "no_assessment": "Take the assessment before sending this project for sign-off.",
    "waiting": "A sign-off is already waiting for this project.",
    "approved": "This project is already approved. Change a risk or retake the assessment to send it again.",
}
_CODES = {"no_assessment": "no_assessment", "waiting": "sign_off_waiting", "approved": "already_approved"}


class RiskActivityEntry(Out):
    """One audit entry about a risk project, in the Audit page's shape with its detail typed as JSON."""

    id: str
    team_id: str | None
    team: str | None
    actor: str
    actor_name: str | None
    actor_email: str | None
    action: str
    kind: str
    summary: str
    # Null when the entry holds none.
    reason: str | None
    target_kind: str
    target_id: str
    target_name: str | None
    request_id: str
    at: str
    detail: Json


class SignOffIn(In):
    # The client's id for the request, so a retried send opens one review.
    id: ReviewId


@dataclass
class SignOffs:
    assessments: RiskAssessments
    projects: RiskProjects
    stored: bool

    async def request(self, actor: Actor, project_id: str, body: SignOffIn) -> RiskProject:
        if not self.stored:
            raise sample_refusal("Sign-off requests")
        outcome = await self.assessments.request_sign_off(
            actor.tenant_id, actor.team_id, project_id, body.id, at=now_iso(), actor=actor.user_id,
            request_id=actor.request_id,
        )  # fmt: skip
        if outcome == "missing":
            raise NotFound(_NO_PROJECT)
        if outcome in _REFUSED:
            raise Conflict(_REFUSED[outcome], code=_CODES[outcome])
        saved = await self.projects.one(actor.tenant_id, actor.team_id, project_id)
        if saved is None:
            raise NotFound(_NO_PROJECT)
        return project_out(saved)


class DecisionIn(In):
    project_id: RecordId
    assessment_id: RecordId
    decision: Literal["approved", "rejected"]
    # The deciding person's address, as the approval names them.
    decider: Annotated[str, StringConstraints(min_length=3, max_length=320)]
    reason: Annotated[str, StringConstraints(max_length=2000)] | None = None


class DecisionOut(Out):
    # applied: the decision is saved, now or before. not_needed: the review ended, was asked again or was decided the
    # other way, or its project is gone; nothing changed.
    outcome: Decided


class Checker(Protocol):
    async def person(self, tenant: str, *, person_id: str | None = None, email: str | None = None) -> Any: ...

    async def for_service(
        self, tenant: str, team: str, email: str, area: str, action: str, *, requested_by: str | None
    ) -> Any: ...


@dataclass
class Decisions:
    """A review decided in the Reviews queue, handed back by tools-service's system tool for the deciding person."""

    assessments: RiskAssessments
    checker: Checker

    async def decide(self, tenant: str, team: str, review_id: str, body: DecisionIn, *, request_id: str) -> Decided:
        """The decider must hold AI Risk manage, and an asker deciding their own review must also hold Approvals
        decide; either refusal asks the review again under a new id and answers 403. Permissions are checked before
        the review's state, so a refused decider is told so whatever the review holds now."""
        held = await self.assessments.review(tenant, team, body.project_id, body.assessment_id, review_id)
        if held is None:
            return "not_needed"
        # A decider removed or suspended since deciding is not found; refusing without asking again would leave the
        # review waiting under an id no queue item can decide.
        try:
            decider_id: str | None = str((await self.checker.person(tenant, email=body.decider)).id)
        except NotFound:
            decider_id = None
        if decider_id is None:
            refusal: Forbidden | None = Forbidden(
                "The person who decided is no longer an active member here, so the review is asked again.",
                code="decider_unknown",
            )
        else:
            refusal = await self._refusal(tenant, team, body.decider, decider_id, held.get("requestedBy"))
        if refusal is not None:
            await self.assessments.ask_again(
                tenant, team, body.project_id, body.assessment_id, review_id, at=now_iso(),
                actor=decider_id or "system", request_id=request_id,
            )  # fmt: skip
            raise refusal
        if decider_id is None:  # unreachable: a missing decider always refuses above
            raise AssertionError
        return await self.assessments.decide(
            tenant, team, body.project_id, body.assessment_id, review_id, decision=body.decision,
            decider=decider_id, reason=body.reason, at=now_iso(), actor=decider_id, request_id=request_id,
        )  # fmt: skip

    async def _refusal(self, tenant: str, team: str, email: str, decider: str, asker: str | None) -> Forbidden | None:
        if asker == decider:
            own = await self.checker.for_service(tenant, team, email, "approvals", "decide", requested_by=asker)
            if not own["allowed"]:
                return Forbidden("The person who asked for this review may not decide it.", code="asker_may_not_decide")
        risk = await self.checker.for_service(tenant, team, email, "risk", "manage", requested_by=None)
        if not risk["allowed"]:
            return Forbidden("Only someone who manages AI Risk may decide this review.", code="decider_lacks_risk")
        return None
