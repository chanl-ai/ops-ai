"""A risk project's assessment intakes (`risk_assessments`) and its level, owned by the project's team.

A submit saves the intake, writes its level to the project's `residual` and records its audit entry in one
transaction, so the Portfolio and the AI inventory never read a level whose intake was not saved. A level set by hand
writes the project and an audit entry naming the old level, the new one and the reason, also together; later intakes
keep their own level and leave the hand-set one in place until an admin sets another.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError

from ops_service_kit.http import ListPage
from ops_service_kit.ids import new_id
from ops_service_kit.listing import ListParams
from ops_store.dialect import locked
from ops_store.listing import list_page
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
Decided = Literal["applied", "not_needed"]
_OPEN = {"waiting", "approved", "rejected"}


class _HeldReview(TypedDict, total=False):
    """The fields the waiting-questions read takes from one review kept in an assessment's reviews list."""

    kind: str
    status: str
    requestedAt: str | None


class AssessmentIdTaken(Exception):
    """The client's assessment id is already saved with other answers, on another project or in another team."""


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
    ) -> LatestAssessment | Literal["same"] | None:
        """Saves the intake and its audit entry, and sets the project's level from it unless a team admin set the level
        by hand: that level and its reason stand until an admin changes them, and the intake keeps its own level beside
        them. None when the team holds no such project, with nothing saved. "same" when this id is already saved on
        the project with these answers: the check runs under the project's row lock, so two overlapping retries save
        once. AssessmentIdTaken when the id is saved with other answers, on another project or in another team."""
        key = _key(tenant_id, team_id, a.project_id)
        async with self.team_tx(tenant_id, team_id) as c:
            row = (
                await c.execute(
                    locked(
                        sa.select(_P.name, _P.residual, _P.level_source, _P.level_reason, _P.status).where(*key),
                        risk_projects,
                    )
                )
            ).first()
            if row is None:
                return None
            name, level, source, reason, status = row
            held = (
                await c.execute(
                    sa.select(_A.project_id, _A.answers).where(
                        _A.tenant_id == tenant_id, _A.id == a.id, team_visible(risk_assessments)
                    )
                )
            ).first()
            if held is not None:
                if str(held[0]) == a.project_id and dict(held[1]) == a.answers:
                    return "same"
                raise AssessmentIdTaken(a.id)
            kept = source == "manual"
            if not kept:
                level, source, reason = a.level, "assessment", None
            await _end_earlier(c, tenant_id, a.project_id)
            await c.execute(
                risk_projects.update()
                .where(*key)
                .values(
                    residual=level,
                    level_source=source,
                    level_reason=reason,
                    status=status_after(str(status), a.reviews),
                    revision=_P.revision + 1,
                    updated_at=a.created_at,
                )
            )
            # Its requests go out below, so the start-up hand-over never sends them again.
            try:
                async with self.attempt(c):
                    await c.execute(
                        risk_assessments.insert().values(
                            tenant_id=tenant_id, team_id=team_id, handed_over_at=a.created_at, **a.__dict__
                        )
                    )
            except IntegrityError as e:
                # Another team's assessment holds the id, out of this team's sight; leaving the block undoes the
                # project update above.
                raise AssessmentIdTaken(a.id) from e
            for r in a.reviews:
                await review_requested(
                    c, r, tenant_id=tenant_id, team_id=team_id, project_id=a.project_id, assessment_id=a.id,
                    title=str(name), actor=actor,
                )  # fmt: skip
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

    async def waiting_questions(
        self, tenant_id: str, team_id: str, project_id: str | None = None
    ) -> list[tuple[str, str | None]]:
        """The project id and requestedAt of each question review still waiting, over the team's assessments or one
        project's. A retake ends the earlier assessments' waiting reviews, so they drop out here."""
        where = [_A.tenant_id == tenant_id, _A.team_id == team_id, team_visible(risk_assessments)]
        if project_id is not None:
            where.append(_A.project_id == project_id)
        async with self.team_tx(tenant_id, team_id) as c:
            rows = (await c.execute(sa.select(_A.project_id, _A.reviews).where(*where))).all()
        waiting: list[tuple[str, str | None]] = []
        for pid, reviews in rows:
            held: list[_HeldReview] = list(reviews or [])
            for r in held:
                if r.get("kind") == "question" and r.get("status") == "waiting":
                    at = r.get("requestedAt")
                    waiting.append((str(pid), at if isinstance(at, str) else None))
        return waiting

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

    async def page(
        self, tenant_id: str, team_id: str, project_id: str, params: ListParams
    ) -> ListPage[AssessmentRecord] | None:
        """One page of the project's assessments on the shared list contract, newest first; None when the team holds
        no such project."""
        async with self.team_tx(tenant_id, team_id) as c:
            if (await c.execute(sa.select(_P.id).where(*_key(tenant_id, team_id, project_id)))).first() is None:
                return None
            page = await list_page(
                c,
                sa.select(*_COLUMNS).where(
                    _A.tenant_id == tenant_id, _A.project_id == project_id, team_visible(risk_assessments)
                ),
                params,
                default_sort=_A.created_at.desc(),
            )
        return {**page, "data": [AssessmentRecord(**r) for r in page["data"]]}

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
                        _P.tenant_id == tenant_id,
                        _P.team_id == team_id,
                        _P.id == project_id,
                        team_visible(risk_projects),
                        _A.id == assessment_id,
                        team_visible(risk_assessments),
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
            project = (await c.execute(locked(sa.select(_P.name, _P.status).where(*key), risk_projects))).first()
            if project is None:
                return "missing"
            name, status = str(project[0]), str(project[1])
            rows = await c.execute(
                locked(
                    sa.select(_A.id, _A.reviews)
                    .where(_A.tenant_id == tenant_id, _A.project_id == project_id, team_visible(risk_assessments))
                    .order_by(_A.created_at.desc(), _A.id.desc()),
                    risk_assessments,
                )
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
                await review_requested(
                    c, r, tenant_id=tenant_id, team_id=team_id, project_id=project_id, assessment_id=latest_id,
                    title=name, actor=actor,
                )  # fmt: skip
        return "created"

    async def review(
        self, tenant_id: str, team_id: str, project_id: str, assessment_id: str, review_id: str
    ) -> dict[str, str] | None:
        """The review as saved on the assessment, or None when the team holds no such project, assessment or review."""
        async with self.team_tx(tenant_id, team_id) as c:
            if (await c.execute(sa.select(_P.id).where(*_key(tenant_id, team_id, project_id)))).first() is None:
                return None
            row = (
                await c.execute(
                    sa.select(_A.reviews).where(
                        _A.tenant_id == tenant_id, _A.project_id == project_id, _A.id == assessment_id,
                        team_visible(risk_assessments),
                    )
                )
            ).first()  # fmt: skip
        held: list[dict[str, str]] = list(row[0] or []) if row is not None else []
        return next((dict(r) for r in held if r.get("id") == review_id), None)

    async def ask_again(
        self, tenant_id: str, team_id: str, project_id: str, assessment_id: str, review_id: str, *, at: str,
        actor: str, request_id: str,
    ) -> None:  # fmt: skip
        """After a refused decision: a waiting review is marked asked again and a fresh waiting one of its kind is added
        under a new id, with its event, so the queue offers it to someone who may decide it. A review no longer
        waiting is left as it is."""
        async with self.team_tx(tenant_id, team_id) as c:
            found = await _locked(c, tenant_id, team_id, project_id, assessment_id)
            if found is None:
                return
            name, _status, reviews = found
            r = next((r for r in reviews if r.get("id") == review_id), None)
            if r is None or r["status"] != "waiting":
                return
            r["status"] = "asked_again"
            fresh = {
                "id": new_review_id(), "kind": r["kind"], "status": "waiting",
                "requestedBy": r.get("requestedBy", actor), "requestedAt": at,
            }  # fmt: skip
            reviews.append(fresh)
            await c.execute(
                risk_assessments.update()
                .where(_A.tenant_id == tenant_id, _A.id == assessment_id)
                .values(reviews=reviews)
            )
            detail: dict[str, JsonValue] = {"name": name, "reviewId": review_id, "askedAs": fresh["id"]}
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action="risk_review.ask_again",
                target_kind="risk_project", target_id=project_id, request_id=request_id, detail=detail,
            )  # fmt: skip
            await review_requested(
                c, fresh, tenant_id=tenant_id, team_id=team_id, project_id=project_id, assessment_id=assessment_id,
                title=name, actor=actor,
            )  # fmt: skip

    async def decide(
        self, tenant_id: str, team_id: str, project_id: str, assessment_id: str, review_id: str, *, decision: str,
        decider: str, reason: str | None, at: str, actor: str, request_id: str,
    ) -> Decided:  # fmt: skip
        """Applies a decision to a waiting review and moves the project by the status rules, with its audit entry, in
        one transaction. The project row is locked first, so two decisions at once are applied one after the other and
        both are kept. The same decision again is `applied` and writes nothing; a review that ended, was asked again
        or was decided the other way, and a project or assessment that is gone, are `not_needed`."""
        async with self.team_tx(tenant_id, team_id) as c:
            found = await _locked(c, tenant_id, team_id, project_id, assessment_id)
            if found is None:
                return "not_needed"
            name, status, reviews = found
            r = next((r for r in reviews if r.get("id") == review_id), None)
            if r is None:
                return "not_needed"
            if r["status"] != "waiting":
                return "applied" if r["status"] == decision else "not_needed"
            r |= {"status": decision, "decidedBy": decider, "decidedAt": at} | ({"reason": reason} if reason else {})
            await c.execute(
                risk_assessments.update()
                .where(_A.tenant_id == tenant_id, _A.id == assessment_id)
                .values(reviews=reviews)
            )
            moved = status_after(status, reviews)
            await c.execute(
                risk_projects.update()
                .where(*_key(tenant_id, team_id, project_id))
                .values(
                    status=moved,
                    approved_at=at if moved == "approved" else None,
                    revision=_P.revision + 1,
                    updated_at=at,
                )
            )
            detail: dict[str, JsonValue] = {
                "name": name, "reviewId": review_id, "assessmentId": assessment_id, "kind": r["kind"],
                "decision": decision, "decidedBy": decider,
            }  # fmt: skip
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action="risk_review.decide",
                target_kind="risk_project", target_id=project_id, request_id=request_id, detail=detail,
            )  # fmt: skip
        return "applied"


