# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The rows of written items. A part is one row that says from which save to which it read so; a save ends the rows it
changes and adds new ones, so an earlier version is read from the same table. A row the same writer added in the same
open version is written over instead, so a part keeps its text before a version and its text now. A save is committed
with the item's `files` row in one transaction. Of two writers who composed from the same newest revision, one commits:
the file's row and then the item's are held while the revision is read again.

Every read and write of an item's rows names its maker, beside the tenant and the team."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, Literal, cast

import sqlalchemy as sa
from pydantic import Field, JsonValue
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import ColumnElement

from ops_contracts.pieces import ItemKind
from ops_files.store.files import (
    ROLE,
    SYSTEM_ROLE,
    WRITTEN_REFERENCE,
    NewUpload,
    UploadClaim,
    file_idempotency,
    file_legal_holds,
    file_references,
    files,
    held_claim,
    written_items,
    written_saves,
    written_threads,
    written_units,
    written_versions,
)
from ops_service_kit.http import ListPage, Out
from ops_service_kit.listing import ListParams
from ops_store import isolation
from ops_store.dialect import db_now, locked
from ops_store.listing import list_page
from ops_store.rows import rows
from ops_store.store import Store
from ops_store.team_scope import team_visible

# The row that keeps the item's sources. It is no part of the item and is versioned as one.
_SOURCES = "~sources"
# The row that keeps the page settings, under the id replies name them by. No part has this id.
_PAGE = "page"
# A fact's row is `field.<name>`, the id replies name it by. No part's id starts so.
_FACT, _FACT_KIND = "field.", "field"
# The row of the item's look, under the id and kind of this name.
_THEME = "theme"
# The layout of a part's body; a later layout is read beside this one.
FORMAT = 1
# A statement takes about 2,100 parameters on SQL Server.
_BATCH = 1000
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
# Past this an item's order keys are spread out again.
POS_MAX = 48
# Room left between keys added at either end, so typing at the end does not lengthen them.
_END_STEP = 36**2

type Part = dict[str, JsonValue]
type Sources = list[dict[str, JsonValue]]


class RevisionRow(Out):
    """An item at one revision: `version` is the revision and `number` what people see."""

    file_id: str
    maker_id: str
    version: int
    number: int
    turn_id: str | None
    sitting_id: str | None
    run_id: str | None
    thread_id: str | None
    author: str
    title: str
    kind: ItemKind
    type_id: str | None
    type_version: int | None
    changed: list[str]
    sources: Sources
    created_at: datetime
    closed: bool = False
    page: Part | None = None
    facts: dict[str, Part] = Field(default_factory=dict[str, Part])
    theme: Part | None = None
    parts: list[Part]


class Later(Out):
    """What a save wrote, and who wrote it in which turn."""

    version: int
    number: int
    turn_id: str | None
    sitting_id: str | None
    author: str
    request_hash: str | None
    changed: list[str]
    touched: list[str]


class TurnVersion(Out):
    """One version of one reply, with its item's title and its number in the chat it was made in."""

    item_id: str
    turn_id: str
    number: int
    first_rev: int
    last_rev: int
    author_kind: str
    changes: dict[str, dict[str, int | None]]
    kind: ItemKind
    title: str
    deleted_at: datetime | None
    chat_number: int | None


class UnitRow(Out):
    """A part's row, named by the part and the save it was added at."""

    unit_id: str
    from_rev: int
    parent_id: str
    slot: int
    pos: str
    kind: str
    body: dict[str, JsonValue]
    body_hash: str
    to_rev: int


class _ItemRow(UnitRow):
    item_id: str


class LaterVersion(Out):
    number: int
    # None on a person's sitting of typing.
    turn_id: str | None
    author_kind: str
    changes: dict[str, dict[str, int | None]]


class SummaryRow(Out):
    id: str
    kind: ItemKind
    title: str
    revision: int
    version: int
    updated_at: datetime
    preview: list[dict[str, JsonValue]] | None


class ItemState(Out):
    """What a save, a delete and a bring back are judged by, from the item's own row."""

    revision: int
    version: int
    kind: str
    deleted_at: datetime | None
    purge_after: datetime | None
    held: int = 0


class ReservedRow(Out):
    item_id: str
    unit_id: str
    body: Part


