"""The Files changed trigger: a live workflow version whose trigger node is `ops.trigger.files` reads its watched
folder's events (files-service numbers them per watch) after its binding's cursor, and writes what a check found as
batch rows; the batch starter (`batches.start_pending`) then starts one run per pending row.

With no Group by, each page of events is one batch, written with the cursor's move in one transaction
(`check_batches.write_check`), so two collectors of one folder write it once. With Group by, each file is held in its
group (`waiting_files`) before the cursor moves, and every pass, new events or not, asks each held group whether its
Ready when has passed; a ready group's files are added to the group's batch (`Batches.open_group`, `add_rows`) and only
then let go, so a pass that dies between the two adds nothing twice (rows are unique per file version and workflow).

Removed files and files too large to bring in are rows that never start. A rename keeps the file's version and adds
no row."""

from __future__ import annotations

import asyncio
import hashlib
import posixpath
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast

from ops_engine.file_groups import (
    FileFields,
    Group,
    Pattern,
    Ready,
    RuleError,
    group_by,
    group_of,
    is_marker,
    parse_ready,
    ready,
)
from ops_engine.node_types import FILES_TRIGGER
from ops_engine.store import DefinitionStore
from ops_engine.store.definitions import DefinitionRow
from ops_files_client import WatchEvent, WatchInfo
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.logging import get_logger
from ops_store import background, isolation

from ..store.background import heartbeats
from ..store.batches import Batches
from ..store.check_batches import CheckBatch, CheckRow, write_check
from ..store.engine import AsyncEngine, EngineTransactions
from ..store.poll_cursors import PollCursors
from ..store.waiting_files import WaitingFiles

log = get_logger(__name__)
KEY = "files_trigger"
EVERY_S = 5.0
PAGE = 500
# A run a check starts names the trigger, as a scheduled or emailed run names its start.
CREATED_BY = "trigger:files"


class WatchReader(Protocol):
    """What the collector reads of files-service (ops_files_client.FilesClient)."""

    async def watch_events(
        self, tenant: str, team: str, watch_id: str, *, after: int, limit: int = 500
    ) -> tuple[list[WatchEvent], int | None]: ...

    async def watch(self, tenant: str, team: str, watch_id: str) -> WatchInfo: ...


@dataclass(frozen=True)
class FilesBinding:
    row: DefinitionRow
    team: str
    watch: str
    pattern: Pattern | None
    rule: Ready

    @property
    def binding_id(self) -> str:
        return f"files:{self.row.workflow_id}"


def binding_of(row: DefinitionRow) -> FilesBinding | None:
    """The version's Files changed trigger, or None when it has none, names no watch, has no team, or holds a rule the
    collector cannot read (logged; the save refuses such rules, so this is a version stored before that check)."""
    nodes = row.definition.get("nodes")
    for raw in cast(list[JsonValue], nodes) if isinstance(nodes, list) else []:
        node = cast(Json, raw) if isinstance(raw, dict) else {}
        if node.get("type") != FILES_TRIGGER:
            continue
        found = node.get("parameters")
        params = cast(Json, found) if isinstance(found, dict) else {}
        watch = params.get("watch")
        if not isinstance(watch, str) or not watch or not row.team_id:
            return None
        try:
            grouping, when = params.get("groupBy"), params.get("readyWhen")
            pattern = group_by(grouping if isinstance(grouping, str) else None)
            rule = parse_ready(cast(Json, when) if isinstance(when, dict) else None)
        except RuleError as e:
            log.warning("files_binding_refused", workflow=row.workflow_id, field=e.field, reason=str(e))
            return None
        if isinstance(pattern, str):
            log.warning("files_binding_refused", workflow=row.workflow_id, field="groupBy", reason="formula")
            return None
        return FilesBinding(row, row.team_id, watch, pattern, rule)
    return None


