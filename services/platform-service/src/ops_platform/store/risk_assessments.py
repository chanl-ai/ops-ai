"""A risk project's assessment intakes (`risk_assessments`) and its level, owned by the project's team.

A submit saves the intake, writes its level to the project's `residual` and records its audit entry in one
transaction, so the Portfolio and the AI inventory never read a level whose intake was not saved. A level set by hand
writes the project and an audit entry naming the old level, the new one and the reason, also together; later intakes
keep their own level and leave the hand-set one in place until an admin sets another.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from ops_store.team_scope import team_visible

from .audit import record
from .tables import risk_assessments, risk_projects
from .tenancy import TenantDb

_P = risk_projects.c
_A = risk_assessments.c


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
