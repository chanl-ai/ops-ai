# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Changes since a place, with every page read.

A run lists the changed items page by page from the saved place, which moves past a page only once what the page named
is taken in, and compares each item's
marker with what is held, so only items whose marker moved are fetched. A full listing (the first, after a week, or
every run of a source that lists whole) sees every item, so the reading service can remove what was not listed. A
rate limit ends the run partial with what it listed so far fetched, and the next resumes from the saved page; a saved
page the system no longer honours restarts the listing once; a refused sign-in pauses the source until its connection
is healthy again. An item whose fetch failed on FETCH_TRIES runs in a row is left, still listed and so never removed,
until its marker moves; a reader may ask that a complete listing try it once more (`try_left`)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ops_service_kit.errors import Conflict
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_object

from .contract import (
    FETCH_TRIES,
    RECONNECT,
    TOO_LARGE,
    WHOLE_BYTES,
    SourceError,
    SourceTools,
    larger_than,
    listing_of,
)
from .state import Place, Reader, SourceState

# Pages one run reads before it stops partial and saves its place, so a listing that never ends cannot hold a run.
MAX_PAGES = 200
# A listing refused for its saved page: the system dropped it (a query locator expires), or the gateway's seal no
# longer opens it. The run starts the listing again from the watermark instead of failing every run on it.
STALE_CURSOR = {"INVALID_INPUT", "INVALID_ARGUMENTS"}
FULL_EVERY = timedelta(days=7)
# A tool that gives no watermark: the next run lists from the newest change seen, less this, so a record saved during
# a run is listed again rather than missed.
OVERLAP = timedelta(minutes=5)


@dataclass
class Listing:
    """What one run's listing found, for the fetch and for the reading service's removals."""

    started: datetime
    # Read from the first page of a full listing (or finishing one carried over runs): every item was seen.
    full: bool
    whole: bool
    # Stopped at the page cap or at the system's rate limit: the next run lists on from the saved place.
    resumes: bool = False
    # Stopped at the system's rate limit, and the seconds it asked to wait when it named them.
    rate_limited: bool = False
    retry_after_s: float | None = None
    status: str = "success"
    stopped: str = ""
    # Pages this run asked for, the one the listing stopped at included.
    pages: int = 0
    # Broke off at a page after naming items, with nothing to resume from: what it named can be taken in, and what it
    # did not name may still be at the source. False when the sign-in was refused, since no fetch would be answered.
    cut: bool = False
    # The source's own reason why its listing may lack items that are still there (`incomplete` in its answer): it is
    # then `cut` and not `whole`, so what it named is taken in and nothing is removed for what it did not name.
    incomplete: str = ""
    seen: set[str] = field(default_factory=set[str])
    # When each item this run listed was last changed, as its system says it: a marker may be a version tag instead.
    updated: dict[str, str] = field(default_factory=dict[str, str])
    # Items whose marker moved, each with its marker set, to fetch (or to keep when the listing carried content).
    changed: list[Json] = field(default_factory=list[Json])
    removed_at_source: list[str] = field(default_factory=list[str])
    # Items listed but not to be taken in, each as listed with its reason in `skipped` (refused by robots.txt, too
    # large to fetch), so a reading service can record one as failed rather than as removed.
    skipped: list[Json] = field(default_factory=list[Json])
    watermark: str | None = None
    # The changes tool's cursor the last page named; the place takes it only when the run settles as a success, so a
    # change whose fetch failed is listed again by the next run.
    changes_cursor: JsonValue = None
    # Seconds between two fetches: the source's own rate, or the slower pace its listing names.
    pace: float = 0.0
    errors: list[SourceError] = field(default_factory=list[SourceError])
    log: list[str] = field(default_factory=list[str])
    # The source's own settings, sent to every call as `source`.
    given: Json = field(default_factory=dict[str, JsonValue])

    def settle(self, place: Place, status: str) -> None:
        """After a run that ended `status`: a finished listing moves the place on to its watermark and its changes
        cursor."""
        if status == "success":
            place.watermark = self.watermark
            place.cursor = None
            if self.changes_cursor:
                place.changes_cursor = self.changes_cursor
            if self.full and self.whole:
                # Only a listing that named every item counts as the complete one.
                place.last_full_at = self.started.isoformat()
            if self.full and self.whole:
                # A full listing names every item, so a failure kept for one it no longer names is dropped.
                for gone in set(place.failed_fetches) - self.seen:
                    place.failed_fetches.pop(gone)

    def retry_kept(self, place: Place) -> None:
        """Adds the items whose fetch an earlier run left unsettled and this listing did not name, so each is fetched
        again whether or not a listing reaches it: one resumed past its page, or one of changes since a watermark that
        has moved on, never names it again."""
        named = {str(r["id"]) for r in self.changed} | set(self.removed_at_source)
        for item_id, kept in [(k, json_object(v)) for k, v in place.failed_fetches.items()]:
            row, tries = kept.get("row"), kept.get("tries")
            if item_id in named or item_id in place.tombstones or not isinstance(row, dict):
                continue
            if self.full and self.whole and not self.resumes and item_id not in self.seen:
                # A complete listing did not name it: it is gone at the source.
                continue
            if isinstance(tries, int) and tries >= FETCH_TRIES:
                continue
            self.seen.add(item_id)
            self.updated[item_id] = str(row.get("updated_at") or "")
            self.changed.append({**row, "marker": kept.get("marker")})


