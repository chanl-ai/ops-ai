"""A base's fix list: the questions it could not answer and the answers marked wrong with a reason. Questions and
reasons are masked before they are stored, no asker is kept, and a row expires 90 days after it was last asked."""

# ruff: noqa: N815 - the wire names
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import JsonValue

from ops_pii import mask
from ops_service_kit.errors import NotFound, ValidationFailed
from ops_service_kit.http import In, Out
from ops_service_kit.listing import ListParams
from ops_service_kit.logging import get_logger
from ops_store import isolation
from ops_store.listing import ListPage

from .service import KnowledgeService, Who, settings_of
from .store import questions as rows
from .store.knowledge import BaseRow

log = get_logger(__name__)

# The daily job that drops the rows nobody has asked about for KEPT.
EXPIRE_JOB = "expire_questions"
KEPT = timedelta(days=90)
# The two events agents-service sends; no other service's are taken.
WITHHELD = "knowledge.answer.withheld"
REPORTED = "chat.answer.reported"
EVENTS = (WITHHELD, REPORTED)


class CitedDocument(Out):
    id: str
    title: str


class Question(Out):
    id: str
    kbId: str
    question: str
    kind: Literal["unanswered", "reported"]
    origin: Literal["search", "withheld", "thumbs_down"]
    status: Literal["open", "solved", "discarded"]
    reasons: list[str]
    cited: list[CitedDocument]
    count: int
    firstAsked: datetime
    lastAsked: datetime
    assignee: str | None
    solvedBy: str | None
    solvedAt: datetime | None
    fixed: CitedDocument | None


class QuestionIn(In):
    """What to change on a question: its state, who works it (empty unassigns) or the document that fixed it."""

    status: Literal["open", "solved", "discarded"] | None = None
    assignee: str | None = None
    fixedItemId: str | None = None


def _key(masked: str) -> str:
    """Case, spacing and punctuation folded, so one question asked several ways is one row."""
    folded = " ".join(re.findall(r"\w+", masked.casefold()))
    return hashlib.sha256((folded or masked).encode()).hexdigest()


async def _record(service: KnowledgeService, tenant: str, base: BaseRow, question: str, **how: Any) -> None:
    masked = mask(question.strip())[:2000]
    if masked and settings_of(base)["sync"]["keepUnansweredQuestions"]:
        await rows.record(
            service.store, tenant, str(base.team_id), base.id,
            key=_key(masked), question=masked, now=datetime.now(UTC), **how,
        )  # fmt: skip


async def unanswered(service: KnowledgeService, tenant: str, bases: Sequence[BaseRow], question: str) -> None:
    """A search found nothing: listed on each base searched. A failure is logged and the search still answers."""
    for base in bases:
        try:
            await _record(service, tenant, base, question)
        except Exception as error:
            log.warning("kb.question_not_recorded", error=type(error).__name__)


