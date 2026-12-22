"""An assessment's drafted risks (`risk_drafts`), one draft per assessment, owned by the project's team.

A draft is written whole, after every answer came back, so a saved draft is always complete; a remake replaces the
previous one. The client names the draft's id, so a retried make finds the draft it saved. Each item's id is a record
id, never a position, so an accepted item keeps its link to the register after a remake.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError

from ops_store.dialect import locked
from ops_store.outbox import add as add_event
from ops_store.team_scope import team_visible

from .audit import record
from .risk_assessments import REVIEW_REQUESTED
from .tables import platform_outbox, risk_assessments, risk_drafts, risk_projects
from .tenancy import TenantDb

_P = risk_projects.c
_A = risk_assessments.c
_D = risk_drafts.c


class Citation(TypedDict):
    """One passage a drafted answer cites, with the base it came from as `role`."""

    n: int
    kbId: str
    role: Literal["project", "corpus"]
    documentId: str
    title: str
    section: str
    page: int | None
    snippet: str


class Answered(TypedDict):
    """The parts of one Knowledge answer a drafted item keeps."""

    text: str
    citations: list[Citation]
    kbAnswerId: str
    noAnswer: bool


class Item(Answered):
    """One drafted risk as stored in the draft's `items`; `riskId` once accepted, `reviewId` once sent."""

    id: str
    question: str
    verdict: str
    riskId: NotRequired[str]
    reviewId: NotRequired[str]


class ItemPatch(TypedDict, total=False):
    """The fields one draft action changes on an item."""

    text: str
    citations: list[Citation]
    kbAnswerId: str
    noAnswer: bool
    verdict: str
    riskId: str
    reviewId: str


@dataclass(frozen=True)
class AssessmentOf:
    """What a draft needs to know about the assessment it is drafted from."""

    id: str
    project_id: str
    project_name: str
    kb_id: str


@dataclass(frozen=True)
class DraftRecord:
    id: str
    project_id: str
    assessment_id: str
    items: list[Item]
    created_by: str
    created_at: str


Saved = Literal["created", "same", "taken", "missing"]
ItemChange = Literal["changed", "missing"]


