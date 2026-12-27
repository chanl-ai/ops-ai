"""The fix list's rows (kb_unanswered), each read and written under the caller's team."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal, TypedDict

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from ops_service_kit.ids import new_id
from ops_service_kit.listing import ListParams
from ops_store.listing import ListPage, list_page
from ops_store.rows import one
from ops_store.team_scope import team_visible

from .knowledge import KnowledgeStore, kb_items, kb_unanswered

# A redelivered event is one of the last few counted on its row.
KEPT_EVENTS = 20
# The base's own search and the agent's withheld answer report one asking; the second within this adds nothing.
SAME_ASKING = timedelta(minutes=10)

q = kb_unanswered.c


class StoredQuestion(BaseModel):
    id: str
    team_id: str
    kb_id: str
    question: str
    kind: Literal["unanswered", "reported"]
    status: Literal["open", "solved", "discarded"]
    reasons: list[str] | None
    cited: list[str] | None
    events: list[str] | None
    asked: int
    first_asked_at: datetime
    last_asked_at: datetime
    assignee: str | None
    solved_by: str | None
    solved_at: datetime | None
    fixed_item_id: str | None


class QuestionChanges(TypedDict, total=False):
    assignee: str | None
    status: str
    solved_by: str | None
    solved_at: datetime | None
    fixed_item_id: str | None


COLUMNS = [kb_unanswered.c[n] for n in StoredQuestion.model_fields]


async def record(
    store: KnowledgeStore,
    tenant: str,
    team: str,
    kb_id: str,
    *,
    key: str,
    question: str,
    now: datetime,
    kind: str = "unanswered",
    reason: str | None = None,
    cited: Sequence[str] = (),
    event: str | None = None,
    repeat: bool = True,
) -> None:
    """Counts one asking on the base's row for this question, opening the row again when it was solved. With
    `repeat` false, an asking just counted is left alone."""
    mine = sa.and_(q.tenant_id == tenant, q.kb_id == kb_id, q.key == key, team_visible(kb_unanswered))
    for last in (False, True):
        try:
            async with store.tx() as c, store.attempt(c):
                row = (await c.execute(sa.select(kb_unanswered).where(mine))).mappings().first()
                if row is None:
                    await c.execute(
                        sa.insert(kb_unanswered).values(
                            tenant_id=tenant, team_id=team, id=new_id("unq"), kb_id=kb_id, key=key,
                            question=question, kind=kind, reasons=[reason] if reason else [], cited=list(cited),
                            events=[event] if event else [], asked=1, first_asked_at=now, last_asked_at=now,
                            status="open",
                        )
                    )  # fmt: skip
                    return
                seen = list(row["events"] or [])
                if event and event in seen:
                    return
                asked_at = row["last_asked_at"]
                if asked_at.tzinfo is None:
                    asked_at = asked_at.replace(tzinfo=now.tzinfo)
                if not repeat and now - asked_at < SAME_ASKING:
                    # The same asking seen twice: not counted again, but the event is kept, to say where it came from.
                    if event:
                        await c.execute(
                            sa.update(kb_unanswered).where(mine).values(events=[*seen, event][-KEPT_EVENTS:])
                        )
                    return
                reasons = list(row["reasons"] or [])
                if reason and reason not in reasons:
                    reasons = [*reasons, reason][-KEPT_EVENTS:]
                reopened = (
                    {"status": "open", "solved_by": None, "solved_at": None, "fixed_item_id": None}
                    if row["status"] != "open"
                    else {}
                )
                await c.execute(
                    sa.update(kb_unanswered)
                    .where(mine)
                    .values(
                        asked=q.asked + 1,
                        last_asked_at=now,
                        kind="reported" if "reported" in (kind, row["kind"]) else kind,
                        reasons=reasons,
                        cited=sorted({*(row["cited"] or []), *cited}),
                        events=[*seen, event][-KEPT_EVENTS:] if event else seen,
                        **reopened,
                    )
                )
                return
        except IntegrityError:
            # Another call added the row between the read and the write: read again and count on it.
            if last:
                raise


async def page(store: KnowledgeStore, tenant: str, kb_id: str, params: ListParams) -> ListPage:
    """The base's questions, the latest asked first."""
    query = sa.select(*COLUMNS).where(q.tenant_id == tenant, q.kb_id == kb_id, team_visible(kb_unanswered))
    async with store.tx() as c:
        return await list_page(
            c,
            query,
            params,
            search=[q.question],
            default_sort=q.last_asked_at.desc(),
            filters={"status": q.status, "kind": q.kind, "assignee": q.assignee},
            facets={"status": q.status, "kind": q.kind},
        )


async def titles(store: KnowledgeStore, tenant: str, item_ids: Sequence[str]) -> dict[str, str]:
    """The titles of the documents the page's rows name, in one read."""
    if not item_ids:
        return {}
    i = kb_items.c
    query = sa.select(i.id, i.title).where(i.tenant_id == tenant, i.id.in_(item_ids), team_visible(kb_items))
    async with store.tx() as c:
        return {str(r.id): str(r.title) for r in await c.execute(query)}


async def sources_of(store: KnowledgeStore, tenant: str, item_ids: Sequence[str]) -> dict[str, str]:
    """The source of each cited document, for a report that names the documents alone."""
    i = kb_items.c
    query = sa.select(i.id, i.source_id).where(i.tenant_id == tenant, i.id.in_(item_ids), team_visible(kb_items))
    async with store.tx() as c:
        return {str(r.id): str(r.source_id) for r in await c.execute(query)}


async def one_row(store: KnowledgeStore, tenant: str, row_id: str) -> StoredQuestion | None:
    query = sa.select(*COLUMNS).where(q.tenant_id == tenant, q.id == row_id, team_visible(kb_unanswered))
    async with store.tx() as c:
        return await one(c, query, StoredQuestion)


async def change(store: KnowledgeStore, tenant: str, row_id: str, values: QuestionChanges) -> None:
    mine = sa.and_(q.tenant_id == tenant, q.id == row_id, team_visible(kb_unanswered))
    async with store.tx() as c:
        await c.execute(sa.update(kb_unanswered).where(mine).values(**values))


async def teams_with_expired(store: KnowledgeStore, tenant: str, before: datetime) -> list[str]:
    query = sa.select(q.team_id).where(q.tenant_id == tenant, q.last_asked_at < before).distinct()
    async with store.tx() as c:
        return sorted(str(r.team_id) for r in await c.execute(query))


async def expire(store: KnowledgeStore, tenant: str, before: datetime) -> int:
    old = sa.and_(q.tenant_id == tenant, q.last_asked_at < before, team_visible(kb_unanswered))
    async with store.tx() as c:
        return (await c.execute(sa.delete(kb_unanswered).where(old))).rowcount