class Save(Out):
    """One save of an item: its first at `rev` 1. `after` is what the item holds now, as `ops_contracts.pieces` dumps
    its parts."""

    file_id: str
    maker_id: str
    team: str
    rev: int
    number: int
    turn_id: str | None
    sitting_id: str | None
    run_id: str | None
    thread_id: str | None
    author: str
    request_hash: str | None
    changed: list[str]
    touched: list[str]
    after: list[Part]
    sources: Sources
    # None while the page was never set.
    page: Part | None = None
    facts: dict[str, Part] = Field(default_factory=dict[str, Part])
    theme: Part | None = None
    preview: list[dict[str, JsonValue]] | None
    size: int
    digest: str
    at: datetime
    # A press of Undo or Redo on the reply `turn_id` names, or a restore of an earlier version: a version of its own,
    # closed as it is written and held as the person's.
    press: Literal["undo", "redo", "restore"] | None = None
    # What the version list says of the version this save begins; None where it is counted from its changes.
    line: str | None = None


class _Unit(Out):
    unit_id: str
    parent_id: str
    kind: str
    body: JsonValue
    # The column a part stands in, from the left.
    slot: int = 0


class _Head(Out):
    unit_id: str
    from_rev: int
    parent_id: str
    slot: int
    pos: str
    body_hash: str
    written_by: str


def _mine(t: sa.Table, file_id: str, maker: str) -> list[ColumnElement[bool]]:
    """The one filter every read and write of an item's rows carries."""
    named = t.c.id if t is written_items else t.c.item_id
    return [t.c.tenant_id == isolation.tenant(), named == file_id, t.c.maker_id == maker, team_visible(t)]


def _units(
    parts: Sequence[Part], sources: Sources, page: Part | None, facts: dict[str, Part], theme: Part | None
) -> list[_Unit]:
    """The rows an item is kept as, in order: its parts, a slide's elements under it and the parts in columns under
    theirs, its sources, its page, its facts and its look."""
    out: list[_Unit] = []
    for part in parts:
        uid, kind = str(part["id"]), str(part["kind"])
        inner = cast(list[Part], part.get("elements", [])) if kind == "slide" else []
        body = {k: v for k, v in part.items() if k != "elements"} if kind == "slide" else part
        parent, slot = "", 0
        if "parent" in part:
            parent, slot = str(part["parent"]), cast(int, part["column"])
            body = {k: v for k, v in body.items() if k not in ("parent", "column")}
        out.append(_Unit(unit_id=uid, parent_id=parent, kind=kind, body=body, slot=slot))
        out += [_Unit(unit_id=str(e["id"]), parent_id=uid, kind=str(e["kind"]), body=e) for e in inner]
    if sources:
        out.append(_Unit(unit_id=_SOURCES, parent_id=_SOURCES, kind=_SOURCES, body=list[JsonValue](sources)))
    if page is not None:
        out.append(_Unit(unit_id=_PAGE, parent_id=_PAGE, kind=_PAGE, body=page))
    if theme is not None:
        out.append(_Unit(unit_id=_THEME, parent_id=_THEME, kind=_THEME, body=theme))
    for name, body in facts.items():
        out.append(_Unit(unit_id=f"{_FACT}{name}", parent_id=f"{_FACT}{name}", kind=_FACT_KIND, body=body))
    return out


def _hash(body: JsonValue) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _base36(value: int, width: int) -> str:
    out = ""
    for _ in range(width):
        value, digit = divmod(value, 36)
        out = _DIGITS[digit] + out
    return out


def _between(low: str, high: str | None, count: int) -> list[str]:
    """`count` order keys in turn between `low` ('' the start) and `high` (None the end). A key is the fraction its
    digits spell, so none ends in '0' and they order alike under either database's collation."""
    width = max(len(low), len(high or ""), 4)
    while True:
        a = int(low.ljust(width, "0"), 36) if low else 0
        b = int(high.ljust(width, "0"), 36) if high is not None else 36**width
        if b - a > count:
            break
        width += 1
    step = (b - a) // (count + 1)
    if high is None or not low:
        step = min(step, _END_STEP)
    start = b - step * (count + 1) if not low and high is not None else a
    return [_base36(start + step * n, width).rstrip("0") for n in range(1, count + 1)]


def _kept(olds: Sequence[str | None]) -> set[int]:
    """The places whose old keys still rise: the longest such run, so the fewest rows are written again."""
    tails: list[int] = []
    back: dict[int, int | None] = {}
    for n, pos in enumerate(olds):
        if pos is None:
            continue
        low, high = 0, len(tails)
        while low < high:
            mid = (low + high) // 2
            if cast(str, olds[tails[mid]]) < pos:
                low = mid + 1
            else:
                high = mid
        back[n] = tails[low - 1] if low else None
        tails[low : low + 1] = [n]
    out: set[int] = set()
    at = tails[-1] if tails else None
    while at is not None:
        out.add(at)
        at = back[at]
    return out


