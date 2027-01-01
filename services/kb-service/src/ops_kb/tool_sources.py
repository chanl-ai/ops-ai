"""Knowledge read through a connection's tools.

A "tool" source names a plugin's knowledge source: its list tool and its get tool, called through tools-service's
gateway like any agent's call. kb-service holds no token and loads no plugin code: tools-service signs each call with
the team's sign-in and sends it through the egress policy, and every page and fetch is in the call log. A sync lists
the changed items page by page from the last watermark, saving the first page not taken in yet, fetches only those whose
marker moved, and decides unchanged or next version by the content's digest. A full listing (the first, then weekly
or as often as the plugin declares) removes items the system no longer lists. At an app's rate limit a job's run
waits as long as the app names and carries on from the saved page, three times at most; a refused sign-in pauses the
source until Test connection passes again. The listing and the paced fetch are `ops_sources`, shared with every
service that reads a source; this module is its knowledge state (the place in the source's config, the held items as
knowledge items) and what a fetched item becomes."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, TypedDict, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter

from ops_ingest.parsers import MAX_FILE_BYTES
from ops_ingest.rules import ItemFacts, Rule, evaluate_rules
from ops_service_kit.errors import ValidationFailed
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import a_list, an_object, as_json, json_object
from ops_sources import (
    AT_ONCE,
    FETCH_TRIES,
    FULL_EVERY,
    MAX_PAGES,
    PASSING,
    TOO_LARGE,
    Answer,
    BrokeOff,
    Declared,
    Fetcher,
    FoundPlace,
    Held,
    Listing,
    Place,
    SourceTools,
    ToolReader,
    access_list,
    broke_off,
    larger_than,
    read_changes,
    refusal_of,
    source_values,
    too_large_said,
)
from ops_store import documents

from . import stages
from .ai import spent_on
from .files import FileNotScanned, Stored
from .origin import Origin, source_team
from .schemas import PreviewPage, Scope, ScopesPage, SourcePreview, SourceSuggestion
from .settled import parse_error
from .store.knowledge import (
    ItemChanges,
    ItemFetched,
    ItemRow,
    RunDocument,
    RunDocuments,
    RunError,
    RunStatus,
    RunWrite,
    SourceRow,
    next_run_id,
)

if TYPE_CHECKING:
    from .service import KnowledgeService, Lease, Who

# The listing, its pacing and gone-twice live in ops_sources; kb-service reads them through its knowledge state.
# MAX_PAGES and FULL_EVERY are named here and read at each sync, so a test can shorten them for this service.
__all__ = ["FULL_EVERY", "MAX_PAGES", "Answer", "Declared", "ToolReader", "refusal_of", "source_values"]


# How many of the documents a sync changed its run names; the total is kept beside them.
RUN_DOCUMENTS = 200


# The error class of an item whose file files-service would not keep.
SNAPSHOT = "snapshot"


@dataclass
class Tries:
    """What a job's run has indexed and removed: `indexed` and `deleted` by its earlier tries, `new`, `read` and
    `removed` by this one. Held in memory and kept on the run only when a try fails, so a killed process loses that
    try's and the next one counts its items as unchanged."""

    indexed: set[str] = field(default_factory=set[str])
    deleted: int = 0
    new: set[str] = field(default_factory=set[str])
    read: set[str] = field(default_factory=set[str])
    removed: int = 0
    # What a full sync has fetched and settled over all its tries, so a try after a wait does not ask for it again.
    fetched: set[str] = field(default_factory=set[str])
    # Each document the run changed, by its id, over all its tries.
    changed: dict[str, RunDocument] = field(default_factory=dict[str, RunDocument])

    def took(self, item_id: str, title: str, *, new: bool) -> None:
        """A document read by this run. One it added and read again in a later try stays added."""
        before = self.changed.get(item_id)
        added = new or (before is not None and before["change"] == "added")
        self.changed[item_id] = {"itemId": item_id, "title": title, "change": "added" if added else "updated"}

    def dropped(self, gone: Iterable[ItemRow]) -> None:
        for i in gone:
            self.changed[i.id] = {"itemId": i.id, "title": i.title, "change": "removed"}

    def documents(self) -> RunDocuments:
        rows = list(self.changed.values())
        return {"total": len(rows), "rows": rows[:RUN_DOCUMENTS]}

    def count(self, counts: dict[str, int]) -> None:
        """Adds what earlier tries did: what they indexed and this try did not read, it found unchanged."""
        self.removed = counts["deleted"]
        again = len(self.indexed - self.read)
        counts["upserted"] += again
        counts["unchanged"] = max(0, counts["unchanged"] - again)
        counts["deleted"] += self.deleted


# The tries of the run this task syncs; unset outside a job.
TRIES_KEPT: ContextVar[Tries | None] = ContextVar("kb_tries", default=None)


class Host(BaseModel):
    """One host a source's values would have its sync reach, as the account's egress rule answers for it."""

    model_config = ConfigDict(extra="ignore")

    host: str
    state: str
    reason: str | None = None
    runKey: str | None = None  # noqa: N815


HOSTS = TypeAdapter(list[Host])


class SourceConfig(TypedDict, total=False):
    """A tool source's stored `config`: what `source_config` wrote at create, and what each sync keeps between runs
    (where its listing got to, which items it saw and which it tombstoned). Every key is optional, since a source
    made before a key existed lacks it, and each declared type admits the null an older writer may have stored."""

    plugin: str | None
    source: str | None
    title: str | None
    listTool: str | None
    getTool: str | None
    changesTool: str | None
    scopesTool: str | None
    previewTool: str | None
    listsWhole: bool | None
    # Read with int(); a string or float an older writer stored still reads.
    fetchAtOnce: int | float | str | None
    # The days between two complete listings, as the plugin declared them when the source was made or first synced
    # after the plugin said; without it the listing is complete every FULL_EVERY.
    completeListDays: int | None
    site: bool | None
    getTakesTag: bool | None
    connectionId: str | None
    schedule: Json | None
    values: Json | None
    waitingHosts: JsonList | None
    # `needs_reconnect` while the connection refuses its sign-in; a bool from older writers.
    paused: bool | str | None
    lastFullAt: str | None
    watermark: JsonValue
    cursor: JsonValue
    changesCursor: JsonValue
    seenSoFar: list[str] | None
    # The saved page is of a full sync's listing: what it still names is fetched whatever its marker and tag say.
    listsAnew: bool | None
    tombstones: JsonValue
    # Items whose fetch failed, by id: the version each failed on and the runs in a row that tried it.
    failedFetches: JsonValue
    # The rules the source's items were last judged by, one line each (`_judged_by`); left out when it had none.
    rulesRead: list[str] | None
    repeats: JsonValue
    # When the table rows default was settled on the source, made under it or moved to it, or moved off it
    # (service.TABLE_ROWS_MOVED, TABLE_ROWS_REVERTED); a sync saves the config whole from the row it reads under its
    # lease (`sync_tool`), as the schedule saves them under the same lease, so it keeps them.
    tableRowsMoved: str | None
    tableRowsReverted: str | None


