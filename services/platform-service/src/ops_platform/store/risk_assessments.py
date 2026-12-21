"""A risk project's assessment intakes (`risk_assessments`) and its level, owned by the project's team.

A submit saves the intake, writes its level to the project's `residual` and records its audit entry in one
transaction, so the Portfolio and the AI inventory never read a level whose intake was not saved. A level set by hand
writes the project and an audit entry naming the old level, the new one and the reason, also together; later intakes
keep their own level and leave the hand-set one in place until an admin sets another.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import JsonValue

from ops_service_kit.ids import new_id
from ops_store.outbox import add as add_event
from ops_store.team_scope import team_visible

from .audit import record
from .tables import platform_outbox, risk_assessments, risk_projects
from .tenancy import TenantDb

_P = risk_projects.c
_A = risk_assessments.c
_COLUMNS = (_A.id, _A.project_id, _A.answers, _A.points, _A.level, _A.reviews, _A.created_by, _A.created_at)
REVIEW_REQUESTED = "risk_review.requested"
SignOff = Literal["created", "same", "missing", "no_assessment", "waiting", "approved"]


@dataclass(frozen=True)
class AssessmentRecord:
    id: str
    project_id: str
    answers: dict[str, str]
    points: int
    level: str
    reviews: list[dict[str, str]]
    created_by: str
    created_at: str


@dataclass(frozen=True)
class LatestAssessment:
    """The project's newest intake (None before its first), with the level the project holds now and its source."""

    assessment: AssessmentRecord | None
    project_level: str | None
    level_source: str | None
    level_reason: str | None


@dataclass(frozen=True)
class LevelSet:
    before: str | None


def _key(tenant_id: str, team_id: str, project_id: str) -> tuple[Any, ...]:
    return (_P.tenant_id == tenant_id, _P.team_id == team_id, _P.id == project_id, team_visible(risk_projects))


