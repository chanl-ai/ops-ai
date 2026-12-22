"""The start-up hand-over of AI Risk reviews saved before reviews had ids.

Such a review reached no queue: no id to decide it by and no request event. At start, `teams` finds the teams holding
an intake no start has seen, with a lookup that returns tenant and team ids and nothing of the reviews, and `hand_over`
works through one team in that team's own transaction: each waiting review of a project's latest intake without an id
gets one and a `risk_review.requested` event, reviews still waiting on earlier intakes end, and every intake it saw is
marked. Rows are locked project first, as every review write locks them, and the "no id" check runs under the lock, so
two replicas starting together send one event per review. A request never reaches the lookup: it reads past every
tenant, and is refused unless no caller is set.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ops_service_kit.logging import get_logger
from ops_store import isolation
from ops_store.dialect import locked
from ops_store.team_scope import team_visible

from .lookups import RISK_HANDOVER, lookup
from .risk_assessments import new_review_id, review_requested, status_after
from .tables import risk_assessments, risk_projects
from .tenancy import RISK_HANDOVER_LOOKUP, TenantDb

log = get_logger("ops_platform.risk_handover")
_P = risk_projects.c
_A = risk_assessments.c
# The caller kinds that may run the lookup: a loop or a start, and a test.
_UNREQUESTED = {isolation.TASK, "test"}


class LookupFromRequestError(RuntimeError):
    """The hand-over lookup was entered with a request's caller set."""


def _refuse_request() -> None:
    try:
        ctx = isolation.current()
    except isolation.NoTenantError:
        return
    if ctx.kind not in _UNREQUESTED:
        raise LookupFromRequestError(f"the AI Risk hand-over lookup reads every tenant; a {ctx.kind} may not run it")


class RiskHandover(TenantDb):
    async def teams(self) -> list[tuple[str, str]]:
        """The (tenant, team) pairs holding an intake no start has handed over."""
        _refuse_request()
        async with self.system_tx(RISK_HANDOVER_LOOKUP) as c:
            return [(str(t), str(m)) for t, m in await lookup(c, RISK_HANDOVER)]

    async def hand_over(self, tenant_id: str, team_id: str, *, at: str) -> int:
        """Hands over one team's unmarked intakes; the number of review requests sent."""
        sent = 0
        async with self.team_tx(tenant_id, team_id) as c:
            projects = (
                await c.execute(
                    sa.select(_A.project_id)
                    .where(
                        _A.tenant_id == tenant_id, _A.team_id == team_id, _A.handed_over_at.is_(None),
                        team_visible(risk_assessments),
                    )
                    .distinct()
                )
            ).scalars().all()  # fmt: skip
            for project_id in sorted(str(p) for p in projects):
                sent += await _project(c, tenant_id, team_id, project_id, at=at)
        return sent


async def _project(c: Any, tenant_id: str, team_id: str, project_id: str, *, at: str) -> int:
    project = (
        await c.execute(
            locked(
                sa.select(_P.name, _P.status).where(
                    _P.tenant_id == tenant_id, _P.team_id == team_id, _P.id == project_id, team_visible(risk_projects)
                ),
                risk_projects,
            )
        )
    ).first()
    if project is None:
        return 0
    name, status = str(project[0]), str(project[1])
    rows = (
        await c.execute(
            locked(
                sa.select(_A.id, _A.reviews, _A.created_by, _A.handed_over_at)
                .where(_A.tenant_id == tenant_id, _A.project_id == project_id, team_visible(risk_assessments))
                .order_by(_A.created_at.desc(), _A.id.desc()),
                risk_assessments,
            )
        )
    ).all()
    sent = 0
    for i, (aid, held, by, marked) in enumerate(rows):
        if marked is not None:
            continue
        stored: list[dict[str, str]] = list(held or [])
        reviews = [dict(r) for r in stored]
        asked: list[dict[str, str]] = []
        for r in reviews:
            if r.get("status") != "waiting":
                continue
            if i > 0:
                r["status"] = "ended"
            elif not r.get("id"):
                r |= {"id": new_review_id(), "requestedBy": r.get("requestedBy") or str(by), "requestedAt": at}
                asked.append(r)
        await c.execute(
            risk_assessments.update()
            .where(_A.tenant_id == tenant_id, _A.id == aid)
            .values(reviews=reviews, handed_over_at=at)
        )
        for r in asked:
            await review_requested(
                c, r, tenant_id=tenant_id, team_id=team_id, project_id=project_id, assessment_id=str(aid),
                title=name, actor=str(by),
            )  # fmt: skip
        sent += len(asked)
        if i == 0 and (moved := status_after(status, reviews)) != status:
            await c.execute(
                risk_projects.update()
                .where(_P.tenant_id == tenant_id, _P.id == project_id)
                .values(status=moved, revision=_P.revision + 1, updated_at=at)
            )
    return sent


async def hand_over_reviews(handover: RiskHandover, *, at: str) -> None:
    """Every team's hand-over at start. A team that fails is logged and left for the next start, so sign-in still
    comes up."""
    try:
        teams = await handover.teams()
    except Exception as e:
        log.warning("risk_handover_unread", extra={"error": str(e)})
        return
    for tenant_id, team_id in teams:
        try:
            sent = await handover.hand_over(tenant_id, team_id, at=at)
        except Exception as e:
            log.warning("risk_handover_failed", extra={"tenant_id": tenant_id, "team_id": team_id, "error": str(e)})
            continue
        log.info("risk_handover", extra={"tenant_id": tenant_id, "team_id": team_id, "sent": sent})
