"""The owner list: retiring and restoring a document, one action on many, and the list as a file.

Kept beside the service rather than in it; each step runs through the service's own item checks.
"""

# The service's item checks and views are what a single route uses; a second copy here would drift from them.
# pyright: reportPrivateUsage=false

from __future__ import annotations

import csv
import io
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, NotRequired, TypedDict

from ops_service_kit import narrow
from ops_service_kit.errors import ApiError, Conflict, ValidationFailed
from ops_service_kit.http import JsonValue
from ops_service_kit.listing import ListParams
from ops_service_kit.settings import Settings
from ops_store import isolation

from .people import FORMER_MEMBER
from .store.document_list import owners_of
from .store.knowledge import ItemChanges, ItemRow, KnowledgeStore

if TYPE_CHECKING:
    from .service import ItemParts, ItemView, KnowledgeService, Who

_COLUMNS = (
    ("Title", "title"),
    ("Type", "docType"),
    ("Origin", "feed"),
    ("Source", "sourceName"),
    ("Status", "state"),
    ("Owner", "ownerName"),
    ("Chunks", "chunkCount"),
    ("Freshness", "freshness"),
    ("Collection", "collection"),
    ("Last refreshed", "modifiedAt"),
    ("Review due", "reviewDue"),
)


class BulkLine(TypedDict):
    id: str
    title: str | None
    ok: bool
    code: NotRequired[str]
    message: NotRequired[str]


class Bulk(TypedDict):
    results: list[BulkLine]
    done: int
    skipped: int


def leaves_out_outdated(settings: dict[str, JsonValue] | None) -> bool:
    """Whether a base's search leaves outdated documents out: it does unless the base turned that off."""
    return narrow.an_object((settings or {}).get("sync") or {}, "sync").get("leaveOutOutdated") is not False


def retired_parts(i: ItemRow) -> ItemParts:
    if i.retired_at is None:
        return {}
    return {"retiredAt": i.retired_at.isoformat(), "retiredBy": i.retired_by or ""}


async def view_parts(svc: KnowledgeService, who: Who, i: ItemRow) -> ItemParts:
    """What one document's view adds: who retired it, by name."""
    parts = await outdated_use(svc.store, who.tenant_id, i)
    if i.retired_at is not None and i.retired_by:
        named = await svc._owner_names(who, {i.retired_by})
        parts["retiredByName"] = named.get(i.retired_by, i.retired_by)
    return parts


async def outdated_use(store: KnowledgeStore, tenant: str, i: ItemRow) -> ItemParts:
    """For an outdated document, whether a base reading it still uses outdated documents."""
    if i.outdated_at is None:
        return {}
    linked = await store.links(tenant)
    bases = await store.bases(tenant)
    reading = {kb_id for kb_id, source_id in linked if source_id == i.source_id}
    return {"outdatedStillUsed": any(not leaves_out_outdated(b.settings) for b in bases if b.id in reading)}


async def former_owners(svc: KnowledgeService, who: Who, kb_id: str) -> set[str]:
    """The owners of the base's documents the workspace no longer knows. Asked before the list's transaction, since
    platform-service answers."""
    by_kb, _ = await svc._joined(who.tenant_id)
    owners = await owners_of(svc.store, who.tenant_id, by_kb.get(kb_id, []))
    named = await svc._owner_names(who, owners)
    return {owner for owner, name in named.items() if name == FORMER_MEMBER}


async def retire(svc: KnowledgeService, who: Who, item_id: str, *, reason: str = "") -> ItemView:
    """Takes a document and its attachments out of search, answers and the default list, under the source's lease so
    no sync is reading it meanwhile."""
    i, s = await svc._changeable_item(who, item_id)
    if i.retired_at is not None:
        raise Conflict("It is already retired.", code="already_retired")
    lease = await svc.take_lease(who.tenant_id, i.source_id)
    if lease is None:
        raise Conflict(f"{s.name} is syncing or rebuilding now; wait for that run to end.", code="sync_running")
    try:
        values: ItemChanges = {"retired_at": datetime.now(UTC), "retired_by": who.email, "retired_reason": reason}
        # One change: the mark, the attachments retired with it and the copies it frees are saved together or not at
        # all, so no text is left with its document retired and its copy still out of search.
        async with isolation.request_transaction():
            await svc.store.update_item(who.tenant_id, str(i.id), values)
            # One already retired on its own keeps its own retirement, so restoring this document leaves it retired.
            children = await _attachments(svc, who, i, values, lambda child: child.retired_at is None)
            # A retired document is never the copy kept: what was left out for it, or for an attachment retired
            # with it, answers again.
            noted, to_rebuild = await svc.free_copies(who, i)
            if noted:
                values = {**values, "warning": None}
                await svc.store.update_item(who.tenant_id, str(i.id), values)
            for child in children:
                was_kept, more = await svc.free_copies(who, child)
                to_rebuild += more
                if was_kept:
                    await svc.store.update_item(who.tenant_id, str(child.id), {"warning": None})
        # Queued after the change is saved. A rebuild that is not queued here is started by the schedule, which
        # finds the copies by their mark.
        for source_id in dict.fromkeys(to_rebuild):
            await svc.start_rebuild(who, await svc._source_row(who, source_id), reread=False)
        return await svc._changed_item(who, i, s, values)
    finally:
        await lease.release()