def _listed(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


async def receive(service: KnowledgeService, who: Who, name: str, key: str, payload: Mapping[str, JsonValue]) -> int:
    """One of agents-service's two events, for bases of the team its token names; the number of bases written. A base
    of another team, or one that is gone, is left alone."""
    question = str(payload.get("question") or "")
    cited: dict[str, list[str]] = {}
    if name == REPORTED:
        entries = [one for one in _listed(payload.get("cited")) if isinstance(one, dict)]
        unplaced = [str(one.get("itemId")) for one in entries if not one.get("kbId")]
        found = await rows.sources_of(service.store, who.tenant_id, unplaced) if unplaced else {}
        # Each base's sources, as a search of it reads them.
        joined = (await service._joined(who.tenant_id))[0] if found else {}  # pyright: ignore[reportPrivateUsage]
        for one in entries:
            item = str(one.get("itemId"))
            holding = [kb for kb, sources in joined.items() if found.get(item) in sources]
            for kb_id in [str(one["kbId"])] if one.get("kbId") else holding:
                cited.setdefault(kb_id, []).append(item)
        named = list(cited)
    else:
        named = [str(k) for k in _listed(payload.get("kbIds"))]
    mine = [b for b in await service.store.bases(who.tenant_id) if b.id in named and b.team_id == who.team_id]
    if ignored := sorted(set(named) - {b.id for b in mine}):
        # Never refused: the sender would deliver a refusal again until it gave up, and nothing here would change.
        log.warning("kb.question_event_ignored", event_name=name, bases=ignored)
    for base in mine:
        if name == REPORTED:
            reason = mask(str(payload.get("reason") or "").strip())[:500]
            await _record(
                service, who.tenant_id, base, question,
                kind="reported", reason=reason or None, cited=cited[base.id], event=key,
            )  # fmt: skip
        else:
            await _record(service, who.tenant_id, base, question, event=key, repeat=False)
    return len(mine)


async def _own_base(service: KnowledgeService, who: Who, kb_id: str) -> None:
    """The questions are what a team's people asked, so they are read by those who may work the list: `knowledge.edit`
    in the base's team."""
    base = next((b for b in await service.readable_bases(who) if b.id == kb_id), None)
    if base is None or base.team_id != who.team_id:
        raise NotFound(f"No knowledge base with id {kb_id}.")
    service._may_change(who, base.team_id, "these questions")  # pyright: ignore[reportPrivateUsage]


async def _views(service: KnowledgeService, tenant: str, found: Sequence[rows.StoredQuestion]) -> list[Question]:
    named: set[str] = {str(i) for r in found for i in [*(r.cited or []), r.fixed_item_id] if i}
    titles = await rows.titles(service.store, tenant, sorted(named))

    def document(item_id: str | None) -> CitedDocument | None:
        return CitedDocument(id=item_id, title=titles[item_id]) if item_id in titles else None

    return [
        Question(
            id=r.id,
            kbId=r.kb_id,
            question=r.question,
            kind=r.kind,
            origin="thumbs_down" if r.kind == "reported" else "withheld" if r.events else "search",
            status=r.status,
            reasons=r.reasons or [],
            cited=[d for i in r.cited or [] if (d := document(i))],
            count=r.asked,
            firstAsked=r.first_asked_at,
            lastAsked=r.last_asked_at,
            assignee=r.assignee,
            solvedBy=r.solved_by,
            solvedAt=r.solved_at,
            fixed=document(r.fixed_item_id),
        )
        for r in found
    ]


async def listed(service: KnowledgeService, who: Who, kb_id: str, params: ListParams) -> ListPage:
    async with isolation.request_transaction():
        await _own_base(service, who, kb_id)
        page = await rows.page(service.store, who.tenant_id, kb_id, params)
        views = await _views(service, who.tenant_id, [rows.StoredQuestion.model_validate(r) for r in page["data"]])
    page["data"] = [v.model_dump(mode="json") for v in views]
    return page


async def change(service: KnowledgeService, who: Who, row_id: str, body: QuestionIn) -> Question:
    row = await rows.one_row(service.store, who.tenant_id, row_id)
    if row is None or row.team_id != who.team_id:
        raise NotFound(f"No question with id {row_id}.")
    service._may_change(who, row.team_id, "these questions")  # pyright: ignore[reportPrivateUsage]
    values: rows.QuestionChanges = {}
    if body.assignee is not None:
        values["assignee"] = body.assignee.strip() or None
    if body.status is not None:
        solved = body.status == "solved"
        values |= {
            "status": body.status,
            "solved_by": who.email if solved else None,
            "solved_at": datetime.now(UTC) if solved else None,
            "fixed_item_id": body.fixedItemId if solved else None,
        }
    if body.fixedItemId and not await rows.titles(service.store, who.tenant_id, [body.fixedItemId]):
        raise ValidationFailed("That document is not one of this team's.", code="unknown_item")
    if values:
        await rows.change(service.store, who.tenant_id, row_id, values)
    changed = await rows.one_row(service.store, who.tenant_id, row_id)
    [view] = await _views(service, who.tenant_id, [changed or row])
    return view