class RiskDrafts(TenantDb):
    async def assessment(self, tenant_id: str, team_id: str, assessment_id: str) -> AssessmentOf | None:
        """The team's assessment with its project's name and knowledge base; None when the team holds neither."""
        async with self.team_tx(tenant_id, team_id) as c:
            row = (
                await c.execute(
                    sa.select(_A.id, _A.project_id, _P.name, _P.kb_id)
                    .select_from(
                        risk_assessments.join(
                            risk_projects, sa.and_(_P.tenant_id == _A.tenant_id, _P.id == _A.project_id)
                        )
                    )
                    .where(
                        _A.tenant_id == tenant_id, _A.id == assessment_id, _P.team_id == team_id,
                        team_visible(risk_projects), team_visible(risk_assessments),
                    )
                )
            ).first()  # fmt: skip
        return None if row is None else AssessmentOf(str(row[0]), str(row[1]), str(row[2]), str(row[3]))

    async def by_id(self, tenant_id: str, team_id: str, draft_id: str) -> DraftRecord | None:
        async with self.team_tx(tenant_id, team_id) as c:
            return await _one(c, tenant_id, team_id, _D.id == draft_id)

    async def of_assessment(self, tenant_id: str, team_id: str, assessment_id: str) -> DraftRecord | None:
        async with self.team_tx(tenant_id, team_id) as c:
            return await _one(c, tenant_id, team_id, _D.assessment_id == assessment_id)

    async def save(
        self, tenant_id: str, team_id: str, d: DraftRecord, *, name: str, actor: str, request_id: str
    ) -> Saved:
        """Replaces the assessment's draft with `d` and writes its audit entry. A draft already saved under `d.id`
        answers `same` for this assessment and `taken` for another, and saves nothing."""
        async with self.team_tx(tenant_id, team_id) as c:
            held = await _one(c, tenant_id, team_id, _D.id == d.id)
            if held is not None:
                return "same" if held.assessment_id == d.assessment_id else "taken"
            key = (_A.tenant_id == tenant_id, _A.id == d.assessment_id, team_visible(risk_assessments))
            if (await c.execute(locked(sa.select(_A.id).where(*key), risk_assessments))).first() is None:
                return "missing"
            # A remake rewrites the assessment's one row in place: the tenant role holds no delete on drafts.
            mine = (_D.tenant_id == tenant_id, _D.team_id == team_id, _D.assessment_id == d.assessment_id)
            try:
                async with self.attempt(c):
                    remade = await c.execute(
                        risk_drafts.update()
                        .where(*mine)
                        .values(id=d.id, items=d.items, created_by=d.created_by, created_at=d.created_at)
                    )
                    if remade.rowcount == 0:
                        await c.execute(risk_drafts.insert().values(tenant_id=tenant_id, team_id=team_id, **d.__dict__))
            except IntegrityError:
                # The same make, saved by a request that ran at the same moment.
                return "same"
            detail: dict[str, JsonValue] = {"name": name, "draftId": d.id, "assessmentId": d.assessment_id}
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action="risk_draft.create",
                target_kind="risk_project", target_id=d.project_id, request_id=request_id, detail=detail,
            )  # fmt: skip
        return "created"

    async def change_item(
        self,
        tenant_id: str,
        team_id: str,
        assessment_id: str,
        item_id: str,
        *,
        values: ItemPatch,
        action: str,
        actor: str,
        request_id: str,
        question: dict[str, str] | None = None,
    ) -> tuple[ItemChange, Item | None]:
        """Merges `values` into one item of the assessment's draft with its audit entry. With `question`, also adds a
        waiting question review to the assessment and one review request event, in the same transaction."""
        async with self.team_tx(tenant_id, team_id) as c:
            held = await _one(c, tenant_id, team_id, _D.assessment_id == assessment_id, lock=True)
            item = None if held is None else next((i for i in held.items if i["id"] == item_id), None)
            if held is None or item is None:
                return "missing", None
            if question is None and all(item.get(k) == v for k, v in values.items()):
                return "changed", item  # a repeat of the same change writes nothing and no second audit entry
            merged: Item = {**item, **values}
            items = [merged if i["id"] == item_id else i for i in held.items]
            await c.execute(risk_drafts.update().where(_D.tenant_id == tenant_id, _D.id == held.id).values(items=items))
            name = await c.execute(sa.select(_P.name).where(_P.tenant_id == tenant_id, _P.id == held.project_id))
            title = str(name.scalar_one())
            if question is not None:
                await _ask_question(c, tenant_id, team_id, held, question, title=title, actor=actor)
            detail: dict[str, JsonValue] = {"name": title, "draftId": held.id, "itemId": item_id}
            await record(
                c, tenant_id=tenant_id, team_id=team_id, actor=actor, action=action, target_kind="risk_project",
                target_id=held.project_id, request_id=request_id, detail=detail,
            )  # fmt: skip
        return "changed", merged


async def _ask_question(
    c: Any, tenant_id: str, team_id: str, d: DraftRecord, question: dict[str, str], *, title: str, actor: str
) -> None:
    row = (
        await c.execute(
            locked(sa.select(_A.reviews).where(_A.tenant_id == tenant_id, _A.id == d.assessment_id), risk_assessments)
        )
    ).first()
    held: list[dict[str, str]] = list(row[0] or []) if row is not None else []
    reviews = [dict(r) for r in held]
    reviews.append(question)
    await c.execute(
        risk_assessments.update().where(_A.tenant_id == tenant_id, _A.id == d.assessment_id).values(reviews=reviews)
    )
    payload: dict[str, JsonValue] = {
        "reviewId": question["id"], "projectId": d.project_id, "assessmentId": d.assessment_id, "subKind": "question",
        "requester": actor, "title": title,
    }  # fmt: skip
    await add_event(
        c, platform_outbox, tenant_id=tenant_id, team_id=team_id, name=REVIEW_REQUESTED, key=question["id"],
        actor=actor, payload=payload,
    )  # fmt: skip


async def _one(c: Any, tenant_id: str, team_id: str, where: Any, *, lock: bool = False) -> DraftRecord | None:
    query = sa.select(_D.id, _D.project_id, _D.assessment_id, _D["items"], _D.created_by, _D.created_at).where(
        _D.tenant_id == tenant_id, _D.team_id == team_id, where, team_visible(risk_drafts)
    )
    row = (await c.execute(locked(query, risk_drafts) if lock else query)).first()
    if row is None:
        return None
    return DraftRecord(str(row[0]), str(row[1]), str(row[2]), list(row[3] or []), str(row[4]), str(row[5]))
