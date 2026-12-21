"""Sending a risk project for sign-off: the request, its review on the latest assessment and the project's move to In
review. The review is decided in the Reviews queue; the decision comes back through the hand-back route."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from pydantic import StringConstraints

from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import In, Json, Out
from ops_service_kit.ids import now_iso

from .risk_projects import RiskProject, project_out
from .risk_register import sample_refusal
from .store.members import Actor
from .store.risk_assessments import RiskAssessments
from .store.risk_projects import RiskProjects

ReviewId = Annotated[str, StringConstraints(pattern=r"^rr_[A-Za-z0-9_-]{1,60}$")]

_NO_PROJECT = "No risk project with that id in this team."
_REFUSED = {
    "no_assessment": "Take the assessment before sending this project for sign-off.",
    "waiting": "A sign-off is already waiting for this project.",
    "approved": "This project is already approved. Change a risk or retake the assessment to send it again.",
}
_CODES = {"no_assessment": "no_assessment", "waiting": "sign_off_waiting", "approved": "already_approved"}


class ProjectActivity(Out):
    # The newest audit entries about the project, at most ACTIVITY_LIMIT.
    data: list[Json]


ACTIVITY_LIMIT = 50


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