def _placed(units: Sequence[_Unit], held: dict[str, _Head]) -> dict[str, str]:
    """An order key for every unit, the old one wherever the order allows."""
    groups: dict[str, list[str]] = {}
    for unit in units:
        groups.setdefault(unit.parent_id, []).append(unit.unit_id)
    out: dict[str, str] = {}
    for parent, ids in groups.items():
        olds = [h.pos if (h := held.get(i)) and h.parent_id == parent else None for i in ids]
        keep = _kept(olds)
        low, start = "", 0
        for n in [*sorted(keep), len(ids)]:
            high = olds[n] if n < len(ids) else None
            if n > start:
                out |= dict(zip(ids[start:n], _between(low, high, n - start), strict=True))
            if n < len(ids):
                low = out[ids[n]] = cast(str, high)
            start = n + 1
    return out


class WrittenStore(Store):
    role = ROLE
    system_role = SYSTEM_ROLE

    async def revision(
        self, file_id: str, maker: str, number: int | None = None, *, whole: bool = False
    ) -> RevisionRow | None:
        """The item at a revision, the newest when none is named, with its parts in order. A save that lands between
        the two statements may show its newer text in a part, never one part fewer, so they need no lock.
        `whole` answers only for a version's last revision, the one whose every row is kept."""
        i, v, s = written_items, written_versions, written_saves
        rev = i.c.revision if number is None else sa.literal(number)
        within = sa.and_(*_mine(v, file_id, maker), v.c.first_rev <= rev, v.c.last_rev >= rev)
        if whole:
            within = sa.and_(within, v.c.last_rev == rev)
        saved = sa.and_(*_mine(s, file_id, maker), s.c.rev == rev)
        q = (
            sa.select(
                i.c.revision,
                i.c.title,
                i.c.kind,
                i.c.type_id,
                i.c.type_version,
                v.c.number,
                v.c.turn_id,
                v.c.sitting_id,
                v.c.run_id,
                v.c.thread_id,
                v.c.author,
                v.c.closed_at,
                v.c.updated_at,
                s.c.changed,
                s.c.created_at,
            )
            .select_from(i.join(v, within).outerjoin(s, saved))
            .where(*_mine(i, file_id, maker))
        )
        async with self.tx() as c:
            found = (await c.execute(q)).first()
            if found is None:
                return None
            at = int(found.revision if number is None else number)
            parts, sources, page, facts, theme = await self._read(c, file_id, maker, at)
        return RevisionRow(
            file_id=file_id,
            maker_id=maker,
            version=at,
            number=found.number,
            turn_id=found.turn_id,
            sitting_id=found.sitting_id,
            run_id=found.run_id,
            thread_id=found.thread_id,
            author=found.author,
            title=found.title,
            kind=found.kind,
            type_id=found.type_id,
            type_version=found.type_version,
            changed=found.changed or [],
            sources=sources,
            page=page,
            facts=facts,
            theme=theme,
            created_at=found.created_at or found.updated_at,
            closed=found.closed_at is not None,
            parts=parts,
        )

    async def version_now(self, file_id: str, maker: str) -> int | None:
        """The number people see of the item's newest version."""
        i = written_items
        async with self.tx() as c:
            return (await c.execute(sa.select(i.c.version).where(*_mine(i, file_id, maker)))).scalar()

    async def state(self, file_id: str, maker: str) -> ItemState | None:
        """The item's newest revision, its kind, whether it is deleted and whether a hold is on it."""
        i, h = written_items, file_legal_holds
        on_hold = sa.exists().where(
            h.c.tenant_id == isolation.tenant(), h.c.file_id == file_id, h.c.released_at.is_(None), team_visible(h)
        )
        q = sa.select(
            i.c.revision, i.c.version, i.c.kind, i.c.deleted_at, i.c.purge_after,
            sa.case((on_hold, 1), else_=0).label("held"),
        ).where(*_mine(i, file_id, maker))  # fmt: skip
        async with self.tx() as c:
            found = await rows(c, q, ItemState)
        return found[0] if found else None

    async def delete(
        self, file_id: str, maker: str, *, at: datetime, until: datetime
    ) -> Literal["held", "done", "gone"]:
        """Marks the item deleted, to be removed after `until`. "held", changing nothing, under a legal hold."""
        i, h = written_items, file_legal_holds
        async with self.tx() as c:
            if not await self._held(c, file_id):
                return "gone"
            held = sa.select(h.c.id).where(
                h.c.tenant_id == isolation.tenant(), h.c.file_id == file_id, h.c.released_at.is_(None), team_visible(h)
            )
            if (await c.execute(held)).first() is not None:
                return "held"
            mark = sa.update(i).where(*_mine(i, file_id, maker), i.c.deleted_at.is_(None))
            marked = await c.execute(mark.values(deleted_at=at, purge_after=until))
        return "done" if marked.rowcount > 0 else "gone"

    async def bring_back(self, file_id: str, maker: str) -> None:
        """Takes the mark off an item that has not been removed; the file's row is held, as the removal holds it."""
        i = written_items
        async with self.tx() as c:
            if await self._held(c, file_id):
                back = sa.update(i).where(*_mine(i, file_id, maker), i.c.purge_after.is_not(None))
                await c.execute(back.values(deleted_at=None, purge_after=None))

    async def turn_versions(
        self, maker: str, turn_ids: Sequence[str], *, team: str, item_id: str | None = None
    ) -> list[TurnVersion]:
        """The versions the replies in `turn_ids` wrote in the maker's items in the team, or in one of them, each
        reply's together and oldest first, its undos among them."""
        v, i, t = written_versions, written_items, written_threads
        item = sa.and_(i.c.tenant_id == v.c.tenant_id, i.c.id == v.c.item_id, i.c.maker_id == maker)
        chat = sa.and_(
            t.c.tenant_id == v.c.tenant_id,
            t.c.item_id == v.c.item_id,
            t.c.thread_id == v.c.thread_id,
            t.c.maker_id == maker,
            team_visible(t),
        )
        q = (
            sa.select(
                v.c.item_id,
                v.c.turn_id,
                v.c.number,
                v.c.first_rev,
                v.c.last_rev,
                v.c.author_kind,
                v.c.changes,
                i.c.kind,
                i.c.title,
                i.c.deleted_at,
                t.c.number.label("chat_number"),
            )
            .select_from(v.join(i, item).outerjoin(t, chat))
            .where(
                v.c.tenant_id == isolation.tenant(),
                v.c.maker_id == maker,
                team_visible(v),
                team_visible(i),
                i.c.team == team,
                v.c.turn_id.in_(turn_ids),
            )
            .order_by(v.c.turn_id, v.c.item_id, v.c.number)
        )
        if item_id is not None:
            q = q.where(v.c.item_id == item_id)
        async with self.tx() as c:
            return await rows(c, q, TurnVersion)

    async def part_rows(self, maker: str, wanted: Mapping[str, Collection[str]]) -> dict[str, list[UnitRow]]:
        """For each item in `wanted`, the rows its parts read from now and every row of the ids named for it, ended
        ones included: what a reply's changes are judged and shown by."""
        u = written_units
        ids = sorted({uid for named in wanted.values() for uid in named})
        found: dict[str, dict[tuple[str, int], UnitRow]] = {item: {} for item in wanted}
        async with self.tx() as c:
            for start in range(0, len(ids), _BATCH):
                q = sa.select(
                    u.c.item_id,
                    u.c.unit_id,
                    u.c.from_rev,
                    u.c.to_rev,
                    u.c.parent_id,
                    u.c.slot,
                    u.c.pos,
                    u.c.kind,
                    u.c.body,
                    u.c.body_hash,
                ).where(
                    u.c.tenant_id == isolation.tenant(),
                    u.c.item_id.in_(list(wanted)),
                    u.c.maker_id == maker,
                    team_visible(u),
                    sa.or_(u.c.to_rev == 0, u.c.unit_id.in_(ids[start : start + _BATCH])),
                    u.c.unit_id != _SOURCES,
                )
                for row in await rows(c, q, _ItemRow):
                    found[row.item_id][row.unit_id, row.from_rev] = row
        return {item: list(held.values()) for item, held in found.items()}

    async def writers(self, file_id: str, maker: str) -> list[LaterVersion]:
        """Who wrote each version of the item, and which parts, oldest first."""
        v = written_versions
        q = (
            sa.select(v.c.number, v.c.turn_id, v.c.author_kind, v.c.changes)
            .where(*_mine(v, file_id, maker))
            .order_by(v.c.number)
        )
        async with self.tx() as c:
            return await rows(c, q, LaterVersion)

    async def numbered(self, file_id: str, maker: str, number: int) -> RevisionRow | None:
        """The last revision of the version people see as `number`."""
        v = written_versions
        q = sa.select(v.c.last_rev).where(*_mine(v, file_id, maker), v.c.number == number)
        async with self.tx() as c:
            last = (await c.execute(q)).scalar()
        return None if last is None else await self.revision(file_id, maker, last)

    async def _read(
        self, c: AsyncConnection, file_id: str, maker: str, rev: int
    ) -> tuple[list[Part], Sources, Part | None, dict[str, Part], Part | None]:
        """The item's parts in order, its sources, page settings, facts and look, as revision `rev` left them."""
        u = written_units
        q = sa.select(u.c.unit_id, u.c.parent_id, u.c.slot, u.c.pos, u.c.body).where(
            *_mine(u, file_id, maker), u.c.from_rev <= rev, sa.or_(u.c.to_rev == 0, u.c.to_rev > rev)
        )
        inner: dict[str, list[Any]] = {}
        out: list[Part] = []
        sources: Sources = []
        page: Part | None = None
        facts: dict[str, Part] = {}
        theme: Part | None = None
        for row in sorted((await c.execute(q)).all(), key=lambda r: r.pos):
            if row.unit_id == _SOURCES:
                sources = cast(Sources, row.body)
            elif row.unit_id == _PAGE:
                page = dict(row.body)
            elif row.unit_id == _THEME:
                theme = dict(row.body)
            elif row.unit_id.startswith(_FACT):
                facts[row.unit_id.removeprefix(_FACT)] = dict(row.body)
            elif row.parent_id:
                inner.setdefault(row.parent_id, []).append(row)
            else:
                out.append(dict(row.body))
        whole: list[Part] = []
        for part in out:
            whole.append(part)
            held = inner.get(str(part["id"]), [])
            if part["kind"] == "slide":
                part["elements"] = [row.body for row in held]
            elif part["kind"] == "columns":
                # In reading order: each column whole, from the left.
                held = sorted(held, key=lambda row: (row.slot, row.pos))
                whole += [{**row.body, "parent": row.parent_id, "column": row.slot} for row in held]
        return whole, sources, page, facts, theme

    async def versions(self, file_id: str, maker: str, params: ListParams) -> ListPage:
        """The item's versions, the newest first."""
        v = written_versions
        q = sa.select(
            v.c.number,
            v.c.updated_at,
            v.c.author_kind,
            v.c.turn_id,
            v.c.thread_id,
            v.c.also_by_person,
            v.c.line,
            v.c.changes,
        ).where(*_mine(v, file_id, maker))
        async with self.tx() as c:
            return await list_page(c, q, params, default_sort=v.c.number.desc())

    async def restored(self, maker: str, ids: Sequence[str]) -> dict[str, int]:
        """The number of each item's newest restore; an item never restored is left out."""
        v = written_versions
        q = (
            sa.select(v.c.item_id, sa.func.max(v.c.number))
            .where(
                v.c.tenant_id == isolation.tenant(),
                v.c.maker_id == maker,
                v.c.item_id.in_(list(ids)),
                v.c.author_kind == "restore",
                team_visible(v),
            )
            .group_by(v.c.item_id)
        )
        async with self.tx() as c:
            return {str(item): int(number) for item, number in (await c.execute(q)).all()}

    async def later(self, file_id: str, maker: str, after: int) -> list[Later]:
        """Each save after revision `after`, oldest first."""
        s = written_saves
        q = sa.select(
            s.c.rev.label("version"), s.c.number, s.c.turn_id, s.c.sitting_id, s.c.author, s.c.request_hash,
            s.c.changed, s.c.touched,
        ).where(*_mine(s, file_id, maker), s.c.rev > after)  # fmt: skip
        async with self.tx() as c:
            return await rows(c, q.order_by(s.c.rev), Later)

    async def close(self, file_id: str, maker: str, number: int) -> bool:
        """Marks the version so that no later save joins it; False when there is no such version. The file's row is
        held, so a save composing meanwhile finds the mark."""
        v = written_versions
        mark = sa.update(v).where(*_mine(v, file_id, maker), v.c.number == number)
        async with self.tx() as c:
            await self._held(c, file_id)
            return (await c.execute(mark.values(closed_at=sa.func.coalesce(v.c.closed_at, db_now())))).rowcount > 0

    async def summaries(
        self,
        team: str,
        params: ListParams,
        *,
        maker: str,
        kinds: Sequence[str] | None = None,
        deleted: bool = False,
    ) -> ListPage:
        """The maker's items in the team at their newest revision, the last written first; `search` matches the
        title. `deleted` gives the ones that can still be brought back, the last deleted first."""
        i = written_items
        q = sa.select(i.c.id, i.c.kind, i.c.title, i.c.revision, i.c.version, i.c.updated_at, i.c.preview).where(
            i.c.tenant_id == isolation.tenant(),
            i.c.team == team,
            i.c.maker_id == maker,
            i.c.purge_after.is_not(None) if deleted else i.c.deleted_at.is_(None),
            team_visible(i),
        )
        if deleted:
            q = q.add_columns(i.c.purge_after.label("restorable_until"))
        if kinds:
            q = q.where(i.c.kind.in_(list(kinds)))
        async with self.tx() as c:
            first = i.c.deleted_at.desc() if deleted else i.c.updated_at.desc()
            return await list_page(c, q, params, search=[i.c.title], default_sort=first)

    async def reserved_of(self, ids: Sequence[str], maker: str) -> list[ReservedRow]:
        """The facts and the look each of these items holds now."""
        u = written_units
        if not ids:
            return []
        q = sa.select(u.c.item_id, u.c.unit_id, u.c.body).where(
            u.c.tenant_id == isolation.tenant(),
            u.c.item_id.in_(list(ids)),
            u.c.maker_id == maker,
            u.c.to_rev == 0,
            u.c.kind.in_((_FACT_KIND, _THEME)),
            team_visible(u),
        )
        async with self.tx() as c:
            return await rows(c, q, ReservedRow)

    async def create(
        self,
        new: NewUpload,
        save: Save,
        *,
        title: str,
        kind: str,
        type_id: str | None,
        type_version: int | None,
        pictures: Sequence[str],
        claim: UploadClaim | None = None,
    ) -> tuple[str, str] | None:
        """A new item: its file row and revision 1. Its source key is its own id and it claims no digest, so two with
        the same content stay two files. `claim` is its Idempotency-Key: when another file holds it, nothing is written
        and (that file's id, its request hash) is answered."""
        row = {**new, "source_scope": "written", "source_key_hash": new["id"], "digest": save.digest}
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    if claim is not None:
                        await c.execute(
                            sa.insert(file_idempotency).values(
                                tenant_id=new["tenant_id"],
                                key_hash=claim["key_hash"],
                                request_hash=claim["request_hash"],
                                file_id=new["id"],
                                created_at=new["uploaded_at"],
                            )
                        )
                    await c.execute(sa.insert(files).values(scan_engine="server", scan_at=save.at, **row))
            except IntegrityError:
                held = await held_claim(c, claim["key_hash"]) if claim is not None else None
                if held is None:
                    raise
                return held
            await c.execute(
                sa.insert(written_items).values(
                    id=save.file_id,
                    tenant_id=isolation.tenant(),
                    team=save.team,
                    maker_id=save.maker_id,
                    kind=kind,
                    title=title,
                    revision=1,
                    version=1,
                    bytes=save.size,
                    parts=len(save.after),
                    preview=save.preview,
                    format=FORMAT,
                    type_id=type_id,
                    type_version=type_version,
                    created_at=save.at,
                    updated_at=save.at,
                )
            )
            await self._write(c, save, {})
            if save.thread_id is not None:
                await self._number(c, save)
            await self._show(c, save, pictures)
        return None

    async def append(self, save: Save, *, pictures: Sequence[str], sensitivity: str) -> bool:
        """Writes `save` when the one before it is still the newest; False, writing nothing, when another writer got
        there first or the item is gone. `sensitivity` is the file's level with this save's sources."""
        i, v, u = written_items, written_versions, written_units
        async with self.tx() as c:
            if not await self._held(c, save.file_id):
                return False
            item = sa.select(i.c.revision).where(*_mine(i, save.file_id, save.maker_id), i.c.deleted_at.is_(None))
            if (await c.execute(locked(item, i))).scalar() != save.rev - 1:
                return False
            ours = (*_mine(v, save.file_id, save.maker_id), v.c.number == save.number)
            h = file_legal_holds
            on_hold = sa.exists().where(
                h.c.tenant_id == isolation.tenant(), h.c.file_id == save.file_id, h.c.released_at.is_(None)
            )
            opened = sa.select(v.c.closed_at, v.c.changes, v.c.first_rev, sa.case((on_hold, 1), else_=0).label("held"))
            version = (await c.execute(opened.where(*ours))).first()
            # Closed since this save was composed: it is composed again, as a version of its own.
            if version is not None and version.closed_at is not None:
                return False
            heads = sa.select(
                u.c.unit_id, u.c.from_rev, u.c.parent_id, u.c.slot, u.c.pos, u.c.body_hash, u.c.written_by
            ).where(*_mine(u, save.file_id, save.maker_id), u.c.to_rev == 0)
            held = {h.unit_id: h for h in await rows(c, heads, _Head)}
            changes = await self._write(
                c,
                save,
                held,
                cast(Part | None, version.changes) if version else None,
                # Rows added since this revision may be written over; on a held item none may.
                since=version.first_rev if version and not version.held else None,
            )
            await c.execute(
                sa.update(i)
                .where(*_mine(i, save.file_id, save.maker_id))
                .values(
                    revision=save.rev,
                    version=save.number,
                    bytes=save.size,
                    parts=len(save.after),
                    preview=save.preview,
                    updated_at=save.at,
                )
            )
            if version is not None:
                await c.execute(
                    sa.update(v)
                    .where(*ours)
                    .values(last_rev=save.rev, run_id=save.run_id, updated_at=save.at, changes=changes)
                )
            await self._show(c, save, pictures)
            f = files
            await c.execute(
                sa.update(f)
                .where(f.c.tenant_id == isolation.tenant(), f.c.id == save.file_id, team_visible(f))
                .values(
                    size=save.size,
                    declared_size=save.size,
                    digest=save.digest,
                    version_count=save.rev,
                    sensitivity=sensitivity,
                )
            )
        return True

    @staticmethod
    async def _held(c: AsyncConnection, file_id: str) -> bool:
        """Takes the file's row, which every writer takes before the item's, as a delete does."""
        f = files
        held = sa.select(f.c.id).where(f.c.tenant_id == isolation.tenant(), f.c.id == file_id, team_visible(f))
        return (await c.execute(locked(held, f))).first() is not None

    async def _write(
        self,
        c: AsyncConnection,
        save: Save,
        held: dict[str, _Head],
        changes: Part | None = None,
        *,
        since: int | None = None,
    ) -> Part:
        """Writes this save's parts and records the save. A part's row is written over when this writer added it
        at revision `since` or later, keeping the revision it reads from; any other is ended and a row added. A
        version that begins here is added; `changes` is what one already open holds, and the answer is that with
        this save's parts."""
        u = written_units
        units = _units(save.after, save.sources, save.page, save.facts, save.theme)
        pos = _placed(units, held)
        hashes = {x.unit_id: _hash(x.body) for x in units}
        new = [
            x
            for x in units
            if (h := held.get(x.unit_id)) is None
            or (h.parent_id, h.slot, h.pos, h.body_hash) != (x.parent_id, x.slot, pos[x.unit_id], hashes[x.unit_id])
        ]
        ids = {x.unit_id for x in units}
        writer = (save.turn_id or save.sitting_id or save.author)[:320]
        over = {
            x.unit_id: h.from_rev
            for x in new
            if since is not None
            and (h := held.get(x.unit_id)) is not None
            and h.written_by == writer
            and h.from_rev >= since
        }
        added = [x for x in new if x.unit_id not in over]
        ended = [uid for uid in held if uid not in ids] + [x.unit_id for x in added if x.unit_id in held]
        for start in range(0, len(ended), _BATCH):
            await c.execute(
                sa.update(u)
                .where(*_mine(u, save.file_id, save.maker_id), u.c.to_rev == 0)
                .where(u.c.unit_id.in_(ended[start : start + _BATCH]))
                .values(to_rev=save.rev)
            )
        row = {"tenant_id": isolation.tenant(), "team": save.team, "maker_id": save.maker_id, "item_id": save.file_id}
        if over:
            rewrite = (
                sa.update(u)
                .where(*_mine(u, save.file_id, save.maker_id), u.c.to_rev == 0)
                .where(u.c.unit_id == sa.bindparam("of"))
                .values(
                    parent_id=sa.bindparam("parent"),
                    slot=sa.bindparam("column"),
                    pos=sa.bindparam("key"),
                    kind=sa.bindparam("is"),
                    body=sa.bindparam("says"),
                    body_hash=sa.bindparam("hash"),
                )
            )
            await c.execute(
                rewrite,
                [
                    {
                        "of": x.unit_id,
                        "parent": x.parent_id,
                        "column": x.slot,
                        "key": pos[x.unit_id],
                        "is": x.kind,
                        "says": x.body,
                        "hash": hashes[x.unit_id],
                    }
                    for x in new
                    if x.unit_id in over
                ],
            )
        if added:
            await c.execute(
                sa.insert(u),
                [
                    {
                        **row,
                        "unit_id": x.unit_id,
                        "from_rev": save.rev,
                        "to_rev": 0,
                        "written_by": writer,
                        "parent_id": x.parent_id,
                        "slot": x.slot,
                        "pos": pos[x.unit_id],
                        "kind": x.kind,
                        "body": x.body,
                        "body_hash": hashes[x.unit_id],
                    }
                    for x in added
                ],
            )
        merged = dict(changes or {})
        for uid in dict.fromkeys([*ended, *(x.unit_id for x in new)]):
            if uid == _SOURCES:
                continue
            first = cast(Part, merged.get(uid) or {"before": held[uid].from_rev if uid in held else None})
            merged[uid] = {"before": first["before"], "after": over.get(uid, save.rev) if uid in ids else None}
        if changes is None:
            await c.execute(
                sa.insert(written_versions).values(
                    **row,
                    number=save.number,
                    first_rev=save.rev,
                    last_rev=save.rev,
                    turn_id=save.turn_id,
                    sitting_id=save.sitting_id,
                    run_id=save.run_id,
                    thread_id=save.thread_id,
                    author=save.author,
                    # Only the assistant's document tools write in a chat turn.
                    author_kind=save.press or ("assistant" if save.turn_id else "person"),
                    closed_at=save.at if save.press else None,
                    also_by_person=False,
                    line=save.line,
                    changes=merged,
                    created_at=save.at,
                    updated_at=save.at,
                )
            )
        await c.execute(
            sa.insert(written_saves).values(
                **row,
                rev=save.rev,
                number=save.number,
                author=save.author,
                turn_id=save.turn_id,
                sitting_id=save.sitting_id,
                request_hash=save.request_hash,
                changed=save.changed,
                touched=save.touched,
                created_at=save.at,
            )
        )
        if max(map(len, pos.values()), default=0) > POS_MAX:
            await self._spread(c, save.file_id, save.maker_id)
        return merged

    async def _spread(self, c: AsyncConnection, file_id: str, maker: str) -> None:
        """Gives every stored row of the item, ended ones too, a short order key, keeping the order. No save and no
        version: the item reads at every revision as it did."""
        u = written_units
        q = sa.select(u.c.unit_id, u.c.from_rev, u.c.parent_id, u.c.pos).where(*_mine(u, file_id, maker))
        found = (await c.execute(q)).all()
        groups: dict[str, set[str]] = {}
        for r in found:
            groups.setdefault(r.parent_id, set()).add(r.pos)
        short = {
            parent: dict(zip(sorted(keys), _between("", None, len(keys)), strict=True))
            for parent, keys in groups.items()
        }
        one = (
            sa.update(u)
            .where(*_mine(u, file_id, maker))
            .where(u.c.unit_id == sa.bindparam("of"), u.c.from_rev == sa.bindparam("since"))
            .values(pos=sa.bindparam("key"))
        )
        await c.execute(one, [{"of": r.unit_id, "since": r.from_rev, "key": short[r.parent_id][r.pos]} for r in found])

    async def _number(self, c: AsyncConnection, save: Save) -> None:
        """The next number for this chat's items of this person."""
        t = written_threads
        tenant = isolation.tenant()
        last = sa.select(sa.func.max(t.c.number)).where(
            t.c.tenant_id == tenant,
            t.c.team == save.team,
            t.c.thread_id == save.thread_id,
            t.c.maker_id == save.maker_id,
            team_visible(t),
        )
        for attempt in range(10):
            number = ((await c.execute(last)).scalar() or 0) + 1
            try:
                async with self.attempt(c):
                    await c.execute(
                        sa.insert(t).values(
                            tenant_id=tenant,
                            thread_id=save.thread_id,
                            item_id=save.file_id,
                            team=save.team,
                            maker_id=save.maker_id,
                            number=number,
                            created_at=save.at,
                        )
                    )
            except IntegrityError:
                if attempt == 9:
                    raise
            else:
                return

    @staticmethod
    async def _show(c: AsyncConnection, save: Save, pictures: Sequence[str]) -> None:
        """Holds the pictures the newest revision shows, and only those, so none is deleted while an item needs
        it. An earlier revision holds none."""
        r, tenant = file_references, isolation.tenant()
        mine = (r.c.tenant_id == tenant, r.c.ref_type == WRITTEN_REFERENCE, r.c.ref_id == save.file_id)
        held = {str(x[0]) for x in await c.execute(sa.select(r.c.file_id).where(*mine, team_visible(r)))}
        dropped = sorted(held - set(pictures))
        for start in range(0, len(dropped), _BATCH):
            await c.execute(sa.delete(r).where(*mine, r.c.file_id.in_(dropped[start : start + _BATCH])))
        if added := [x for x in pictures if x not in held]:
            shared: dict[str, str | datetime] = {
                "ref_type": WRITTEN_REFERENCE,
                "ref_id": save.file_id,
                "tenant_id": tenant,
                "team": save.team,
                "owner_service": "files",
                # The title is the maker's alone, and "used by" lists are not.
                "name": "A document",
                "added_at": save.at,
            }
            await c.execute(sa.insert(r), [{**shared, "file_id": x} for x in added])
