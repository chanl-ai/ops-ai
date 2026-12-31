"""A knowledge base's Documents table (GET /v1/knowledge-bases/{kb_id}/documents) chosen, counted and paged in SQL.

A document is an item of a source the base reads. Its type, collection and sensitivity are columns of the item and its
source; its shown status is a CASE of the stored one; its freshness and tags are the source's, given by the service
(freshness is worked out from the source's schedule) and read here as (source id, value) pairs, so every filter and
facet is a statement whatever the number of documents. The page's items are then shaped by the service.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal

import sqlalchemy as sa

from ops_service_kit.listing import ListParams
from ops_store.listing import ListPage, Several, list_page
from ops_store.team_scope import team_visible

from .knowledge import (
    ITEM_COLUMNS,
    ITEM_SORTS,
    SHOWN_ITEM_STATUS,
    ItemRow,
    KnowledgeStore,
    kb_base_sources,
    kb_item_flags,
    kb_items,
    kb_sources,
    kb_usage_since,
)

WORD_MIMES = {
    "application/msword",
    "application/vnd.ms-word.document.macroEnabled.12",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
SHEET_MIMES = {
    "text/csv",
    "application/vnd.ms-excel",
    "application/vnd.ms-excel.sheet.macroEnabled.12",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
SLIDE_MIMES = {
    "application/vnd.ms-powerpoint",
    "application/vnd.ms-powerpoint.presentation.macroEnabled.12",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


# The kinds of source a person adds by hand: nothing outside changes them, so a document of theirs changes only when
# it is added again. Every other kind (a website, an app, a push) keeps feeding its documents.
UPLOADED_TYPES = ("file", "text")


def feed_of(source_type: str) -> Literal["uploaded", "synced"]:
    """How a source's documents are kept current. `feed_sql` is the same rule in SQL."""
    return "uploaded" if source_type in UPLOADED_TYPES else "synced"


def feed_sql() -> sa.ColumnElement[str]:
    return sa.case((kb_sources.c.type.in_(UPLOADED_TYPES), "uploaded"), else_="synced")


def doc_type(mime: str, source_type: str, has_url: bool) -> str:
    """What a document is, as the Documents table's Type names it: written in the console, from an app, a web page (a
    pushed page with its address counts), or by its file type. `doc_type_sql` is the same rule in SQL."""
    if source_type == "text":
        return "typed"
    if source_type == "tool":
        return "app"
    if mime == "text/html" or source_type == "web" or has_url:
        return "web"
    if mime == "application/pdf":
        return "pdf"
    if mime in WORD_MIMES:
        return "word"
    if mime in SHEET_MIMES:
        return "spreadsheet"
    if mime in SLIDE_MIMES:
        return "slides"
    if mime.startswith("text/"):
        return "text"
    return "other"


def doc_type_sql() -> sa.ColumnElement[str]:
    i, s = kb_items.c, kb_sources.c
    has_url = sa.and_(i.url.is_not(None), i.url != "")
    return sa.case(
        (s.type == "text", "typed"),
        (s.type == "tool", "app"),
        (sa.or_(i.mime == "text/html", s.type == "web", has_url), "web"),
        (i.mime == "application/pdf", "pdf"),
        (i.mime.in_(sorted(WORD_MIMES)), "word"),
        (i.mime.in_(sorted(SHEET_MIMES)), "spreadsheet"),
        (i.mime.in_(sorted(SLIDE_MIMES)), "slides"),
        (i.mime.like("text/%"), "text"),
        else_="other",
    )


# Every state a document shows but `retired`: the list's default, so a retired one is asked for by name.
UNUSED_AFTER_DAYS = 90
LIVE_STATES = ("outdated", "check_requested", "verification_expired", "stale", "verified", "unverified")


def _flag(on: sa.ColumnElement[bool]) -> sa.ColumnElement[str]:
    return sa.case((on, "true"), else_="false")


def _unused(tenant: str, today: date) -> sa.ColumnElement[bool]:
    """Not returned by a search in 90 days: said only once the team has been counted that long, and the document
    has been there that long."""
    i, u = kb_items.c, kb_usage_since.c
    cut = datetime.combine(today, time.min, UTC) - timedelta(days=UNUSED_AFTER_DAYS)
    counted = sa.exists().where(
        u.tenant_id == tenant, u.team_id == i.team_id, u.started_at <= cut, team_visible(kb_usage_since)
    )
    return sa.and_(counted, i.created_at <= cut, sa.or_(i.last_used_at.is_(None), i.last_used_at <= cut))


