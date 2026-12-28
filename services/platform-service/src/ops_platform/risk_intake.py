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
from typing import Annotated, Any, Literal, get_args

from pydantic import StringConstraints

from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import In, Json, ListPage, Out
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListParams

from .risk import Level, RiskProjectHub
from .store.members import Actor
from .store.risk_assessments import (
    AssessmentIdTaken,
    AssessmentRecord,
    LatestAssessment,
    RiskAssessments,
    new_review_id,
)
from .teams import Members

Decides = Literal["internal", "customers", "person"]
PersonalData = Literal["no", "not_sure", "yes"]
ActsOnOutput = Literal["advice", "checked_first", "unchecked"]
VendorModel = Literal["no", "yes"]
Reach = Literal["under_100", "up_to_10000", "over_10000"]

# The one list of questions: key, the words a person reads, and each answer with its words and points, in the order
# every screen asks them. The request types above are checked against it at import, so the two cannot drift.
QUESTIONS: tuple[tuple[str, str, Any, tuple[tuple[str, str, int], ...]], ...] = (
    ("decides", "Whose decisions does it shape?", Decides, (
        ("internal", "Only our own staff's work", 0),
        ("customers", "Decisions about customers", 2),
        ("person", "Decisions about one named person", 4),
    )),
    ("personalData", "Does it read personal data?", PersonalData, (
        ("no", "No", 0), ("not_sure", "Not sure", 1), ("yes", "Yes", 2),
    )),
    ("actsOnOutput", "What happens to what it produces?", ActsOnOutput, (
        ("advice", "A person reads it as advice", 0),
        ("checked_first", "A person checks it before it is used", 1),
        ("unchecked", "It is used without a check", 3),
    )),
    ("vendorModel", "Does it use a model from an outside vendor?", VendorModel, (("no", "No", 0), ("yes", "Yes", 1))),
    ("reach", "How many people does it reach?", Reach, (
        ("under_100", "Under 100", 0), ("up_to_10000", "Up to 10,000", 1), ("over_10000", "Over 10,000", 3),
    )),
)  # fmt: skip
# The one list of levels, highest first: value, words, the lowest points of its band, and whether a new project may
# start at it (critical comes only from an assessment or a team admin).
LEVELS: tuple[tuple[Level, str, int, bool], ...] = (
    ("critical", "Critical", 11, False),
    ("high", "High", 7, True),
    ("medium", "Medium", 4, True),
    ("low", "Low", 0, True),
)
StartLevel = Literal["high", "medium", "low"]
# A project with no level yet, as the inventory filter takes it and every screen words it (decided 2026-12-21).
UNRATED: tuple[Literal["not_rated"], str] = ("not_rated", "Not assessed")
# What the inventory's level filter takes: each level, or the unrated row.
LevelFilter = Literal["critical", "high", "medium", "low", "not_rated"]

POINTS: dict[str, dict[str, int]] = {key: {v: p for v, _, p in answers} for key, _, _, answers in QUESTIONS}
BANDS: tuple[tuple[int, Level], ...] = tuple((low, value) for value, _, low, _ in LEVELS)

for _key, _, _kind, _answers in QUESTIONS:
    assert get_args(_kind) == tuple(v for v, _, _ in _answers), f"{_key}: the request type and the table disagree"
assert get_args(Level) == tuple(v for v, *_ in LEVELS), "Level and the levels table disagree"
assert get_args(StartLevel) == tuple(v for v, _, _, start in LEVELS if start), "StartLevel and the table disagree"
assert get_args(LevelFilter) == (*get_args(Level), UNRATED[0]), "LevelFilter and the table disagree"

ReviewKind = Literal["privacy", "vendor", "sign_off", "question"]
# waiting until decided; ended when a retake replaced it; asked_again when sign-off asked for it afresh.
ReviewStatus = Literal["waiting", "approved", "rejected", "ended", "asked_again"]


class AssessmentAnswers(In):
    decides: Decides
    personal_data: PersonalData
    acts_on_output: ActsOnOutput
    vendor_model: VendorModel
    reach: Reach


AssessmentId = Annotated[str, StringConstraints(pattern=r"^ra_[A-Za-z0-9]{6,40}$")]


class AssessmentIn(In):
    # Sent by the client so a retry is safe: the same answers again answer 200, other answers 409 `already_created`.
    id: AssessmentId | None = None
    answers: AssessmentAnswers


class FormOption(Out):
    value: str
    label: str
    points: int


class FormQuestion(Out):
    key: str
    label: str
    options: list[FormOption]


class FormLevel(Out):
    value: Level
    label: str
    min_points: int
    on_create: bool


class FormUnrated(Out):
    value: Literal["not_rated"]
    label: str


class AssessmentForm(Out):
    """The questions in the order they are asked, the levels highest first, and the words for a project with none."""

    questions: list[FormQuestion]
    levels: list[FormLevel]
    unrated: FormUnrated


def assessment_form() -> AssessmentForm:
    return AssessmentForm(
        questions=[
            FormQuestion(key=k, label=w, options=[FormOption(value=v, label=a, points=p) for v, a, p in answers])
            for k, w, _, answers in QUESTIONS
        ],
        levels=[FormLevel(value=v, label=w, min_points=low, on_create=start) for v, w, low, start in LEVELS],
        unrated=FormUnrated(value=UNRATED[0], label=UNRATED[1]),
    )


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

    async def submit(self, actor: Actor, project_id: str, body: AssessmentIn) -> tuple[int, RiskAssessment]:
        """201 with the saved assessment, or 200 with it when the same id comes again with the same answers."""
        if not self.stored:
            raise _sample_refusal()
        answers = body.answers.model_dump(by_alias=True)
        points, level = score(answers)
        at = now_iso()
        made = AssessmentRecord(
            id=body.id or new_id("ra"),
            project_id=project_id,
            answers=answers,
            points=points,
            level=level,
            reviews=[r | {"requestedBy": actor.user_id, "requestedAt": at} for r in reviews_for(answers)],
            created_by=actor.user_id,
            created_at=at,
        )
        taken = Conflict(
            "An assessment with this id was saved with other answers. Reload the project to see it.",
            code="already_created",
            details={"assessmentId": made.id},
        )
        try:
            saved = await self.store.submit(
                actor.tenant_id, actor.team_id, made, actor=actor.user_id, request_id=actor.request_id
            )
        except AssessmentIdTaken as e:
            raise taken from e
        if saved is None:
            raise NotFound(_NO_PROJECT)
        if saved == "same":
            again = await self.store.one(actor.tenant_id, actor.team_id, project_id, made.id)
            if again is None:
                raise taken
            return 200, _out(again)
        return 201, _out(saved)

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
        await self.people.require_admin(
            actor, "team", "manage", in_team=True, doing="set a project's risk level in this team"
        )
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
