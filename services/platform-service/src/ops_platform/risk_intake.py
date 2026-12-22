"""A risk project's assessment intake: five fixed questions whose answers give points, and the points a risk level.

| Question | Options and points |
|---|---|
| decides: who the output decides for | internal 0, customers 2, person 4 |
| personalData: does it use personal data | no 0, not_sure 1, yes 2 |
| actsOnOutput: who acts on the output | advice 0, checked_first 1, unchecked 3 |
| vendorModel: does it use a vendor's model | no 0, yes 1 |
| reach: how many people it affects | under_100 0, up_to_10000 1, over_10000 3 |

Bands: low 0-3, medium 4-6, high 7-10, critical 11 and over. Personal data answered yes adds a privacy review and a
vendor model answered yes a vendor review, each saved on the assessment as waiting; not sure adds none.

A submit sets the project's level, so the Portfolio and the AI inventory read it at once. A team admin (`team.manage`)
may set the level by hand instead, with a reason the audit entry keeps.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import StringConstraints

from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import In, Json, ListPage, Out
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListParams

from .risk import Level, RiskProjectHub
from .store.members import Actor
from .store.risk_assessments import AssessmentRecord, LatestAssessment, RiskAssessments, new_review_id
from .teams import Members

Decides = Literal["internal", "customers", "person"]
PersonalData = Literal["no", "not_sure", "yes"]
ActsOnOutput = Literal["advice", "checked_first", "unchecked"]
VendorModel = Literal["no", "yes"]
Reach = Literal["under_100", "up_to_10000", "over_10000"]

POINTS: dict[str, dict[str, int]] = {
    "decides": {"internal": 0, "customers": 2, "person": 4},
    "personalData": {"no": 0, "not_sure": 1, "yes": 2},
    "actsOnOutput": {"advice": 0, "checked_first": 1, "unchecked": 3},
    "vendorModel": {"no": 0, "yes": 1},
    "reach": {"under_100": 0, "up_to_10000": 1, "over_10000": 3},
}
# The lowest points of each band, highest band first.
BANDS: tuple[tuple[int, Level], ...] = ((11, "critical"), (7, "high"), (4, "medium"), (0, "low"))

ReviewKind = Literal["privacy", "vendor", "sign_off", "question"]
# waiting until decided; ended when a retake replaced it; asked_again when sign-off asked for it afresh.
ReviewStatus = Literal["waiting", "approved", "rejected", "ended", "asked_again"]


class AssessmentAnswers(In):
    decides: Decides
    personal_data: PersonalData
    acts_on_output: ActsOnOutput
    vendor_model: VendorModel
    reach: Reach


class AssessmentIn(In):
    answers: AssessmentAnswers


class AssessmentReview(Out):
    # None on a review saved before reviews had ids.
    id: str | None = None
    kind: ReviewKind
    status: ReviewStatus
    requested_by: str | None = None
    requested_at: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None
    reason: str | None = None


class RiskAssessment(Out):
    id: str
    project_id: str
    answers: dict[str, str]
    points: int
    risk_level: Level
    reviews: list[AssessmentReview]
    created_by: str
    created_at: str
    # The level the project holds now: this assessment's, or one a team admin set by hand since, with the reason.
    project_level: Level | None
    level_source: Literal["assessment", "manual"] | None
    level_reason: str | None


class PastAssessment(Out):
    id: str
    project_id: str
    answers: dict[str, str]
    points: int
    risk_level: Level
    reviews: list[AssessmentReview]
    created_by: str
    created_at: str


Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RiskLevelIn(In):
    risk_level: Level
    reason: Reason


class EvidenceCounts(Out):
    audit_entries: int
    # Null when Knowledge would not list them.
    documents: int | None


class RiskEvidence(Out):
    """One project's evidence file, as a second line or an examiner keeps it. The header (when, who, how many) comes
    first so a reader can check the file is whole; then the project as its hub shows it, its documents as Knowledge
    lists them to the person who downloaded (null with `documents_notice` when it would not), its newest assessment
    (null before the first) and every audit entry about it, newest first."""

    generated_at: str
    requested_by: str
    counts: EvidenceCounts
    project: RiskProjectHub
    documents: list[Json] | None
    documents_notice: str | None
    assessment: RiskAssessment | None
    audit_entries: list[Json]


class RiskLevelOut(Out):
    project_id: str
    risk_level: Level
    previous_level: Level | None
    level_source: Literal["manual"]
    reason: str


def score(answers: dict[str, str]) -> tuple[int, Level]:
    points = sum(POINTS[q][a] for q, a in answers.items())
    return points, next(level for low, level in BANDS if points >= low)


def reviews_for(answers: dict[str, str]) -> list[dict[str, str]]:
    added: list[dict[str, str]] = []
    if answers["personalData"] == "yes":
        added.append({"id": new_review_id(), "kind": "privacy", "status": "waiting"})
    if answers["vendorModel"] == "yes":
        added.append({"id": new_review_id(), "kind": "vendor", "status": "waiting"})
    return added


def _past(a: AssessmentRecord) -> PastAssessment:
    return PastAssessment.model_validate(
        {
            "id": a.id, "project_id": a.project_id, "answers": a.answers, "points": a.points, "risk_level": a.level,
            "reviews": a.reviews, "created_by": a.created_by, "created_at": a.created_at,
        }
    )  # fmt: skip


def _out(latest: LatestAssessment) -> RiskAssessment:
    a = latest.assessment
    assert a is not None, "callers pass an assessed project"
    return RiskAssessment.model_validate(
        {
            "id": a.id,
            "project_id": a.project_id,
            "answers": a.answers,
            "points": a.points,
            "risk_level": a.level,
            "reviews": a.reviews,
            "created_by": a.created_by,
            "created_at": a.created_at,
            "project_level": latest.project_level,
            "level_source": latest.level_source,
            "level_reason": latest.level_reason,
        }
    )


_NO_PROJECT = "No risk project with that id in this team."


def _sample_refusal() -> Conflict:
    return Conflict(
        "Assessments are not saved while AI Risk shows sample data. Ask whoever runs your install to switch it to "
        "saved data.",
        code="sample_source",
    )


@dataclass
class Intake:
    store: RiskAssessments
    people: Members
    stored: bool

    async def submit(self, actor: Actor, project_id: str, body: AssessmentIn) -> RiskAssessment:
        if not self.stored:
            raise _sample_refusal()
        answers = body.answers.model_dump(by_alias=True)
        points, level = score(answers)
        at = now_iso()
        made = AssessmentRecord(
            id=new_id("ra"),
            project_id=project_id,
            answers=answers,
            points=points,
            level=level,
            reviews=[r | {"requestedBy": actor.user_id, "requestedAt": at} for r in reviews_for(answers)],
            created_by=actor.user_id,
            created_at=at,
        )
        saved = await self.store.submit(
            actor.tenant_id, actor.team_id, made, actor=actor.user_id, request_id=actor.request_id
        )
        if saved is None:
            raise NotFound(_NO_PROJECT)
        return _out(saved)

    async def history(self, actor: Actor, project_id: str, params: ListParams) -> ListPage[PastAssessment]:
        """One page of the project's assessments, newest first; 404 when the team holds no such project."""
        found = await self.store.page(actor.tenant_id, actor.team_id, project_id, params)
        if found is None:
            raise NotFound(_NO_PROJECT)
        return {**found, "data": [_past(a) for a in found["data"]]}

    async def one(self, actor: Actor, project_id: str, assessment_id: str) -> RiskAssessment:
        """One past assessment in the latest read's shape; 404 when the project holds no such assessment."""
        found = await self.store.one(actor.tenant_id, actor.team_id, project_id, assessment_id)
        if found is None:
            raise NotFound("No assessment with that id on this project.")
        return _out(found)

    async def latest(self, actor: Actor, project_id: str) -> RiskAssessment | None:
        """None for a project never assessed, which is the usual state of a new one; 404 only when the team holds no
        such project."""
        found = await self.store.latest(actor.tenant_id, actor.team_id, project_id)
        if found is None:
            raise NotFound(_NO_PROJECT)
        return _out(found) if found.assessment is not None else None

    async def set_level(self, actor: Actor, project_id: str, body: RiskLevelIn) -> RiskLevelOut:
        if not self.stored:
            raise _sample_refusal()
        await self.people.require_admin(actor, "team", "manage", in_team=True)
        done = await self.store.set_level(
            actor.tenant_id, actor.team_id, project_id, body.risk_level, body.reason, at=now_iso(),
            actor=actor.user_id, request_id=actor.request_id,
        )  # fmt: skip
        if done is None:
            raise NotFound(_NO_PROJECT)
        return RiskLevelOut.model_validate(
            {
                "project_id": project_id,
                "risk_level": body.risk_level,
                "previous_level": done.before,
                "level_source": "manual",
                "reason": body.reason,
            }
        )
