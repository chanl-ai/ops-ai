# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Fetch a version: the changed items, a few at once and paced, each sent its held version tag and handed on before
those far behind it are fetched.

An item the listing already read (a crawl following links) is kept as listed, not fetched again. An item the system
answers gone (404 or 410) is counted, and removed only on the second run in a row that finds it gone, then
tombstoned: one miss may be the site's hiccup. A rate limit on a fetch ends the run partial. Any other failed fetch is
kept in the place for the version it failed on: said once per version (`failed_first`), and tried again
(`retrying`, so the reading service ends the run partial and lists it again) until FETCH_TRIES runs have; then the
listing leaves it until its marker moves."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import cast

from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import an_object, json_object

from .contract import (
    FETCH_TRIES,
    MB,
    PASSING,
    WHOLE_BYTES,
    Answer,
    BrokeOff,
    SourceError,
    SourceTools,
    broke_off,
    larger_than,
    too_large_said,
)
from .listing import Listing
from .state import Place, Reader, SourceState, StreamReader

# Runs in a row an item must answer gone (404 or 410) before it is removed: one miss may be the site's hiccup.
GONE_TWICE = 2

# What the reading service does with one item: the listed row (its marker set) and the item as fetched or listed.
OnItem = Callable[[Json, Json], Awaitable[None]]
# The same for an item whose file arrives as it is read: its bytes, to be read before this returns.
OnStream = Callable[[Json, Json, AsyncIterator[bytes]], Awaitable[None]]

STOPPED = Answer(False, message="The run was cancelled.", stopped=True)


class Pacer:
    """One turn every `pace` seconds, shared by a run's fetches whatever their concurrency."""

    def __init__(self, pace: float) -> None:
        self.pace = pace
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def turn(self) -> None:
        if self.pace <= 0:
            return
        async with self.lock:
            now = time.monotonic()
            if self.next > now:
                await asyncio.sleep(self.next - now)
                # A sleep can end late: the next turn is counted from when this one began, not from when it was due.
                now = time.monotonic()
            self.next = max(now, self.next) + self.pace


@dataclass
class Fetched:
    """What the fetch of a run's changed items settled beyond what it handed on."""

    # Ids that answered gone for the second run in a row, now tombstoned in the place.
    gone_now: list[str] = field(default_factory=list[str])
    # A fetch hit the system's rate limit, so the run is partial.
    rate_limited: bool = False
    # The longest wait the system named at that limit, when it named one.
    retry_after_s: float | None = None
    # Ids whose fetch failed for the first time on their current version: each is said once, as one failure.
    failed_first: list[str] = field(default_factory=list[str])
    # Ids whose fetch failed and are tried again on the next run, so the run must not settle as a success.
    retrying: list[str] = field(default_factory=list[str])
    # Every id this run fetched and did not settle (any failure, a first answer of gone): each is kept in the place and
    # fetched again, and the run must not end as a success.
    unsettled: list[str] = field(default_factory=list[str])
    # Ids whose version is given up on: too large to carry, or tried once more by a complete listing after FETCH_TRIES
    # and failed again. Each is named as failed, and is no reason to hold the place where it is.
    left: list[str] = field(default_factory=list[str])
    # Why the run fetched no more: it brought in as much as one run may. Empty when it fetched everything.
    stopped: str = ""