# Read with the source row's `config`; a key holding another type fails the read (`StoredShapeError`).
SOURCE_CONFIG = documents.stored(SourceConfig)


def waiting_in(cfg: dict[str, JsonValue]) -> list[str]:
    """The hosts a source's config says wait on an admin's approval."""
    waiting = cfg.get("waitingHosts")
    return [str(w.get("host")) for w in waiting if isinstance(w, dict)] if isinstance(waiting, list) else []


class _PreviewRow(BaseModel):
    id: JsonValue = None
    outcome: str | None = None
    will_fetch: JsonValue = None
    size: JsonValue = None


class _PreviewOut(BaseModel):
    found: int | None = None
    will_fetch: int | None = None
    pages: list[_PreviewRow] = []
    capped: JsonValue = None
    suggestion: SourceSuggestion | None = None


def preview_of(output: JsonValue, most: int) -> SourcePreview:
    """What a plugin's preview tool answered, as the page the console shows. A row whose `size` is over `most`
    bytes, the limit of whoever will read it, is shown as refused, as it will be."""
    out = _PreviewOut.model_validate(output or {})
    pages: list[PreviewPage] = []
    refused = 0
    for p in out.pages:
        over = isinstance(p.size, int) and p.size > most and bool(p.will_fetch)
        refused += over
        outcome = larger_than(most) if over else p.outcome or ""
        pages.append(PreviewPage(id=str(p.id), outcome=outcome, will_fetch=bool(p.will_fetch) and not over))
    return SourcePreview(
        found=out.found or len(pages),
        will_fetch=out.will_fetch - refused if out.will_fetch else sum(p.will_fetch for p in pages),
        pages=pages,
        capped=bool(out.capped),
        suggestion=out.suggestion,
    )


def scopes_of(places: list[FoundPlace], following: str | None) -> ScopesPage:
    """The places a source's picker found, as the page the console shows."""
    scopes = [Scope(id=p.id, title=p.title, kind=p.kind, parent=p.parent, detail=p.detail) for p in places]
    return ScopesPage(scopes=scopes, next_cursor=following)


async def declared_sources(reader: ToolReader, tenant_id: str, team_id: str) -> list[Declared]:
    """Every knowledge source the team's apps declare."""
    return [Declared.model_validate(d) for d in await reader.declared(tenant_id, team_id)]


async def declared_source(reader: ToolReader | None, who: Who, plugin: str, name: str) -> Declared:
    """The plugin's knowledge source as tools-service declares it for the team: refused unless the plugin is on,
    names the source, and its connection signs in with the team's account, since a sync has no person behind it."""
    if reader is None:
        raise ValidationFailed(
            "This service reads no tools, so a tool source cannot be made.", code="tools_unavailable"
        )
    team = str(who.team_id or "")
    found = next(
        (d for d in await declared_sources(reader, who.tenant_id, team) if d.plugin == plugin and d.source == name),
        None,
    )
    if found is None:
        raise ValidationFailed(
            f"{plugin or 'That plugin'} offers no source {name or '?'} to this team; turn it on first."
        )
    if (refusal := refusal_of(found)) is not None:
        raise ValidationFailed(refusal[1], code=refusal[0])
    return found