def _less_overlap(stamp: str) -> str:
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00").replace("+0000", "+00:00"))
    except ValueError:
        return stamp
    return f"{(when - OVERLAP).astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


async def refuse_while_disconnected(reader: Reader, tenant: str, team: str, connection_id: JsonValue) -> None:
    """409 `needs_reconnect` while the connection that refused its sign-in has not tested healthy again."""
    healthy = any(
        d.get("connectionId") == connection_id and d.get("connectionStatus") == "healthy"
        for d in await reader.declared(tenant, team)
    )
    if not healthy:
        raise Conflict(
            "The connection refused its sign-in. Reconnect it and run Test connection, then read again.",
            code="needs_reconnect",
        )


async def read_changes(
    reader: Reader,
    state: SourceState,
    place: Place,
    tools: SourceTools,
    *,
    tenant: str,
    team: str,
    values: JsonValue,
    connection_id: JsonValue,
    full: bool,
    trigger: str,
    act: str,
    counts: dict[str, int],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    max_pages: int = MAX_PAGES,
    full_every: timedelta = FULL_EVERY,
    try_left: bool = False,
    most: int = WHOLE_BYTES,
    take: Callable[[Listing, Json], Awaitable[bool]] | None = None,
) -> Listing:
    """List what changed since `place`, page by page, saving the place through `state` as pages are done with. `trigger`
    "full" ignores a saved page. With `try_left` a complete listing also names, once, each item left after FETCH_TRIES.
    An item listed as larger than `most` bytes is skipped as too large. `take` takes in, after each page, the items it
    carried whole (a crawl following links), so they are not held until the listing ends and the place can move past
    them; it answers False when it took nothing, and every item from there on is left in `changed`. Counts `listed`,
    `unchanged` and `skipped` into `counts`."""
    if place.paused == "needs_reconnect":
        await refuse_while_disconnected(reader, tenant, team, connection_id)
        place.paused = None
    started = clock()
    last_full = place.last_full_at
    if trigger == "full":
        place.cursor = place.seen_so_far = None
    cursor = place.cursor
    due = bool(place.watermark and last_full and started - datetime.fromisoformat(last_full) > full_every)
    if due and cursor and place.seen_so_far is None and not (full or tools.lists_whole):
        # The saved page is of a listing of changes, or of one cut with no record of what it had named: the complete
        # listing now due starts at its first page, never from there, where it would name a part and remove the rest.
        cursor = place.cursor = None
    full = full or tools.lists_whole or not place.watermark or not last_full or due
    since = None if full else place.watermark
    # The source's own settings go to every call; an incremental run lists only what changed when the plugin has a
    # changes tool and a cursor from the last run, else lists from the watermark.
    given: Json = {"source": values} if values else {}
    by_changes = bool(not full and tools.changes and place.changes_cursor)
    if by_changes:
        list_tool = str(tools.changes)
    elif tools.list is not None:
        list_tool = tools.list
    else:
        raise KeyError("listTool")
    if by_changes and not cursor:
        cursor = place.changes_cursor
    tombstones = place.tombstones
    # Only a listing read from its first page sees every item, so only then is an unseen item removed. One longer than a
    # run's pages carries what it listed so far (`seen_so_far`) into the run that finishes it.
    from_start = cursor is None
    carried = set(place.seen_so_far or []) if cursor else set[str]()
    whole = from_start or place.seen_so_far is not None
    if from_start:
        place.seen_so_far = None
    found = Listing(started=started, full=full, whole=whole, given=given)
    seen, changed, log, errors = found.seen, found.changed, found.log, found.errors
    newest: str | None = None

    pages, restarted = 0, False
    # The seconds between two fetches of this source's items: the source's own rate, or the slower pace its listing
    # names (a site's robots.txt Crawl-delay). Each fetch is its own call, so the plugin cannot pace them itself.
    rate = json_object(values).get("rate")
    pace = 1.0 / float(rate) if isinstance(rate, int | float) and rate > 0 else 0.0
    while True:
        if pages >= max_pages:
            # The items listed so far are fetched now; the next run lists on from the saved cursor.
            found.status = "partial"
            found.stopped = f"Listed {max_pages} pages; the next run continues the listing from here."
            found.resumes = True
            place.cursor = cursor
            if whole and full:
                place.seen_so_far = sorted(carried | seen)
            break
        asked = {k: v for k, v in (("since", None if by_changes else since), ("cursor", cursor)) if v}
        page = await reader.call(tenant, team, list_tool, {**given, **asked}, act=act)
        pages += 1
        found.pages += 1
        if not page.ok and cursor and not restarted and page.code in STALE_CURSOR:
            restarted, cursor, found.pages = True, None, 0
            place.cursor = None
            place.seen_so_far = None
            carried, whole = set[str](), True
            found.whole, found.incomplete = True, ""
            await state.save(place)
            continue
        if not page.ok:
            if page.code == "RATE_LIMITED":
                # What the pages before it listed is fetched now, and the next run lists on from the saved page.
                found.status = "partial"
                found.stopped = "Stopped at the system's rate limit; the next run continues from here."
                found.resumes = found.rate_limited = True
                found.retry_after_s = page.retry_after_s
                place.cursor = cursor if pages > 1 else place.cursor
                if whole and full:
                    place.seen_so_far = sorted(carried | seen)
            elif page.code in RECONNECT:
                found.status, found.stopped = "failed", "The connection refused its sign-in; reconnect it."
                place.paused = "needs_reconnect"
            elif page.code == "APP_OFF_FOR_TEAM":
                found.status, found.stopped = "skipped", "The plugin is off for this team."
            elif page.code == "PLUGIN_DISABLED":
                found.status, found.stopped = "skipped", "The plugin is not installed on this system."
            else:
                found.status, found.stopped = "failed", page.message or page.code
            errors.append({"phase": "list", "errorClass": page.code, "message": page.message or page.code})
            break
        rows = listing_of(page.output)
        if rows is None:
            found.status, found.stopped = "failed", "The tool's answer is not a listing of changes."
            errors.append({"phase": "list", "errorClass": "contract", "message": found.stopped})
            break
        out = json_object(page.output)
        named = out.get("pace_s")
        if isinstance(named, int | float):
            pace = max(pace, float(named))
        if isinstance(lacks := out.get("incomplete"), str) and lacks:
            found.incomplete, found.whole, whole = lacks, False, False
        carried_whole: list[Json] = []
        for r in rows:
            item_id = str(r["id"])
            counts["listed"] += 1
            seen.add(item_id)
            found.updated[item_id] = str(r["updated_at"] or "")
            newest = max(newest or "", str(r["updated_at"]))
            marker = str(r.get("marker") or r["updated_at"])
            failed = json_object(place.failed_fetches.get(item_id))
            if r.get("deleted"):
                found.removed_at_source.append(item_id)
                place.failed_fetches.pop(item_id, None)
                continue
            if item_id in tombstones:
                # Removed after answering gone twice: a link elsewhere does not bring it back until it is lifted.
                seen.discard(item_id)
                counts["skipped"] += 1
                continue
            size = r.get("size")
            if not r.get("skipped") and isinstance(size, int) and size > most:
                r |= {"skipped": larger_than(most), "skipped_code": "TOO_LARGE"}
            if r.get("skipped"):
                if r.get("skipped_code") in TOO_LARGE:
                    # Still at the source, so the copy held from when it was smaller stays.
                    place.failed_fetches.pop(item_id, None)
                else:
                    # Listed but not to be taken in (refused by robots.txt, excluded by a rule): not seen, so an
                    # indexed copy leaves search.
                    seen.discard(item_id)
                counts["skipped"] += 1
                found.skipped.append(r)
                log.append(f"{r.get('title') or item_id}: {r['skipped']}")
                continue
            tries = failed.get("tries")
            left = failed.get("marker") == marker and isinstance(tries, int) and tries >= FETCH_TRIES
            if left and not (try_left and full and whole):
                # Its fetch failed on every try for this version: left, but still seen, so a full listing keeps it.
                counts["skipped"] += 1
                continue
            ex = state.held(item_id)
            if ex is not None and ex.marker == marker and ex.current:
                counts["unchanged"] += 1
            else:
                (carried_whole if take is not None and "content" in r else changed).append({**r, "marker": marker})
        for r in carried_whole:
            if take is not None and await take(found, r):
                place.failed_fetches.pop(str(r["id"]), None)
            else:
                take = None
                changed.append(r)
        if out.get("next_cursor") and out.get("next_cursor") == cursor:
            found.status = "partial"
            found.stopped = "The system named the same page again; the next run starts the listing again."
            errors.append({"phase": "list", "errorClass": "contract", "message": found.stopped})
            place.cursor = None
            await state.save(place)
            break
        cursor = out.get("next_cursor")
        # Moved past a page only when it left nothing to do, so a run that dies or fails later lists again from the
        # first page whose items it has not taken in. What earlier runs named is saved only with the page they stopped
        # at: a run that dies past it must not leave them beside a later page. Saved after every page, since a reader
        # may renew its lease with it.
        if not cursor or not (changed or found.removed_at_source or found.skipped):
            place.cursor = cursor
            place.seen_so_far = None
        await state.save(place)
        if not cursor:
            found.watermark = str(out.get("watermark") or (_less_overlap(newest) if newest else since or ""))
            # The last page of a listing or of changes names where the next run's changes start.
            if out.get("cursor"):
                found.changes_cursor = out["cursor"]
            if found.incomplete:
                found.status, found.stopped = "partial", found.incomplete
            break

    if not found.resumes:
        seen |= carried
        place.seen_so_far = None
    found.cut = found.status in ("failed", "partial") and not (found.resumes or place.paused) and bool(found.updated)
    found.pace = pace
    return found