class RiskAssessments(TenantDb):
    async def submit(
        self, tenant_id: str, team_id: str, a: AssessmentRecord, *, actor: str, request_id: str
    ) -> LatestAssessment | None:
        """Saves the intake and its audit entry, and sets the project's level from it unless a team admin set the level
        by hand: that level and its reason stand until an admin changes them, and the intake keeps its own level beside
        them. None when the team holds no such project, with nothing saved."""
        key = _key(tenant_id, team_id, a.project_id)
        async with self.team_tx(tenant_id, team_id) as c:
            row = (
                await c.execute(sa.select(_P.name, _P.residual, _P.level_source, _P.level_reason).where(*key))
            ).first()
            if row is None:
                return None
            name, level, source, reason = row
            kept = source == "manual"
            if not kept:
                level, source, reason = a.level, "assessment", None
            await c.execute(
                risk_projects.update()
                .where(*key)
                .values(
                    residual=level,
                    level_source=source,
                    level_reason=reason,
                    revision=_P.revision + 1,
                    updated_at=a.created_at,
                )
            )
            await c.execute(risk_assessments.insert().values(tenant_id=tenant_id, team_id=team_id, **a.__dict__))
            detail = {"name": name, "assessmentId": a.id, "points": a.points, "level": a.level}
            await record(
                c,
                tenant_id=tenant_id,
                team_id=team_id,
                actor=actor,
                action="risk_project.assessed",
                target_kind="risk_project",
                target_id=a.project_id,
                request_id=request_id,
                detail=detail | ({"keptLevel": level} if kept else {}),
            )
        return LatestAssessment(a, level, source, reason)

    async def latest(self, tenant_id: str, team_id: str, project_id: str) -> LatestAssessment | None:
        """The project's newest intake, or None when the team holds no such project. The join starts from the project,
        so a project never assessed still answers, with no intake."""
        async with self.team_tx(tenant_id, team_id) as c:
            row = (
                await c.execute(
                    sa.select(
                        _A.id,
                        _A.project_id,
                        _A.answers,
                        _A.points,
                        _A.level,
                        _A.reviews,
                        _A.created_by,
                        _A.created_at,
                        _P.residual,
                        _P.level_source,
                        _P.level_reason,
                    )
                    .select_from(
                        risk_projects.outerjoin(
                            risk_assessments,
                            sa.and_(
                                _A.tenant_id == _P.tenant_id, _A.project_id == _P.id, team_visible(risk_assessments)
                            ),
                        )
                    )
                    .where(
                        _P.tenant_id == tenant_id,
                        _P.team_id == team_id,
                        _P.id == project_id,
                        team_visible(risk_projects),
                    )
                    .order_by(_A.created_at.desc(), _A.id.desc())
                    .limit(1)
                )
            ).first()
        if row is None:
            return None
        return LatestAssessment(
            # Columns in AssessmentRecord's field order; no intake id means the project was never assessed.
            assessment=AssessmentRecord(*row[:8]) if row[0] is not None else None,  # pyright: ignore[reportArgumentType]
            project_level=row[8],
            level_source=row[9],
            level_reason=row[10],
        )

    async def set_level(
        self, tenant_id: str, team_id: str, project_id: str, level: str, reason: str, *, at: str, actor: str,
        request_id: str,
    ) -> LevelSet | None:  # fmt: skip
        """Sets the project's level by hand with the reason, and the audit entry naming the level before, the new one
        and the reason; None when the team holds no such project."""
        key = _key(tenant_id, team_id, project_id)
        async with self.team_tx(tenant_id, team_id) as c:
            before = (await c.execute(sa.select(_P.residual, _P.name).where(*key))).first()
            if before is None:
                return None
            await c.execute(
                risk_projects.update()
                .where(*key)
                .values(
                    residual=level,
                    level_source="manual",
                    level_reason=reason,
                    revision=_P.revision + 1,
                    updated_at=at,
                )
            )
            await record(
                c,
                tenant_id=tenant_id,
                team_id=team_id,
                actor=actor,
                action="risk_project.risk_level_set",
                target_kind="risk_project",
                target_id=project_id,
                request_id=request_id,
                detail={"name": before[1], "from": before[0], "to": level, "reason": reason},
            )
        return LevelSet(before=before[0])

    async def of_project(self, tenant_id: str, team_id: str, project_id: str) -> list[AssessmentRecord] | None:
        """The project's assessments, newest first; None when the team holds no such project."""
        async with self.team_tx(tenant_id, team_id) as c:
            if (await c.execute(sa.select(_P.id).where(*_key(tenant_id, team_id, project_id)))).first() is None:
                return None
            rows = await c.execute(
                sa.select(*_COLUMNS)
                .where(_A.tenant_id == tenant_id, _A.project_id == project_id, team_visible(risk_assessments))
                .order_by(_A.created_at.desc(), _A.id.desc())
            )
            return [AssessmentRecord(*r) for r in rows.all()]  # pyright: ignore[reportArgumentType]

    async def one(self, tenant_id: str, team_id: str, project_id: str, assessment_id: str) -> LatestAssessment | None:
        """One of the project's assessments with the level the project holds now; None when the team holds no such
        project or the project no such assessment."""
        async with self.team_tx(tenant_id, team_id) as c:
            row = (
                await c.execute(
                    sa.select(*_COLUMNS, _P.residual, _P.level_source, _P.level_reason)
                    .select_from(
                        risk_projects.join(
                            risk_assessments, sa.and_(_A.tenant_id == _P.tenant_id, _A.project_id == _P.id)
                        )
                    )
                    .where(
                        *_key(tenant_id, team_id, project_id), _A.id == assessment_id, team_visible(risk_assessments)
                    )
                )
            ).first()
        if row is None:
            return None
        return LatestAssessment(AssessmentRecord(*row[:8]), row[8], row[9], row[10])  # pyright: ignore[reportArgumentType]

    async def request_sign_off(
        self, tenant_id: str, team_id: str, project_id: str, review_id: str, *, at: str, actor: str, request_id: str,
    ) -> SignOff:  # fmt: skip
        """Adds a waiting sign-off review to the project's latest assessment and moves the project to In review, with
        its audit entry and one `risk_review.requested` event, in one transaction. A review id already saved on any of
        the project's assessments answers "same" before any state is checked, so a retry is safe. From Changes needed,
        each rejected privacy or vendor review is asked again under a new id, with its own event."""
        key = _key(tenant_id, team_id, project_id)
        async with self.team_tx(tenant_id, team_id) as c:
            project = (await c.execute(sa.select(_P.name, _P.status).where(*key).with_for_update())).first()
            if project is None:
                return "missing"
            name, status = str(project[0]), str(project[1])
            rows = await c.execute(
                sa.select(_A.id, _A.reviews)
                .where(_A.tenant_id == tenant_id, _A.project_id == project_id, team_visible(risk_assessments))
                .order_by(_A.created_at.desc(), _A.id.desc())
                .with_for_update()
            )
            assessments: list[tuple[str, list[dict[str, str]]]] = [(str(r[0]), list(r[1] or [])) for r in rows]
            if any(r.get("id") == review_id for _, held in assessments for r in held):
                return "same"
            if not assessments:
                return "no_assessment"
            if status == "approved":
                return "approved"
            latest_id, held = assessments[0]
            reviews: list[dict[str, str]] = [dict(r) for r in held]
            if any(r["kind"] == "sign_off" and r["status"] == "waiting" for r in reviews):
                return "waiting"
            asked: list[dict[str, str]] = []
            if status == "changes_needed":
                for r in reviews:
                    if r["kind"] in ("privacy", "vendor") and r["status"] == "rejected":
                        r["status"] = "asked_again"
                        asked.append({"id": new_review_id(), "kind": r["kind"], "status": "waiting"})
            asked.append({"id": review_id, "kind": "sign_off", "status": "waiting"})
            for r in asked:
                r |= {"requestedBy": actor, "requestedAt": at}
            reviews += asked
            await c.execute(
                risk_assessments.update().where(_A.tenant_id == tenant_id, _A.id == latest_id).values(reviews=reviews)
            )
            await c.execute(
                risk_projects.update()
                .where(*key)
                .values(status="in_review", sign_off_requested_at=at, revision=_P.revision + 1, updated_at=at)
            )
            detail: dict[str, JsonValue] = {"name": name, "reviewId": review_id, "assessmentId": latest_id}
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action="risk_project.request_sign_off",
                target_kind="risk_project", target_id=project_id, request_id=request_id, detail=detail,
            )  # fmt: skip
            for r in asked:
                await add_event(
                    c, platform_outbox, tenant_id=tenant_id, team_id=team_id, name=REVIEW_REQUESTED, key=r["id"],
                    actor=actor,
                    payload={  # pyright: ignore[reportUnknownArgumentType]
                        "reviewId": r["id"], "projectId": project_id, "assessmentId": latest_id, "subKind": r["kind"],
                        "requester": actor, "title": name,
                    },
                )  # fmt: skip
        return "created"


def new_review_id() -> str:
    return new_id("rr")