class Fetcher:
    """A run's fetches of one source: at most `tools.fetch_at_once` at a time, one turn of the pace each.

    With `streams`, a file listed as larger than a fetch carries whole is taken as it arrives, each one alone and only
    when its turn to be stored comes; one that turns out larger than `most` is refused before its bytes are read. A run
    brings in at most `run_most` bytes, as listed, and leaves the rest to the next."""

    def __init__(
        self,
        reader: Reader,
        state: SourceState,
        tools: SourceTools,
        listing: Listing,
        *,
        tenant: str,
        team: str,
        act: str,
        stop: Callable[[], Awaitable[bool]] | None = None,
        streams: StreamReader | None = None,
        most: int = WHOLE_BYTES,
        run_most: int | None = None,
    ) -> None:
        self.stop = stop
        self.streams, self.most, self.run_most = streams, most, run_most
        self.brought = 0
        self.reader, self.state, self.tools, self.listing = reader, state, tools, listing
        self.tenant, self.team, self.act = tenant, team, act
        self.lock = asyncio.Semaphore(tools.fetch_at_once)
        self.paced = Pacer(listing.pace)

    async def _turn(self, item_id: str) -> dict[str, JsonValue] | None:
        """What the fetch of one item is asked with, once its turn has come: the version tag held for it, so the system
        can answer `unchanged` without sending it. None when the run was asked to stop."""
        if self.stop is not None and await self.stop():
            return None
        held = self.state.held(item_id)
        tag: dict[str, JsonValue] = {"tag": held.tag} if self.tools.get_takes_tag and held and held.tag else {}
        await self.paced.turn()
        if self.tools.get is None:
            raise KeyError("getTool")
        return {**self.listing.given, "id": item_id, **tag}

    async def fetch(self, item_id: str) -> Answer:
        """One item, carried whole."""
        async with self.lock:
            args = await self._turn(item_id)
            if args is None:
                return STOPPED
            return await self.reader.call(self.tenant, self.team, self.tools.get, args, act=self.act)

    def streamed(self, size: JsonValue) -> bool:
        """Whether an item listed at `size` is taken as it arrives."""
        return self.streams is not None and isinstance(size, int) and size > WHOLE_BYTES

    @asynccontextmanager
    async def opened(self, item_id: str, size: JsonValue) -> AsyncGenerator[Answer]:
        """One item listed at `size`: its bytes are the answer's `body`, read while this is open, when it is streamed,
        else it is carried whole. One the system now says is larger than `most` is refused with its body unread."""
        if self.streams is None or not self.streamed(size):
            yield await self.fetch(item_id)
            return
        # Not counted among the fetches at once: a run opens one at a time, and may fetch its attachments meanwhile.
        args = await self._turn(item_id)
        if args is None:
            yield STOPPED
            return
        async with self.streams.opened(self.tenant, self.team, self.tools.get, args, act=self.act) as got:
            now = json_object(got.output).get("size") if got.body is not None else None
            if not isinstance(now, int) or now <= self.most:
                yield got
                return
        yield self.too_large(now)

    def too_large(self, size: int) -> Answer:
        """The refusal of an item of `size` bytes, more than this run's service takes."""
        return Answer(False, code="TOO_LARGE", message=too_large_said(larger_than(self.most), size))

    def full(self) -> str:
        """What a run says when it has brought in as much as one may."""
        return f"This sync brought in {self.brought // MB:,} MB, as much as one may; the next continues."

    def takes(self, size: JsonValue) -> bool:
        """Whether an item listed at `size` still fits in this run, counting it when it does. The first always does."""
        more = size if isinstance(size, int) else 0
        if self.run_most is not None and self.brought and self.brought + more > self.run_most:
            return False
        self.brought += more
        return True

    async def fetch_changed(
        self,
        place: Place,
        counts: dict[str, int],
        errors: list[SourceError],
        log: list[str],
        *,
        on_listed: OnItem,
        on_fetched: OnItem,
        on_streamed: OnStream | None = None,
        final: Collection[str] = (),
    ) -> Fetched:
        """Every changed item of the listing: those it carried whole go to `on_listed` first, then each new version
        of the rest goes to `on_fetched`, in listing order. At most `tools.fetch_at_once` items are fetched and not
        yet handed on. A streamed one is fetched when its turn comes, and `on_streamed` reads it to the end; one that
        breaks off is a failed fetch. A fetch that raises fails the run at its turn, with every item before it handed
        on. A failure whose code is in `final` (too large to carry) is left at once, not tried again. Counts
        `unchanged` and `failed` into `counts`."""
        done = Fetched()

        async def settle(r: Json, got: Answer) -> None:
            item_id = str(r["id"])
            if got.stopped:
                return
            if not got.ok and got.code == "NOT_FOUND" and (held := self.state.held(item_id)) is not None:
                # Gone at the source: removed on the second run in a row that finds it gone, then tombstoned.
                place.failed_fetches.pop(item_id, None)
                count = held.gone_count + 1
                await self.state.gone(item_id, count)
                if count >= GONE_TWICE:
                    done.gone_now.append(item_id)
                    place.tombstones[item_id] = {
                        "at": self.listing.started.isoformat(),
                        "reason": got.message or "Gone at the source",
                    }
                else:
                    log.append(f"{held.title}: answered gone once; removed if it answers so again")
                    self.keep_failed(place, done, r, got, final=False, counted=False)
                return
            if not got.ok:
                counts["failed"] += 1
                errors.append(
                    {
                        "itemTitle": cast(str | None, r.get("title")),
                        "phase": "get",
                        "errorClass": got.code,
                        "message": got.message,
                    }
                )
                if got.code == "RATE_LIMITED":
                    done.rate_limited = True
                    if got.retry_after_s is not None:
                        done.retry_after_s = max(done.retry_after_s or 0.0, got.retry_after_s)
                # A failure that may pass (a rate limit, an app out of reach) uses no try.
                self.keep_failed(place, done, r, got, final=got.code in final, counted=got.code not in PASSING)
                return
            place.failed_fetches.pop(item_id, None)
            item = an_object(got.output, "fetched item")
            if item.get("unchanged") is True:
                if self.state.held(item_id) is not None:
                    await self.state.mark(item_id, str(r["marker"]))
                counts["unchanged"] += 1
                return
            if got.body is None:
                await on_fetched(r, item)
            elif on_streamed is not None:
                await on_streamed(r, item, got.body)

        listed_whole = [r for r in self.listing.changed if "content" in r]
        changed: list[Json] = []
        for r in self.listing.changed:
            if "content" in r:
                continue
            if self.takes(r.get("size")):
                changed.append(r)
                continue
            # Kept in the place with no try used, for the next run to fetch.
            done.stopped = self.full()
            self.keep_failed(place, done, r, Answer(False, message=done.stopped), final=False, counted=False)
        for r in listed_whole:
            await on_listed(r, r)
            place.failed_fetches.pop(str(r["id"]), None)
        waiting = iter([(n, str(r["id"])) for n, r in enumerate(changed) if not self.streamed(r.get("size"))])
        # Fetches begun and not yet handed on, by their place in the listing. Not a task group: that would cancel the
        # item being handed on when a fetch behind it raises.
        ahead: dict[int, asyncio.Task[Answer]] = {}
        try:
            for n, r in enumerate(changed):
                while len(ahead) < self.tools.fetch_at_once and (begun := next(waiting, None)) is not None:
                    ahead[begun[0]] = asyncio.create_task(self.fetch(begun[1]))
                item_id = str(r["id"])
                if n in ahead:
                    await settle(r, await ahead[n])
                    # Counted until it is handed on, so no more than that many are held in memory.
                    del ahead[n]
                    continue
                before = place.failed_fetches.get(item_id)
                async with self.opened(item_id, r.get("size")) as got:
                    try:
                        await settle(r, got)
                    except BrokeOff as e:
                        if before is not None:
                            place.failed_fetches[item_id] = before
                        await settle(r, broke_off(e))
        finally:
            for task in ahead.values():
                task.cancel()
            if ahead:
                await asyncio.wait(ahead.values())
            for task in ahead.values():
                if not task.cancelled():
                    task.exception()  # read, so asyncio does not log a fetch nobody waits for
        return done

    def keep_failed(
        self, place: Place, done: Fetched, r: Json, got: Answer, *, final: bool, counted: bool = True
    ) -> None:
        """Keeps an unsettled fetch in the place for the version it failed on, with its row so a later run fetches it
        whether or not its listing names it, counting the runs in a row that tried it when `counted`."""
        item_id, marker = str(r["id"]), str(r["marker"])
        before = json_object(place.failed_fetches.get(item_id))
        same = before.get("marker") == marker
        tried = before.get("tries") if same else 0
        before_now = tried if isinstance(tried, int) else 0
        left = counted and before_now >= FETCH_TRIES
        tries = FETCH_TRIES if final or left else before_now + (1 if counted else 0)
        if left:
            done.left.append(item_id)
            return
        (done.left if final else done.unsettled).append(item_id)
        place.failed_fetches[item_id] = {
            "marker": marker,
            "tries": tries,
            "at": self.listing.started.isoformat(),
            "reason": (got.message or got.code)[:300],
            "row": {k: v for k, v in r.items() if k not in ("content", "marker")},
        }
        if not counted:
            return
        if not same:
            done.failed_first.append(item_id)
        if tries < FETCH_TRIES:
            done.retrying.append(item_id)