async def restore(svc: KnowledgeService, who: Who, item_id: str) -> ItemView:
    i, s = await svc._changeable_item(who, item_id)
    values: ItemChanges = {"retired_at": None, "retired_by": None, "retired_reason": None}
    # Those retired with it carry its own retirement time.
    await _attachments(svc, who, i, values, lambda child: child.retired_at == i.retired_at)
    return await svc._changed_item(who, i, s, values)


async def _attachments(
    svc: KnowledgeService, who: Who, i: ItemRow, values: ItemChanges, which: Callable[[ItemRow], bool]
) -> list[ItemRow]:
    """Saves `values` on the document's attachments that `which` picks, and answers them as they were."""
    changed: list[ItemRow] = []
    for child in await svc.store.items(who.tenant_id, source_ids=[i.source_id]):
        if child.parent_id == i.id and which(child):
            await svc.store.update_item(who.tenant_id, str(child.id), values)
            changed.append(child)
    return changed


async def bulk(
    svc: KnowledgeService,
    who: Who,
    ids: list[str],
    action: str,
    *,
    until: date | None,
    owner: str | None,
    review_due: date | None,
) -> Bulk:
    """Each id checked and changed as its single route would; one refused is reported and the rest go on. Refused
    whole, before any change, when the caller may not edit knowledge or names more than the install allows."""
    svc._may_change(who, who.team_id, "these documents")
    most = Settings().kb_bulk_max
    if len(ids) > most:
        raise ValidationFailed(f"Choose up to {most} documents at a time.", code="too_many_documents")
    # One step per action, each the single route's own.
    steps: dict[str, Callable[[str], Awaitable[ItemView]]] = {
        "verify": lambda item: svc.verify_item(who, item, verified=True, until=until),
        "owner": lambda item: svc.set_item_owner(who, item, owner or ""),
        "review": lambda item: svc.set_review_by(who, item, review_due),
        "retire": lambda item: retire(svc, who, item),
        "restore": lambda item: restore(svc, who, item),
    }
    results: list[BulkLine] = []
    for item_id in dict.fromkeys(ids):
        try:
            view = await steps[action](item_id)
        except ApiError as e:
            results.append(
                {
                    "id": item_id,
                    "title": await _title(svc, who, item_id),
                    "ok": False,
                    "code": e.code,
                    "message": e.message,
                }
            )
        else:
            results.append({"id": item_id, "title": view["title"], "ok": True})
    done = sum(1 for r in results if r["ok"])
    return {"results": results, "done": done, "skipped": len(results) - done}


async def _title(svc: KnowledgeService, who: Who, item_id: str) -> str | None:
    """A refused document's title, only for one the caller may read: another team's is never named."""
    found = await svc.store.items(who.tenant_id, item_id=item_id)
    if not found:
        return None
    s = await svc._source_row(who, found[0].source_id)
    return str(found[0].title) if who.reads(s.team_id) else None


def cell(value: object) -> str:
    """A spreadsheet runs a cell that starts like a formula, so such a cell starts with a quote mark."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


async def export_csv(svc: KnowledgeService, who: Who, kb_id: str, q: ListParams) -> str:
    """Every row the filters keep, not one page of them."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([name for name, _ in _COLUMNS])
    page = 1
    while True:
        found = await svc.documents(who, kb_id, q.model_copy(update={"page": page, "page_size": 100}))
        for row in found["data"]:
            writer.writerow([cell(row.get(key)) for _, key in _COLUMNS])
        if page >= found["pagination"]["totalPages"]:
            return out.getvalue()
        page += 1