def status_after(status: str, reviews: list[dict[str, str]]) -> str:
    """The project's status from its latest assessment's reviews: Changes needed while one is rejected, Approved when
    the latest sign-off is approved and none waits, In review while one waits; otherwise unchanged."""
    live = [r for r in reviews if r.get("status") in _OPEN]
    if any(r["status"] == "rejected" for r in live):
        return "changes_needed"
    waiting = any(r["status"] == "waiting" for r in live)
    sign_offs = [r for r in live if r["kind"] == "sign_off"]
    if sign_offs and sign_offs[-1]["status"] == "approved" and not waiting:
        return "approved"
    return "in_review" if waiting else status


async def _locked(
    c: Any, tenant_id: str, team_id: str, project_id: str, assessment_id: str
) -> tuple[str, str, list[dict[str, str]]] | None:
    """The project's name and status and the assessment's reviews, both rows locked, project first as every review
    write locks them; None when either is gone."""
    project = (
        await c.execute(
            locked(sa.select(_P.name, _P.status).where(*_key(tenant_id, team_id, project_id)), risk_projects)
        )
    ).first()
    if project is None:
        return None
    row = (
        await c.execute(
            locked(sa.select(_A.reviews)
            .where(
                _A.tenant_id == tenant_id, _A.project_id == project_id, _A.id == assessment_id,
                team_visible(risk_assessments),
            )
            , risk_assessments)
        )
    ).first()  # fmt: skip
    if row is None:
        return None
    held: list[dict[str, str]] = list(row[0] or [])
    return str(project[0]), str(project[1]), [dict(r) for r in held]