def owner_columns(
    tenant: str,
    today: date,
    me: str,
    freshness: Mapping[str, str],
    gone: Collection[str],
) -> dict[str, sa.ColumnElement[str]]:
    """What the clean-up list filters and counts by, worked out per document as `service._item` shows it."""
    i, f = kb_items.c, kb_item_flags.c
    flagged = sa.exists().where(
        f.tenant_id == tenant, f.item_id == i.id, f.status == "open", team_visible(kb_item_flags)
    )
    overdue = sa.and_(i.review_by.is_not(None), i.review_by < today)
    behind = i.source_id.in_(sorted(s for s, v in freshness.items() if v == "stale"))
    unscheduled = sorted(s for s, v in freshness.items() if v == "no_schedule")
    state = sa.case(
        (i.retired_at.is_not(None), "retired"),
        (i.outdated_at.is_not(None), "outdated"),
        (flagged, "check_requested"),
        (sa.and_(overdue, i.verified), "verification_expired"),
        (sa.or_(overdue, behind), "stale"),
        (i.verified == sa.true(), "verified"),
        else_="unverified",
    )
    return {
        "state": state,
        "owner": i.owner,
        "empty": _flag(sa.and_(i.status == "indexed", i.chunk_count == 0)),
        "unowned": _flag(i.owner.in_(sorted(gone))),
        "needsCheck": _flag(sa.and_(i.owner == me, sa.or_(flagged, overdue))),
        "unused": _flag(_unused(tenant, today)),
        "freshness": sa.case(
            (sa.or_(overdue, behind), "stale"), (i.source_id.in_(unscheduled), "no_schedule"), else_="fresh"
        ),
        "staleReason": sa.case((overdue, "review_overdue"), (behind, "sync_overdue")),
    }


async def owners_of(store: KnowledgeStore, tenant: str, source_ids: Sequence[str]) -> list[str]:
    """Each owner the documents of these sources name, once."""
    i = kb_items.c
    q = sa.select(i.owner).where(i.tenant_id == tenant, i.source_id.in_(source_ids), team_visible(kb_items)).distinct()
    async with store.tx() as conn:
        return [str(o) for o in (await conn.execute(q)).scalars()]


def _pairs(name: str, pairs: Sequence[tuple[str, str]]) -> sa.Select[*tuple[Any, ...]]:
    """(source id, value) pairs as a select; none at all is a select of no rows, as VALUES needs one row."""
    if not pairs:
        return sa.select(kb_sources.c.id, kb_sources.c.type).where(sa.false(), team_visible(kb_sources))
    values = sa.values(sa.column("source_id", sa.String), sa.column("value", sa.String), name=name).data(list(pairs))
    return sa.select(values.c.source_id, values.c.value)


async def document_page(
    store: KnowledgeStore,
    tenant: str,
    kb_id: str,
    params: ListParams,
    *,
    freshness: Mapping[str, str],
    tags: Mapping[str, Sequence[str]],
    me: str = "",
    today: date | None = None,
    gone: Collection[str] = (),
) -> tuple[ListPage, list[ItemRow]]:
    """One page of the base's documents, oldest first and then by id, searched by title or path. Each filter keeps
    rows matching any of its values, and each facet counts its values over the rows the other filters keep. The
    base's links, its sources and the items each carry the tenant and the acting team."""
    i, s, link = kb_items.c, kb_sources.c, kb_base_sources.c
    linked = sa.select(link.source_id).where(
        link.tenant_id == tenant, link.kb_id == kb_id, team_visible(kb_base_sources)
    )
    query = (
        sa.select(*ITEM_COLUMNS)
        .select_from(kb_items.join(kb_sources, sa.and_(s.tenant_id == i.tenant_id, s.id == i.source_id)))
        .where(i.tenant_id == tenant, i.source_id.in_(linked), team_visible(kb_items), team_visible(kb_sources))
    )
    source = sa.select(s.id, s.collection).where(s.tenant_id == tenant, team_visible(kb_sources))
    shown = SHOWN_ITEM_STATUS
    kind = doc_type_sql()
    feed = feed_sql()
    own = owner_columns(tenant, today or datetime.now(UTC).date(), me, freshness, gone)
    if "state" not in params.filters:
        params = params.model_copy(update={"filters": {**params.filters, "state": list(LIVE_STATES)}})
    async with store.tx() as conn:
        page = await list_page(
            conn,
            query,
            params,
            search=[i.title, i.path],
            sortable=ITEM_SORTS,
            default_sort=i.created_at.asc(),
            filters={"feed": feed, "sourceId": i.source_id, "status": shown, "docType": kind, **own},
            facets={"feed": feed, "sourceId": i.source_id, "status": shown, "docType": kind, **own},
            facets_together=True,
            several={
                "collection": Several(i.source_id, source),
                "sensitivity": Several(i.source_id, source.with_only_columns(s.id, s.sensitivity)),
                "tags": Several(
                    i.source_id, _pairs("tags", sorted({(sid, t) for sid, ts in tags.items() for t in ts}))
                ),
            },
        )
    return page, [ItemRow.model_validate(row) for row in page["data"]]