def item_key(watch: str, e: WatchEvent) -> str:
    """One file version is one row per workflow however many checks read it; an event naming no file is its own."""
    seed = f"{e.file_id}:{e.version}" if e.file_id and e.version is not None else f"{watch}:event:{e.number}"
    return hashlib.sha256(seed.encode()).hexdigest()


def _when(at: str) -> datetime | None:
    try:
        found = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def row_of(watch: str, e: WatchEvent, group: str | None) -> CheckRow | None:
    """The batch row an event stands for, or None for a rename (same version, nothing new to read)."""
    if e.kind == "renamed":
        return None
    path = e.path or ""
    given: Json = {
        "fileId": e.file_id, "version": e.version, "name": posixpath.basename(path), "path": path, "change": e.kind,
        "watchId": watch, "group": group,
    }  # fmt: skip
    key = item_key(watch, e)
    if e.kind == "removed":
        return CheckRow(key, given, "removed")
    if e.kind == "failed":
        return CheckRow(key, given, "failed", e.code or "failed", e.reason)
    if not e.file_id:
        return CheckRow(key, given, "failed", "not_stored", "The check found the file but did not store it.")
    return CheckRow(key, given, "pending")


class FilesTriggers:
    """One call of `collect_all` is one pass over every live Files changed trigger; `collect_forever` repeats it."""

    def __init__(self, db: AsyncEngine, files: WatchReader, *, now: Any = None) -> None:
        self.db = db
        self.files = files
        self.cursors = PollCursors(db)
        self.now = now or (lambda: datetime.now(UTC))

    async def bindings(self) -> list[FilesBinding]:
        rows = await DefinitionStore(EngineTransactions(self.db)).live_everywhere()
        return [b for b in (binding_of(r) for r in rows) if b is not None]

    async def collect_all(self) -> int:
        """Rows written in this pass, over every binding. One failing folder does not stop the others; the first
        failure is raised after them, so the pass shows as failed on the Background page."""
        written, failed = 0, None
        for b in await self.bindings():
            with isolation.scope(b.row.tenant_id, b.team):
                try:
                    written += await self.collect(b)
                except Exception as e:
                    log.exception("files_collect_failed", workflow=b.row.workflow_id, error=type(e).__name__)
                    failed = failed or e
        if failed is not None:
            raise failed
        return written

    def _batch(self, b: FilesBinding, events: Sequence[WatchEvent]) -> CheckBatch:
        at = events[-1].at if events else self.now().isoformat()
        return CheckBatch(
            team_id=b.team, workflow_id=b.row.workflow_id, version=b.row.version, mode="live", watch_id=b.watch,
            label=f"{b.watch}, checked {at[:16].replace('T', ' ')}", checked_at=at, created_by=CREATED_BY,
        )  # fmt: skip

    async def collect(self, b: FilesBinding) -> int:
        """Reads the folder one files-service page at a time after the cursor and writes each page with the cursor's
        move to its last event, so a pass never holds more than one page of events."""
        at = await self.cursors.get(b.binding_id)
        if at is None or at.source != b.watch:
            # A new binding, or one now on another watch, starts at the watch's newest event: files already in the
            # folder start no run (no backlog of reads), as a new mail trigger starts at the mailbox's newest message.
            info = await self.files.watch(b.row.tenant_id, b.team, b.watch)
            await write_check(
                self.db, binding_id=b.binding_id, watch_id=b.watch, expected=None, to=str(info.last_event),
                batch=self._batch(b, []), rows=[],
            )  # fmt: skip
            return 0
        expected: str | None = at.cursor
        after, last, written = int(expected or 0), None, 0
        while True:
            page, more = await self.files.watch_events(b.row.tenant_id, b.team, b.watch, after=after, limit=PAGE)
            if not page:
                break
            to = str(page[-1].number)
            if b.pattern is None:
                rows = [r for r in (row_of(b.watch, e, None) for e in page) if r is not None]
            else:
                await self._hold(b, b.pattern, page)
                rows = []
            made = await write_check(
                self.db, binding_id=b.binding_id, watch_id=b.watch, expected=expected, to=to,
                batch=self._batch(b, page), rows=rows,
            )  # fmt: skip
            if made is None:
                # None is also a page whose rows were all written before (every page with Group by): the cursor
                # still moved to `to`. Only a cursor another collector moved elsewhere stops this pass; it writes
                # the rest.
                now = await self.cursors.get(b.binding_id)
                if now is None or now.cursor != to:
                    break
            written += made.total if made is not None else 0
            expected, last = to, page[-1]
            if more is None:
                break
            after = more
        if b.pattern is not None:
            written += await self._release(b, last)
        return written

    async def _hold(self, b: FilesBinding, pattern: Pattern, events: Sequence[WatchEvent]) -> None:
        groups: dict[str, tuple[Group, list[Json]]] = {}
        for e in events:
            group = group_of(pattern, FileFields(e.path or "", _when(e.at)))
            row = row_of(b.watch, e, group.name if group else None)
            if group is None or row is None:
                continue
            held: Json = {
                "input": row.input, "status": row.status, "failureCode": row.failure_code, "reason": row.reason,
                "modified": e.at,
            }  # fmt: skip
            groups.setdefault(group.key, (group, []))[1].append({"itemKey": row.item_key, "input": held})
        waiting = WaitingFiles(self.db)
        for key, (group, files) in groups.items():
            await waiting.hold(
                team_id=b.team, workflow_id=b.row.workflow_id, group_key=key, group_name=group.name, files=files
            )

    async def _release(self, b: FilesBinding, last: WatchEvent | None) -> int:
        """Adds each ready group's held files to the group's batch, then lets them go; answers the rows added."""
        waiting, store = WaitingFiles(self.db), Batches(self.db)
        added = 0
        for g in await waiting.held(b.row.workflow_id):
            files = await waiting.files(b.row.workflow_id, g.group_key)
            held = [(f.item_key, f.input) for f in files]
            fields = [
                FileFields(str(cast(Json, h["input"]).get("path") or ""), _when(str(h.get("modified") or "")))
                for _, h in held
            ]
            if not ready(b.rule, fields, self.now()):
                continue
            rows = [
                {"itemKey": key, "input": h["input"], "status": h.get("status"), "failureCode": h.get("failureCode"),
                 "reason": h.get("reason")}
                for (key, h), f in zip(held, fields, strict=True)
                if not is_marker(b.rule, f)
            ]  # fmt: skip
            named = group_of(b.pattern, fields[0]) if b.pattern is not None and fields else None
            parts: Json | None = dict(named.parts) if named is not None else None
            # open_group answers a part with room, so each add takes at least one row until none is left.
            while rows:
                batch = await store.open_group(
                    team_id=b.team, workflow_id=b.row.workflow_id, version=b.row.version, mode="live",
                    watch_id=b.watch, checked_at=last.at if last is not None else self.now().isoformat(),
                    group_key=g.group_key, group_name=g.group_name, group_parts=parts, created_by=CREATED_BY,
                )  # fmt: skip
                n, rows = await store.add_rows(batch.id, rows)
                added += n
            await waiting.take(b.row.workflow_id, g.group_key)
        return added


async def collect_forever(
    db: AsyncEngine, files: WatchReader, stop: asyncio.Event, *, every_s: float = EVERY_S
) -> None:
    """The collector as a listed background process (Background page), in the workflow worker. Two workers reading
    one folder at once write it once: the cursor moves by compare-and-set and rows are unique per file version."""
    triggers = FilesTriggers(db, files)

    async def once() -> int:
        return await triggers.collect_all()

    await background.run(KEY, once, stop=stop, store=heartbeats(db), every_s=every_s)


__all__ = ["KEY", "FilesTriggers", "binding_of", "collect_forever", "item_key", "row_of"]