async def source_config(reader: ToolReader | None, who: Who, wanted: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A new tool source's config, from what tools-service declares for the team: refused unless the plugin is on,
    names the source, and its connection signs in with the team's account, since a sync has no person behind it.
    `wanted` names the plugin, its source and the source's own values."""
    plugin, name = str(wanted.get("plugin") or ""), str(wanted.get("source") or "")
    found = await declared_source(reader, who, plugin, name)
    cfg: dict[str, JsonValue] = {
        "plugin": plugin,
        "source": name,
        # The plugin's name for this kind of source, which the source shows as its kind.
        "title": found.title,
        "listTool": found.listTool,
        "getTool": found.getTool,
        "changesTool": found.changesTool,
        "scopesTool": found.scopesTool,
        "previewTool": found.previewTool,
        "listsWhole": found.listsWhole,
        "fetchAtOnce": found.fetchAtOnce or AT_ONCE,
        "completeListDays": found.completeListDays,
        # Its items are a website's pages, so it starts with a website's cleaning and splitting.
        "site": found.site,
        "getTakesTag": found.getTakesTag,
        "connectionId": found.connectionId,
        "schedule": found.schedule or {"kind": "manual"},
        # What this source is set up with (start addresses, sites, spaces), checked against what the plugin declares
        # and sent to each of its tools as `source`.
        "values": source_values(found, wanted.get("values")),
    }
    return {**cfg, "waitingHosts": await waiting_hosts(cast(ToolReader, reader), who, cfg)}


async def waiting_hosts(reader: ToolReader, who: Who, cfg: dict[str, JsonValue]) -> list[JsonValue]:
    """The source's hosts an admin has yet to approve, each with the Security task it waits on: a sync reaches a
    source's own site only once the account lists its host, under the same rule as every new outside address. A host
    the account refuses refuses the source."""
    answers = HOSTS.validate_python(
        await reader.source_hosts(who.tenant_id, str(who.team_id or ""), cfg, credentials=who.credentials)
    )
    refused = [h for h in answers if h.state == "refused"]
    if refused:
        raise ValidationFailed(
            refused[0].reason or f"{refused[0].host} is not an allowed address.", code="egress_host_refused"
        )
    return [{"host": h.host, "runKey": h.runKey} for h in answers if h.state == "waiting"]


def _as_given(value: JsonValue) -> str | None:
    """A plugin's title or address stored as the plugin sent it, as it always was: a plugin declares both as text, and
    one that sends another kind has it kept, not dropped or rewritten."""
    return cast(str | None, value)


def _content(item: Json) -> bytes:
    content = str(item.get("content") or "")
    return base64.b64decode(content) if item.get("encoding") == "base64" else content.encode()


def _filename(item: Json) -> str:
    """The name the parser reads the type from: the title with the extension its mime gives."""
    ext = {"text/html": ".html", "text/plain": ".txt", "text/markdown": ".md", "application/pdf": ".pdf"}
    title = str(item.get("title") or item.get("id") or "item")
    suffix = ext.get(str(item.get("mime") or ""), "")
    return title if title.endswith(suffix) else f"{title}{suffix}"


def _place(cfg: SourceConfig) -> Place:
    """Where the source's listing got to, as its config holds it."""
    return Place(
        cursor=cfg.get("cursor"),
        watermark=cfg.get("watermark"),
        changes_cursor=cfg.get("changesCursor"),
        last_full_at=cfg.get("lastFullAt"),
        seen_so_far=list(cfg.get("seenSoFar") or []) if "seenSoFar" in cfg else None,
        tombstones=an_object(cfg.setdefault("tombstones", {}), "tombstones"),
        failed_fetches=dict(an_object(cfg.get("failedFetches") or {}, "failedFetches")),
        paused=cfg.get("paused"),
    )


# The config keys that hold a run's place, which only a run writes; the removed addresses beside them are shared with
# the people who remove one or let one back in.
PLACE_KEYS = (
    "cursor", "watermark", "changesCursor", "lastFullAt", "seenSoFar", "listsAnew", "paused", "failedFetches",
    "rulesRead",
)  # fmt: skip


def _keep(cfg: SourceConfig, place: Place) -> None:
    """The place written back into the source's config; a key with nothing to hold is left out, except the cursor,
    which a run that read a page keeps as null once its listing finished."""
    cfg["tombstones"] = place.tombstones
    if place.cursor is not None or "cursor" in cfg:
        cfg["cursor"] = place.cursor
    for key, value in (
        ("watermark", place.watermark),
        ("changesCursor", place.changes_cursor),
        ("lastFullAt", place.last_full_at),
        ("seenSoFar", place.seen_so_far),
        ("paused", place.paused),
        ("failedFetches", place.failed_fetches or None),
    ):
        if value is None:
            cfg.pop(key, None)
        else:
            cfg[key] = value  # pyright: ignore[reportGeneralTypeIssues] - each key's value is its own declared type


def _judged_by(rules: list[Rule], cfg: SourceConfig, place: Place) -> None:
    """Has the run list the source whole when its rules are not the ones it was last judged by: an item an older rule
    kept out is held nowhere, and a listing of changes does not name it. No complete listing counts as done until one
    under these rules is, however many runs it takes."""
    now = sorted(f"{r.kind} {r.field} {r.value.strip()}" for r in rules)
    if now == (cfg.get("rulesRead") or []):
        return
    cfg["rulesRead"] = now
    place.cursor = place.seen_so_far = place.last_full_at = None


def _excluded_by(
    rules: list[Rule],
    cfg: SourceConfig,
    *,
    ref: str,
    title: str,
    url: str | None,
    folder: str | None,
    mime: str,
    size: int,
    updated: str | None,
) -> str | None:
    """The rule that keeps an app's item out, or None. A website's path rule reads the address's path, any other app's
    the folder and name. `updated` is the item's date as its system says it: empty when it gives none, and the item is
    then judged by the other rules. When it is no date (a version tag held from an earlier run), the date is unknown."""
    name = _filename({"id": ref, "title": title, "mime": mime})
    path = urlsplit(url).path if cfg.get("site") and url else "/".join(p for p in (folder, name) if p)
    try:
        modified = datetime.fromisoformat(updated or "")
    except ValueError:
        modified = None
        # An include rule on an unknown date might have let the item in, so then no include rule is judged.
        unknown = updated != "" and any(r.kind == "include" and r.field == "modified_after" for r in rules)
        rules = [r for r in rules if r.field != "modified_after" and not (unknown and r.kind == "include")]
    facts = ItemFacts(
        path=path, title=title, mime=mime, modified=modified or datetime.min.replace(tzinfo=UTC), size=size
    )
    decision = evaluate_rules(rules, facts)
    return None if decision.included else decision.excluded_by


def _too_large(rules: list[Rule], cfg: SourceConfig, skipped: list[Json]) -> list[RunError]:
    """One error for each item the listing refused for its size and no rule leaves out, saying the size when the source
    gave it. The refusal's own words carry the limit."""
    out: list[RunError] = []
    for r in skipped:
        if r.get("skipped_code") not in TOO_LARGE:
            continue
        size, title = r.get("size"), str(r.get("title") or r["id"])
        known = int(size) if isinstance(size, int | float) else 0
        excluded = _excluded_by(
            rules, cfg, ref=str(r["id"]), title=title, url=_as_given(r.get("url")),
            folder=_as_given(r.get("folder")), mime=str(r.get("mime") or ""), size=known,
            updated=str(r.get("updated_at") or ""),
        )  # fmt: skip
        if excluded is not None:
            continue
        message = too_large_said(str(r["skipped"]), known)
        out.append({"itemTitle": title, "phase": "get", "errorClass": "TOO_LARGE", "message": message})
    return out


async def _exclude(
    service: KnowledgeService, who: Who, s: SourceRow, known: dict[str, ItemRow], out: list[ItemRow], *, tries: Tries
) -> int:
    """Takes the items a rule leaves out, and their attachments, out of the source."""
    ids = {i.id for i in out}
    gone = [*out, *(i for i in known.values() if i.parent_id in ids and i.id not in ids)]
    if not gone:
        return 0
    removed = await service.store.remove_items(who.tenant_id, [i.id for i in gone])
    for i in gone:
        known.pop(i.path, None)
    await release_snapshots(service, who, s, gone)
    tries.dropped(gone)
    return removed


async def _complete_every(reader: ToolReader, cfg: SourceConfig, tenant: str, team: str) -> timedelta:
    """How long after a complete listing the next one is due: the days the source's plugin declares, else FULL_EVERY.
    A source made before plugins declared them asks once and keeps the answer, so an app that reports no deletes is
    listed whole daily without the source being made again."""
    if "completeListDays" not in cfg:
        named = next(
            (
                d.completeListDays
                for d in await declared_sources(reader, tenant, team)
                if d.plugin == cfg.get("plugin") and d.source == cfg.get("source")
            ),
            None,
        )
        cfg["completeListDays"] = named
    days = cfg.get("completeListDays")
    return timedelta(days=days) if days else FULL_EVERY


class NotStored(Exception):
    """files-service refused a fetched item's file, so nothing of the item is kept."""


class _KnowledgeState:
    """ops_sources' state port on a knowledge source: the place in the source's config, saved key by key, and the held
    items as the source's knowledge items, read live so an item written earlier in the run answers as written."""

    def __init__(
        self,
        service: KnowledgeService,
        tenant: str,
        source_id: str,
        cfg: SourceConfig,
        known: dict[str, ItemRow],
        *,
        anew: Callable[[str], bool],
        changing: set[str],
    ) -> None:
        self.service, self.tenant, self.source_id, self.cfg, self.known = service, tenant, source_id, cfg, known
        # Whether an item is to be fetched whatever its marker and tag say.
        self.anew = anew
        # The items a change waits on. Each is asked for again when listed, so one whose page went back to the text
        # that answers closes its change.
        self.changing = changing
        # The removed addresses as the run found them, to tell which it adds or drops itself.
        self.found = dict(an_object(cfg.get("tombstones") or {}, "tombstones"))
        # The items the app says are at the version listed, which another version was approved over since.
        self.approved_over: set[str] = set()

    def held(self, item_id: str) -> Held | None:
        i = self.known.get(item_id)
        if i is None:
            return None
        # Without a tag the app sends the item, and one that is not current is fetched though its marker is the same.
        anew = self.anew(item_id)
        return Held(
            marker=i.marker,
            tag=None if anew else i.tag,
            current=i.status == "indexed" and not anew and i.id not in self.changing,
            gone_count=i.gone_count,
            title=i.title,
        )

    async def save(self, place: Place) -> None:
        _keep(self.cfg, place)
        mine = an_object(as_json(self.cfg), "source config")
        found, removed = self.found, dict(place.tombstones)

        def placed(now: Json) -> Json:
            """The config as it is now with this run's place: a setting saved since the run read the source stays,
            and so does an address let back in, since only the addresses the run removed or dropped itself change."""
            out = {k: v for k, v in now.items() if k not in PLACE_KEYS}
            out.update({k: mine[k] for k in PLACE_KEYS if k in mine})
            held = dict(an_object(now.get("tombstones") or {}, "tombstones"))
            for gone in found.keys() - removed.keys():
                held.pop(gone, None)
            held.update({k: v for k, v in removed.items() if k not in found})
            return {**out, "tombstones": held}

        await self.service.store.change_config(self.tenant, self.source_id, placed)
        self.found = removed

    async def mark(self, item_id: str, marker: str) -> None:
        i = self.known[item_id]
        if i.id in self.changing:
            await self.service.store.close_changes(self.tenant, i.id)
        if not await self.service.store.update_item(self.tenant, i.id, {"marker": marker}, version=i.version):
            self.approved_over.add(item_id)

    async def gone(self, item_id: str, count: int) -> None:
        await self.service.store.update_item(self.tenant, self.known[item_id].id, {"gone_count": count})


async def sync_tool_source(
    service: KnowledgeService,
    reader: ToolReader,
    who: Who,
    s: SourceRow,
    lease: Lease,
    *,
    full: bool,
    trigger: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> RunWrite:
    cfg = SOURCE_CONFIG(s.config or {})
    tenant, team, source_id = who.tenant_id, str(s.team_id), str(s.id)
    act = f"kb-sync:{source_id}"
    # Named now, so an item this run leaves reading keeps it and its late outcome is counted on this run.
    run_id = next_run_id()
    place = _place(cfg)
    known = {i.path: i for i in await service.store.items(tenant, source_ids=[source_id])}
    tries = TRIES_KEPT.get() or Tries()

    lists_anew = trigger == "full" or bool(cfg.get("listsAnew"))
    left_anew = {k for k, v in place.failed_fetches.items() if json_object(v).get("anew")}

    def anew(item_id: str) -> bool:
        """A full sync asks for every item once, since an app may change one without moving its date or its tag.
        What one run leaves of it, the next asks for the same way."""
        return (lists_anew or item_id in left_anew) and item_id not in tries.fetched

    def settled(item_id: str) -> None:
        if anew(item_id):
            tries.fetched.add(item_id)

    changing = await service.store.items_with_change(tenant, source_id)
    state = _KnowledgeState(service, tenant, source_id, cfg, known, anew=anew, changing=changing)
    tools = SourceTools.of(cfg)
    counts = {"listed": 0, "unchanged": 0, "upserted": 0, "deleted": 0, "failed": 0, "skipped": 0, "excluded": 0}
    stages.timed(counts)
    rules = service.settings_of(s).rules
    _judged_by(rules, cfg, place)
    first = not known
    # Asked for by a person: a listing that names every item also sets `full`.
    reread = trigger in ("full", "retry")
    taken = 0

    # What an earlier run left, as this one found it, and the items files-service refused in this one with why.
    left_before = dict(place.failed_fetches)
    refused: list[tuple[Json, str]] = []

    def not_stored(r: Json, why: str, errors: list[RunError]) -> None:
        counts["failed"] += 1
        errors.append(
            {"itemTitle": _as_given(r.get("title")), "phase": "store", "errorClass": SNAPSHOT, "message": why}
        )
        refused.append((r, why))

    async def cancelled() -> bool:
        return await service.stops(lease, run_id)

    async def stops() -> bool:
        # Asked to stop, the run still keeps the item in hand, then takes no other. Without its lease, none.
        nonlocal taken
        taken += 1
        return await lease.gone() or (taken > 1 and await cancelled())

    async def take(found: Listing, r: Json) -> bool:
        """Keeps an item the listing already read (a crawl following links), which is not fetched again."""
        if await stops():
            return False
        found_errors = cast(list[RunError], found.errors)
        try:
            await _put(
                service,
                who,
                s,
                known,
                r,
                marker=str(r["marker"]),
                updated=str(r.get("updated_at") or ""),
                parent=None,
                counts=counts,
                errors=found_errors,
                run_id=run_id,
                log=found.log,
                tries=tries,
                reread=reread,
            )
        except NotStored as e:
            not_stored(r, str(e), found_errors)
            return True
        settled(str(r["id"]))
        return True

    # A full sync lists from the first page, but a try after a wait goes on from the page the last one stopped at when
    # what was named before it is known, since the listing can still end whole.
    goes_on = bool(tries.fetched) and place.seen_so_far is not None
    if lists_anew:
        # Saved with the first page listed, so the sync after a run that dies does not trust what this one doubted.
        cfg["listsAnew"] = True
    listing = await read_changes(
        reader,
        state,
        place,
        tools,
        tenant=tenant,
        team=team,
        values=cfg.get("values"),
        connection_id=cfg.get("connectionId"),
        full=full,
        trigger="" if goes_on else trigger,
        act=act,
        counts=counts,
        clock=clock,
        max_pages=MAX_PAGES,
        full_every=await _complete_every(reader, cfg, tenant, team),
        try_left=True,
        most=MAX_FILE_BYTES,
        take=take,
    )
    started, full, seen, log = listing.started, listing.full, listing.seen, listing.log
    errors = cast(list[RunError], listing.errors)
    status, stopped = listing.status, listing.stopped
    if listing.cut and listing.incomplete:
        stopped = f"{stopped} The pages found are brought in, and none is removed for not being found."
    elif listing.cut:
        stopped = (
            f"The listing stopped at page {listing.pages} of this sync: {stopped.rstrip('.')}. What the pages before "
            "it named is brought in, and nothing is removed for the pages not read."
        )
    # Every item of the source was named, so one that was not is gone.
    complete = full and listing.whole and not listing.resumes and not listing.cut
    removed_at_source = listing.removed_at_source
    tombstones = place.tombstones
    gone = [i.path for i in known.values() if not i.parent_id] if complete else []
    # The app's rate limit stopped the listing or a fetch, and the longest wait it named.
    slowed, wait = listing.rate_limited, listing.retry_after_s

    async def lost() -> RunWrite:
        return await service.stopped_run(
            who, s, run_id=run_id, started=started, trigger=trigger, counts=counts, errors=errors, log=log, tries=tries
        )

    if status == "success" or listing.resumes or listing.cut:
        # What an earlier run fetched and did not settle is fetched again, wherever this listing started.
        listing.retry_kept(place)
        fetcher = Fetcher(
            reader, state, tools, listing, tenant=tenant, team=team, act=act, stop=cancelled, streams=reader,
            most=MAX_FILE_BYTES, run_most=service.sync_run_bytes,
        )  # fmt: skip

        async def listed(r: Json, _: Json) -> None:
            await take(listing, r)

        async def fetched(r: Json, item: Json, body: AsyncIterator[bytes] | None = None) -> None:
            if await stops():
                return
            try:
                kept = await _put(
                    service,
                    who,
                    s,
                    known,
                    item,
                    marker=str(r["marker"]),
                    updated=str(r.get("updated_at") or ""),
                    parent=None,
                    counts=counts,
                    errors=errors,
                    run_id=run_id,
                    log=log,
                    tries=tries,
                    reread=reread,
                    body=body,
                )
            except NotStored as e:
                not_stored(r, str(e), errors)
                return
            settled(str(r["id"]))
            parents.add(str(item["id"]))
            if not kept:
                # Its attachments go with it.
                return
            if body is not None:
                # Its own download is still open: one large file at a time.
                waiting.append(item)
                return
            await take_attachments(item)

        async def take_attachments(item: Json) -> None:
            children = item.get("children")
            for child in (an_object(c, "child item") for c in (a_list(children, "children") if children else [])):
                kid_id = str(child["id"])
                seen.add(kid_id)
                marker = str(child.get("marker") or child.get("updated_at") or "")
                if child.get("updated_at"):
                    listing.updated[kid_id] = str(child["updated_at"])
                # An attachment is fetched only when its own marker moved, not each time its parent changes.
                ex = state.held(kid_id)
                if marker and ex is not None and ex.marker == marker and ex.current:
                    counts["unchanged"] += 1
                    continue
                title = str(child.get("title") or kid_id)
                if await attached(kid_id, marker, title, str(item["id"]), child.get("size")):
                    break

        # Attachments this run fetched, whether the next sync tries one again, and whether one that failed on every
        # try failed once more.
        tried: set[str] = set()
        again = left = False
        # Said when the run stopped at an attachment because it had brought in as much as one may.
        over_run = ""
        # Items whose file arrived as it was read, their attachments still to be fetched.
        waiting: list[Json] = []
        # Items fetched whole by this run: each named its attachments, so one it no longer names is let go.
        parents: set[str] = set()

        async def attached(kid_id: str, marker: str, title: str, parent: str, size: JsonValue) -> bool:
            """Fetches one attachment and keeps it under its parent; true when the run was asked to stop. One whose
            fetch fails is named in the run's errors and kept in the place with its parent, so the next sync tries it
            again though its page did not change."""
            nonlocal again, left, slowed, wait, over_run
            tried.add(kid_id)
            asked: Json = {"marker": marker, "at": started.isoformat(), "parent": parent, "title": title, "size": size}
            if isinstance(size, int) and size > fetcher.most:
                kid = fetcher.too_large(size)
            elif not fetcher.takes(size):
                # Kept with no try used, for the next sync to fetch.
                over_run = fetcher.full()
                place.failed_fetches[kid_id] = {**asked, "tries": 0, "reason": over_run}
                again = True
                return False
            else:
                async with fetcher.opened(kid_id, size) as kid_now:
                    kid = kid_now
                    if kid.stopped:
                        return True
                    if kid.ok:
                        try:
                            await _put(
                                service,
                                who,
                                s,
                                known,
                                an_object(kid.output, "fetched item"),
                                marker=marker,
                                updated=listing.updated.get(kid_id, marker),
                                parent=parent,
                                counts=counts,
                                errors=errors,
                                run_id=run_id,
                                log=log,
                                tries=tries,
                                reread=reread,
                                body=kid.body,
                            )
                            settled(kid_id)
                            place.failed_fetches.pop(kid_id, None)
                            return False
                        except BrokeOff as e:
                            kid = broke_off(e)
                        except NotStored as e:
                            kid = Answer(False, code=SNAPSHOT, message=str(e))
            counts["failed"] += 1
            phase = "store" if kid.code == SNAPSHOT else "get"
            errors.append({"itemTitle": title, "phase": phase, "errorClass": kid.code, "message": kid.message})
            before = json_object(place.failed_fetches.get(kid_id))
            earlier = before.get("tries") if before.get("marker") == marker else 0
            count = earlier if isinstance(earlier, int) else 0
            given_up = False
            if kid.code == "RATE_LIMITED":
                slowed = True
                if kid.retry_after_s is not None:
                    wait = max(wait or 0.0, kid.retry_after_s)
            elif kid.code not in PASSING:
                if count >= FETCH_TRIES:
                    left = True
                    return False
                # A file too large stays too large: it is left at once, and tried again at the next complete listing.
                given_up = kid.code in TOO_LARGE
                count = FETCH_TRIES if given_up else count + 1
            place.failed_fetches[kid_id] = {**asked, "tries": count, "reason": (kid.message or kid.code)[:300]}
            if given_up:
                left = True
            else:
                again = True
            return False

        done = await fetcher.fetch_changed(
            place,
            counts,
            listing.errors,
            log,
            on_listed=listed,
            on_fetched=fetched,
            on_streamed=fetched,
            final=TOO_LARGE,
        )
        for r in [r for r in listing.changed if str(r["id"]) in state.approved_over]:
            item_id = str(r["id"])
            known.update({i.path: i for i in await service.store.items(tenant, item_id=known[item_id].id)})
            # Sent the tag of the version that answers now, so the app sends the text it holds.
            async with fetcher.opened(item_id, r.get("size")) as now:
                got = now
                try:
                    item = an_object(got.output, "fetched item") if got.ok else {}
                    if got.ok and item.get("unchanged") is not True:
                        await fetched(r, item, got.body)
                        counts["unchanged"] -= 1
                except BrokeOff as e:
                    got = broke_off(e)
            if not got.ok and not got.stopped:
                # Kept with no try used, for the next sync to fetch.
                place.failed_fetches[item_id] = {
                    "marker": str(r["marker"]),
                    "tries": 0,
                    "at": started.isoformat(),
                    "reason": (got.message or got.code)[:300],
                    "row": {k: v for k, v in r.items() if k not in ("content", "marker")},
                }
                done.unsettled.append(item_id)
        for r, why in refused:
            # Its text is not held, so the next sync fetches it again, for as many runs as a failed fetch.
            if (before_now := left_before.get(str(r["id"]))) is not None:
                place.failed_fetches[str(r["id"])] = before_now
            fetcher.keep_failed(place, done, r, Answer(False, code=SNAPSHOT, message=why), final=False)
        for item in waiting:
            await take_attachments(item)
        # An attachment whose fetch failed on an earlier run and whose page this run did not fetch is tried here.
        for kid_id, kept in [(k, json_object(v)) for k, v in place.failed_fetches.items()]:
            parent = kept.get("parent")
            if not isinstance(parent, str) or kid_id in tried:
                continue
            if parent in parents or parent not in known or parent in tombstones or parent in removed_at_source:
                place.failed_fetches.pop(kid_id)
                continue
            seen.add(kid_id)
            count = kept.get("tries")
            if isinstance(count, int) and count >= FETCH_TRIES and not complete:
                continue
            if await attached(
                kid_id, str(kept.get("marker") or ""), str(kept.get("title") or kid_id), parent, kept.get("size")
            ):
                break
        if done.rate_limited:
            slowed = True
            if done.retry_after_s is not None:
                wait = max(wait or 0.0, done.retry_after_s)
        if slowed:
            status = "partial"
        elif (done.unsettled or again) and status == "success":
            # Nothing a run did not settle lets it end as a success: the watermark stays, and each such item is kept in
            # the place and fetched again by the next sync.
            status = "partial"
            stopped = (
                stopped
                or done.stopped
                or over_run
                or "Some items could not be fetched; the next sync tries them again."
            )
        if not await lease.holds():
            return await lost()
        stopped_by = await service.cancelled_by(tenant, run_id)
        # A run asked to stop saw only part of the source, so it removes nothing it merely did not see. What answered
        # gone twice is tombstoned already and leaves search as in any run.
        gone_now = done.gone_now
        # A base this source feeds may keep what its source removed: then it stays searchable and says so.
        keep = (await service.sync_rules(tenant, str(s.id)))["removedAtSource"] == "keep"
        if gone_now:
            gone_ids = [known[p].id for p in gone_now]
            if keep:
                await _flag_removed(service, tenant, gone_ids)
                for p in gone_now:
                    tombstones.pop(p, None)
            else:
                counts["deleted"] += await service.store.remove_items(tenant, gone_ids)
                await release_snapshots(service, who, s, [known[p] for p in gone_now])
                tries.dropped(known[p] for p in gone_now)
            done_with = "kept and flagged" if keep else "removed and tombstoned"
            log += [f"{known[p].title}: gone at the source twice, {done_with}" for p in gone_now]
        if removed_at_source and not stopped_by:
            # Items the system says it deleted (in a changes listing) leave search at once, with their attachments.
            out_ids = [known[p].id for p in removed_at_source if p in known]
            out_ids += [i.id for i in known.values() if i.parent_id in set(out_ids)]
            if keep:
                await _flag_removed(service, tenant, out_ids)
            else:
                counts["deleted"] += await service.store.remove_items(tenant, out_ids)
                await release_snapshots(service, who, s, [i for i in known.values() if i.id in set(out_ids)])
                tries.dropped(i for i in known.values() if i.id in set(out_ids))
            done_with = "kept and flagged" if keep else "removed"
            log += [f"{known[p].title}: deleted at the source, {done_with}" for p in removed_at_source if p in known]
        if complete and not stopped_by:
            dropped = [p for p in gone if p not in seen]
            removed_ids = [known[p].id for p in dropped]
            # Attachments go with their parent (parent_id holds the parent document's id).
            removed_ids += [i.id for i in known.values() if i.parent_id in set(removed_ids)]
            if keep:
                await _flag_removed(service, tenant, removed_ids)
            else:
                counts["deleted"] += await service.store.remove_items(tenant, removed_ids)
                await release_snapshots(service, who, s, [i for i in known.values() if i.id in set(removed_ids)])
                tries.dropped(i for i in known.values() if i.id in set(removed_ids))
            for p in dropped:
                log.append(
                    f"{known[p].title}: no longer listed by the system, {'kept and flagged' if keep else 'removed'}"
                )
        if first and not known and not counts["excluded"] and not slowed and not stopped_by:
            # Nothing is held and nothing came in: a source that was refused everything has not synced.
            why = [e.get("message", "") for e in errors] + [str(r["skipped"]) for r in listing.skipped]
            if why:
                status, stopped = "failed", f"Nothing could be read. {why[0]}"
                if not errors:
                    errors.append({"phase": "get", "errorClass": "NOTHING_READ", "message": why[0]})
        listing.settle(place, "cancelled" if stopped_by else status)
        too_large = _too_large(rules, cfg, listing.skipped)
        errors += too_large
        counts["failed"] += len(too_large)
        counts["skipped"] -= len(too_large)
        if status == "success" and (too_large or done.left or left):
            # The run says what it left out; its place has moved on, so the next sync does not list it all again.
            status = "partial"
            stopped = stopped or "Some items could not be taken in; each is named with why."
    if trigger == "retry":
        await _retry_failed(service, who, s, counts, errors, lease=lease, run_id=run_id, seen=seen, tries=tries)
    # Before the rules remove anything and the place is saved, which writes the source's config whole.
    if not await lease.holds():
        return await lost()
    # Items held from earlier runs are judged too: an unchanged one is never fetched again, so a new rule would
    # otherwise not reach it.
    removed_by_rule = 0
    if rules:
        held = {i.path: i for i in await service.store.items(tenant, source_ids=[source_id])}
        out: list[ItemRow] = []
        for i in held.values():
            why = _excluded_by(
                rules, cfg, ref=i.path, title=i.title, url=i.url, folder=i.folder, mime=i.mime, size=i.size,
                updated=listing.updated.get(i.path, i.marker),
            )  # fmt: skip
            if why is not None:
                out.append(i)
                log.append(f"{i.title}: {why}")
        counts["excluded"] += len(out)
        removed_by_rule = await _exclude(service, who, s, held, out, tries=tries)
    if stopped and not slowed:
        log.append(stopped)
    if by := await service.cancelled_by(tenant, run_id):
        # The next run lists from the start: a saved page would skip what this one left unfetched.
        place.cursor = place.seen_so_far = None
        log.append(f"Cancelled by {by}.")
    place.failed_fetches.update(
        {k: {**json_object(v), "anew": True} for k, v in place.failed_fetches.items() if anew(k)}
    )
    if lists_anew and place.cursor is not None:
        cfg["listsAnew"] = True
    else:
        cfg.pop("listsAnew", None)
    await state.save(place)
    if slowed and not by:
        # A job's run waits and carries on from the place just saved; any other says where it stopped.
        log.append(await service.or_carry_on(tenant, wait, errors, log))
    tries.count(counts)
    run_status: RunStatus = "partial" if status == "partial" else "failed" if status == "failed" else "success"
    if status == "skipped":
        run_status = "skipped"
    if by:
        run_status = "cancelled"
    indexed = any(counts.get(k) for k in ("upserted", "unchanged", "waiting"))
    service.or_retry(run_status, errors, log)
    await service.settle_run(who, s, run_status, activate=indexed)
    if counts["upserted"] or counts["deleted"] or removed_by_rule:
        _, by_source = await service._joined(tenant)  # pyright: ignore[reportPrivateUsage]
        await service.store.refreshed(tenant, by_source.get(source_id, []))
    spent_on(counts, log)
    run: RunWrite = {
        "tenant_id": tenant,
        "id": run_id,
        "source_id": source_id,
        "trigger": trigger,
        "started_at": started,
        "duration_sec": round((clock() - started).total_seconds(), 2),
        "status": run_status,
        "counts": counts,
        "errors": errors,
        "log": log,
        "started_by": who.email,
        "documents": tries.documents(),
    }
    return await service.store.add_run(run)


def _fields_of(item: Json) -> dict[str, str] | None:
    """What the system says of an item, which the source's mapping reads."""
    return {str(k): str(v) for k, v in json_object(item.get("metadata")).items()} or None


async def _put(
    service: KnowledgeService,
    who: Who,
    s: SourceRow,
    known: dict[str, ItemRow],
    item: Json,
    *,
    marker: str,
    updated: str,
    parent: str | None,
    counts: dict[str, int],
    errors: list[RunError],
    run_id: str,
    log: list[str],
    tries: Tries,
    reread: bool,
    body: AsyncIterator[bytes] | None = None,
) -> bool:
    """One fetched item, kept as a knowledge snapshot in files-service before it is read, so a rebuild never fetches
    it again and a citation opens the copy used. Unchanged when files-service's digest of its bytes is the stored one
    (its marker updated); else read through the shared reading step and indexed as a new document or the next version
    of the one stored under the system's id. The snapshot an older version used is let go. False when a rule of the
    source leaves the item out: nothing of it is stored, and a version held before is removed. Only with `reread` (a
    full sync or a retry) is a file whose reading failed read again when its bytes are the ones that failed. `body` is a
    streamed item's file, passed on to files-service as it arrives; BrokeOff when it ends early and NotStored when
    files-service refuses the file, with nothing of the item kept."""
    data = _content(item) if body is None else body
    size = len(data) if isinstance(data, bytes) else int(cast(int, item["size"]))
    item_id = str(item["id"])
    ex = known.get(item_id)
    tenant, team, source_id = who.tenant_id, source_team(s), str(s.id)
    name, mime = _filename(item), str(item.get("mime") or "text/plain")
    title = str(item.get("title") or item_id)
    why = _excluded_by(
        service.settings_of(s).rules,
        SOURCE_CONFIG(s.config or {}),
        ref=item_id,
        title=title,
        url=_as_given(item.get("url")),
        folder=str(item["folder"]) if item.get("folder") else None,
        mime=mime,
        size=size,
        updated=updated,
    )
    if why is not None:
        counts["excluded"] += 1
        log.append(f"{title}: {why}")
        if ex is not None:
            await _exclude(service, who, s, known, [ex], tries=tries)
        return False
    try:
        stored = await service.files.put(
            tenant, team, data, name=name, mime=mime, actor=f"kb-sync:{source_id}", purpose="knowledge_snapshot",
            size=size,
        )  # fmt: skip
        await service.files.use(tenant, team, stored.file_id, source_id=source_id, source_name=str(s.name))
    except (ValueError, FileNotScanned) as e:
        raise NotStored(str(e)) from e
    if ex is not None and ex.digest == stored.digest and ex.status == "indexed":
        await service.store.close_changes(tenant, ex.id)
        kept: ItemChanges = {"marker": marker}
        if (fields := _fields_of(item)) != ex.fields:
            kept["fields"] = fields
        if await service.store.update_item(tenant, ex.id, kept, version=ex.version):
            counts["unchanged"] += 1
            return True
        # Another version was approved since the run listed the page: the bytes just fetched are newer than it.
    extra: ItemFetched = {
        "marker": marker,
        "parent_id": None,
        "url": _as_given(item.get("url")),
        "folder": str(item["folder"])[:400] if item.get("folder") else None,
        "fields": _fields_of(item),
        "tag": str(item["marker"])[:200] if item.get("marker") else None,
        "gone_count": 0,
    }
    if parent is not None:
        parent_row = known.get(parent) or next(
            (i for i in await service.store.items(tenant, source_ids=[source_id]) if i.path == parent), None
        )
        extra["parent_id"] = parent_row.id if parent_row else None
    found = Stored(stored.file_id, name, stored.mime, stored.size, stored.digest, stored.deduplicated)
    origin = Origin(item_id, str(item.get("title") or item_id), extra, allowed=access_list(item) or None)
    failed_before = ex is not None and ex.status == "failed" and ex.digest == stored.digest
    done = await service._read_file(  # pyright: ignore[reportPrivateUsage]
        who, s, ex, name=name, found=found, rebuild=False, origin=origin, run=run_id,
        settle=failed_before and not reread,
    )  # fmt: skip
    # The row as written, so a later look at this item in the run (its attachments, gone or removed) reads it.
    known[item_id] = (await service.store.items(tenant, item_id=done.id))[0]
    if ex is not None and ex.file_id and ex.file_id != stored.file_id:
        await release_snapshots(service, who, s, [ex])
    if done.status != "indexed" or not done.unchanged:
        tries.read.add(item_id)
    if done.status == "indexed" and not done.unchanged:
        tries.new.add(item_id)
    if done.status != "failed" and not done.unchanged:
        tries.took(done.id, known[item_id].title, new=ex is None)
    if done.status == "failed":
        counts["failed"] += 1
        errors.append(parse_error(done))
    elif done.status == "reading":
        counts.setdefault("reading", 0)
        counts["reading"] += 1
    elif done.waiting:
        counts["waiting"] = counts.get("waiting", 0) + 1
        log.append(f"{known[item_id].title}: changed; the new version waits in Changes for approval")
    elif done.unchanged:
        counts["unchanged"] += 1
    elif done.status == "skipped":
        counts["skipped"] += 1
    else:
        counts["upserted"] += 1
    return True


async def _retry_failed(
    service: KnowledgeService,
    who: Who,
    s: SourceRow,
    counts: dict[str, int],
    errors: list[RunError],
    *,
    lease: Lease,
    run_id: str,
    seen: set[str],
    tries: Tries,
) -> None:
    """Reads the failed items this run did not fetch again from their kept snapshots: their system says they did not
    change, so it sends or lists them no more."""
    for i in await service.store.items(who.tenant_id, source_ids=[str(s.id)]):
        if i.status != "failed" or not i.file_id or i.path in tries.read:
            continue
        if await service.stops(lease, run_id):
            return
        found = Stored(i.file_id, i.path, i.mime, i.size, i.digest, False)
        done = await service._read_file(  # pyright: ignore[reportPrivateUsage]
            who, s, i, name=i.path, found=found, rebuild=True, origin=Origin(i.path, i.title), run=run_id
        )
        tries.read.add(i.path)
        if i.path in seen:
            # The listing counted it as found unchanged.
            counts["unchanged"] = max(0, counts["unchanged"] - 1)
        if done.status == "failed":
            counts["failed"] += 1
            errors.append(parse_error(done))
        elif done.status == "reading":
            counts["reading"] = counts.get("reading", 0) + 1
        elif done.waiting:
            counts["waiting"] = counts.get("waiting", 0) + 1
        else:
            tries.new.add(i.path)
            tries.took(done.id, i.title, new=False)
            counts["upserted"] += 1


async def release_snapshots(service: KnowledgeService, who: Who, s: SourceRow, gone: list[ItemRow]) -> None:
    """Lets go of the snapshots, and the PDFs they were drawn into, that no item of the source uses any more;
    files-service keeps each for its retention days. A refused release is logged and the sync carries on: its items
    were already written."""
    drawn = [f for i in gone for f in (i.file_id, i.answering_file_id, i.rendition_id)]
    await service._let_go_unused(who, s, drawn)  # pyright: ignore[reportPrivateUsage]


# What a kept item says once its source has removed it.
REMOVED_AT_SOURCE = "Removed at its source; kept because a knowledge base it feeds keeps removed items."


async def _flag_removed(service: KnowledgeService, tenant: str, item_ids: list[str]) -> None:
    """Items their source removed, kept searchable under a base's setting and marked so on the item."""
    for item_id in item_ids:
        await service.store.update_item(tenant, item_id, {"warning": REMOVED_AT_SOURCE})