async def _end_earlier(c: Any, tenant_id: str, project_id: str) -> None:
    """A retake ends every review still waiting on the project's earlier assessments; decided ones keep their
    verdict."""
    rows = await c.execute(
        locked(
            sa.select(_A.id, _A.reviews).where(
                _A.tenant_id == tenant_id, _A.project_id == project_id, team_visible(risk_assessments)
            ),
            risk_assessments,
        )
    )
    for aid, held in rows.all():
        stored: list[dict[str, str]] = list(held or [])
        reviews = [dict(r) for r in stored]
        if not any(r.get("status") == "waiting" for r in reviews):
            continue
        for r in reviews:
            if r.get("status") == "waiting":
                r["status"] = "ended"
        await c.execute(
            risk_assessments.update().where(_A.tenant_id == tenant_id, _A.id == aid).values(reviews=reviews)
        )


async def review_requested(
    c: Any, r: dict[str, str], *, tenant_id: str, team_id: str, project_id: str, assessment_id: str, title: str,
    actor: str,
) -> None:  # fmt: skip
    """One `risk_review.requested` event for a review now waiting, keyed by its id so the relay delivers it once."""
    payload: dict[str, JsonValue] = {
        "reviewId": r["id"], "projectId": project_id, "assessmentId": assessment_id, "subKind": r["kind"],
        "requester": r.get("requestedBy", actor), "title": title,
    }  # fmt: skip
    await add_event(
        c, platform_outbox, tenant_id=tenant_id, team_id=team_id, name=REVIEW_REQUESTED, key=r["id"], actor=actor,
        payload=payload,
    )  # fmt: skip


def new_review_id() -> str:
    return new_id("rr")
