# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What one reply changed in the caller's own items, and its undo. A reply is every version that carries its id, an
undo of it aside: typing while it writes opens a version of the person's own, so one reply can be several. After an
undo, only what the reply writes from then on can be undone.

A card and the undo itself are judged by one function, so Undo is not offered and then refused for a reason already
known. A picture that can no longer be read is found only on the press."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from itertools import groupby
from typing import Literal, cast

from pydantic import JsonValue, TypeAdapter, ValidationError
from pydantic.alias_generators import to_snake

from ops_contracts import pieces as p
from ops_document_model.places import to_fill
from ops_files.service import FileMissingError
from ops_files.store import RevisionRow
from ops_files.store.written import LaterVersion, TurnVersion, UnitRow
from ops_files.tenant_files import Who
from ops_files.written import (
    _ATTEMPTS,  # pyright: ignore[reportPrivateUsage]
    Sources,
    WrittenItems,
    _allows,  # pyright: ignore[reportPrivateUsage]
    _every,  # pyright: ignore[reportPrivateUsage]
    _fact_parts,  # pyright: ignore[reportPrivateUsage]
    _facts,  # pyright: ignore[reportPrivateUsage]
    _others,  # pyright: ignore[reportPrivateUsage]
    _page,  # pyright: ignore[reportPrivateUsage]
    _page_part,  # pyright: ignore[reportPrivateUsage]
    _parts,  # pyright: ignore[reportPrivateUsage]
    _sourced,  # pyright: ignore[reportPrivateUsage]
    _theme_parts,  # pyright: ignore[reportPrivateUsage]
    whole,
)
from ops_files.written_edits import Edited, _ids  # pyright: ignore[reportPrivateUsage]
from ops_files.written_models import (
    ChangedDetails,
    ChangeKind,
    PartChange,
    RestoreIn,
    Turn,
    TurnAllowed,
    TurnChanges,
    TurnItem,
    VersionRow,
    WrittenBase,
    WrittenRestored,
    WrittenTurns,
    WrittenUndone,
)
from ops_service_kit.errors import Conflict, NotFound, Unprocessable
from ops_service_kit.http import ListResult
from ops_service_kit.listing import ListParams
from ops_store import isolation

# The replies one call may ask about.
MAX_TURNS = 50

_PART: TypeAdapter[p.Part] = TypeAdapter(p.Part)
# The most columns a block has.
COLUMNS_MOST = 3

# Each part's row before the reply and as the reply left it, named by the save it was added at; None where there is no
# such row.
type Net = dict[str, tuple[int | None, int | None]]
type Flat = dict[str, JsonValue]
# A list parts stand in: the columns block and the column, or ('', 0) for the item's own.
type Place = tuple[str, int]


def _net(versions: Sequence[TurnVersion]) -> Net:
    """What the reply's versions, oldest first, came to. A part it added and removed again is not in it."""
    out: Net = {}
    for version in versions:
        for uid, change in version.changes.items():
            before = out[uid][0] if uid in out else change["before"]
            out[uid] = (before, change["after"])
    return {uid: rows for uid, rows in out.items() if rows != (None, None)}


@dataclass
class _Reply:
    # Every version the reply wrote, and those no undo has put back, oldest first.
    own: list[TurnVersion]
    live: list[TurnVersion]
    # The newest undo, while nothing the reply wrote stands after it: what a redo puts back.
    undid: list[TurnVersion]

    @property
    def made(self) -> bool:
        return self.own[0].number == 1

    @property
    def undone(self) -> bool:
        return not self.live


def _reply(versions: Sequence[TurnVersion]) -> _Reply | None:
    """One reply's versions of one item, its undos among them; None when it wrote none."""
    own = [v for v in versions if v.author_kind != "undo"]
    if not own:
        return None
    undos = [v for v in versions if v.author_kind == "undo"]
    undone_at = max((v.number for v in undos), default=0)
    live = [v for v in own if v.number > undone_at]
    return _Reply(own=own, live=live, undid=[] if live else [v for v in undos if v.number == undone_at])


def _brought_back(reply: _Reply, restored: int, rows: Sequence[UnitRow]) -> _Reply:
    """The reply as standing again when a restore later than its undo brought back everything it wrote."""
    if not reply.undid or restored < reply.undid[0].number or isinstance(_judge(reply.own, rows), set):
        return reply
    return _Reply(own=reply.own, live=reply.own, undid=[])


def _restored(now: Edited, then: Edited) -> Edited:
    """`then` as the save that turns `now` into it, naming what that writes and removes."""
    was, to = ({str(x.id): x for x in item.pieces} for item in (now, then))
    held = [i for i in was if i in to]
    kept = [i for i in to if i in was]
    blocks = SequenceMatcher(None, held, kept, autojunk=False).get_matching_blocks()
    staying = {held[m.a + k] for m in blocks for k in range(m.size)}
    changed = [i for i, x in to.items() if i not in was or i not in staying or was[i].wire() != x.wire()]
    changed += [i for i in was if i not in to]
    then.touched = {mark for i in changed for x in (was.get(i), to.get(i)) if x is not None for mark in _ids(x)}
    if then.page != now.page:
        names = [n for n in type(then.page).model_fields if getattr(then.page, n) != getattr(now.page, n)]
        then.touched.update(f"page/{name}" for name in names)
        changed.append("page")
    for name in sorted({*now.facts, *then.facts}):
        if now.facts.get(name) != then.facts.get(name):
            then.touched.add(f"field.{name}")
            changed.append(f"field.{name}")
    looks = [_flat(dict(item.theme or {})) for item in (now, then)]
    if marks := [k for k in {*looks[0], *looks[1]} if looks[0].get(k) != looks[1].get(k)]:
        then.touched.update(f"theme/{name}" for name in marks)
        changed.append("theme")
    then.changed = dict.fromkeys(changed)
    return then


@dataclass
class _Plan:
    """What an undo does to each part, with the row it goes back to."""

    drop: set[str]
    content: dict[str, UnitRow]
    moved: dict[str, UnitRow]
    back: dict[str, UnitRow]
    # The page, the look and facts as they are to be; None where nothing is left of one.
    settings: dict[str, Flat | None]
    # The marks of the settings put back, as a later writer meets them.
    marks: set[str]

    @property
    def changed(self) -> list[str]:
        return list(dict.fromkeys([*self.drop, *self.content, *self.moved, *self.back, *self.settings]))


def _is_setting(uid: str) -> bool:
    return uid in ("page", "theme") or uid.startswith("field.")


# The settings kept one level down, each judged on its own.
_NESTED = ("margins", "colors")


def _flat(body: Flat) -> Flat:
    out: Flat = {}
    for key, value in body.items():
        if key in _NESTED and isinstance(value, dict):
            out |= {f"{key}.{inner}": held for inner, held in value.items()}
        else:
            out[key] = value
    return out


def _unflat(held: Flat) -> Flat:
    out: Flat = {}
    for key, value in held.items():
        group, _, inner = key.partition(".")
        if inner:
            nested = out.setdefault(group, {})
            assert isinstance(nested, dict)
            nested[inner] = value
        else:
            out[key] = value
    return out


def _mark(uid: str, key: str) -> str:
    if uid == "page":
        return f"page/{to_snake(key.partition('.')[0])}"
    return f"theme/{key}" if uid == "theme" else uid


class _Absent:
    """A setting that is not there, which null is not."""


def _setting(
    uid: str, live: Sequence[TurnVersion], held: dict[tuple[str, int], UnitRow], now: UnitRow | None
) -> tuple[Flat | None, set[str]] | None:
    """What the page, the look or a fact reads as with the reply's own settings put back, and which those were; None
    when one of them no longer reads as the reply left it."""
    default = _page(None).wire() if uid == "page" else {}

    def read(rev: int | None) -> Flat:
        return _flat(default if rev is None else held[uid, rev].body)

    was: dict[str, JsonValue | _Absent] = {}
    left: dict[str, JsonValue | _Absent] = {}
    # Absent and null are told apart from a value by this.
    gone = _Absent()
    removed = False
    for version in live:
        change = version.changes.get(uid)
        if change is None:
            continue
        before, after = read(change["before"]), read(change["after"])
        removed = change["after"] is None
        # A setting the reply had written reads the same when it writes again, or someone wrote it in between.
        if any(before.get(key, gone) != left[key] for key in left):
            return None
        for key in {*before, *after}:
            if before.get(key, gone) != after.get(key, gone):
                was.setdefault(key, before.get(key, gone))
                left[key] = after.get(key, gone)
    current = read(None) if now is None else _flat(now.body)
    if removed and now is not None:
        return None
    if any(current.get(key, gone) != value for key, value in left.items()):
        return None
    for key, value in was.items():
        if isinstance(value, _Absent):
            current.pop(key, None)
        else:
            current[key] = value
    return _unflat(current) or None, {_mark(uid, key) for key in was}


def _same(a: UnitRow | None, b: UnitRow | None) -> bool:
    if a is None or b is None:
        return a is b
    return (a.body_hash, a.parent_id, a.slot, a.pos) == (b.body_hash, b.parent_id, b.slot, b.pos)


def _placed_at(row: UnitRow) -> tuple[str, int, str]:
    return row.parent_id, row.slot, row.pos


def _between(live: Sequence[TurnVersion], net: Net, held: dict[tuple[str, int], UnitRow]) -> set[str]:
    """The parts that someone else wrote between two of the reply's writes of them."""
    out: set[str] = set()
    left: dict[str, int | None] = {}
    for version in live:
        for uid, change in version.changes.items():
            if uid not in net or _is_setting(uid):
                continue
            before = change["before"]
            if uid in left and not _same(
                None if left[uid] is None else held.get((uid, left[uid] or 0)),
                None if before is None else held.get((uid, before)),
            ):
                out.add(uid)
            left[uid] = change["after"]
    return out


def _put_in(uid: str, block: str, net: Net, held: dict[tuple[str, int], UnitRow]) -> bool:
    """Whether the reply added this part, or moved it into the columns `block`."""
    if uid not in net:
        return False
    before, after = net[uid]
    if before is None:
        return True
    return after is not None and held[uid, before].parent_id != block and held[uid, after].parent_id == block


def _judge(live: Sequence[TurnVersion], rows: Sequence[UnitRow]) -> _Plan | set[str]:
    """What undoing `live` does; else the ids that no longer read as the reply left them, which refuses all of it."""
    net = _net(live)
    held = {(row.unit_id, row.from_rev): row for row in rows}
    current = {row.unit_id: row for row in rows if row.to_rev == 0}
    plan = _Plan(drop=set(), content={}, moved={}, back={}, settings={}, marks=set())
    blocked = _between(live, net, held)
    holds: dict[str, list[str]] = {}
    for x in current.values():
        holds.setdefault(x.parent_id, []).append(x.unit_id)
    for uid, (before, after) in net.items():
        if _is_setting(uid):
            found = _setting(uid, live, held, current.get(uid))
            if found is None:
                blocked.add(uid)
            else:
                plan.settings[uid], marks = found
                plan.marks |= marks
            continue
        was = None if before is None else held[uid, before]
        left = None if after is None else held[uid, after]
        now = current.get(uid)
        if was is None:
            assert left is not None
            if now is None or not _same(now, left):
                blocked.add(uid)
            # Columns or a slide the reply added go only while they hold nothing but what it put or moved there.
            if left.kind in ("columns", "slide") and any(not _put_in(x, uid, net, held) for x in holds.get(uid, [])):
                blocked.add(uid)
            plan.drop.add(uid)
        elif left is None:
            if now is not None:
                blocked.add(uid)
            plan.back[uid] = was
        else:
            if was.body_hash != left.body_hash:
                if now is None or now.body_hash != left.body_hash:
                    blocked.add(uid)
                plan.content[uid] = was
            if _placed_at(was) != _placed_at(left):
                if now is None or _placed_at(now) != _placed_at(left):
                    blocked.add(uid)
                plan.moved[uid] = was
    return blocked | _broken(plan, current) or plan


def _broken(plan: _Plan, current: dict[str, UnitRow]) -> set[str]:
    """The parts whose return would break a rule of the item: columns that are gone, a column too full, a second
    cover."""
    out: set[str] = set()
    returning = {**plan.moved, **plan.back}
    staying = {uid: row for uid, row in current.items() if uid not in plan.drop}
    slides = {uid for uid, row in {**staying, **plan.back}.items() if row.kind == "slide"}
    count: dict[Place, int] = {}
    for uid, row in staying.items():
        if row.parent_id and row.parent_id != uid and uid not in plan.moved:
            count[row.parent_id, row.slot] = count.get((row.parent_id, row.slot), 0) + 1
    for uid, row in returning.items():
        if row.parent_id:
            if row.parent_id not in staying and row.parent_id not in plan.back:
                out.add(uid)
            count[row.parent_id, row.slot] = count.get((row.parent_id, row.slot), 0) + 1
            if row.parent_id not in slides and count[row.parent_id, row.slot] > p.COLUMN_PARTS_MAX:
                out.add(uid)
    covered = any(row.kind == "cover" for row in staying.values())
    out |= {uid for uid, row in plan.back.items() if row.kind == "cover" and covered}
    return out


def _line(author_kind: str, number: int, kind: str, parts: int) -> str:
    if number == 1:
        return f"New {kind}"
    if author_kind in ("undo", "redo"):
        return "Undid a reply" if author_kind == "undo" else "Redid a reply"
    return f"{parts} part{'' if parts == 1 else 's'} changed"


def _later_reply(turn: str, history: Sequence[LaterVersion], blocked: set[str]) -> str | None:
    """The reply to undo first, when undoing replies, newest first, is enough to clear `blocked`: the one that can
    be undone now. None when a person wrote over what would have to be undone, or two replies wrote one part turn
    and turn about, so that neither can be undone. `history` is every version of the item, oldest first."""
    standing: list[tuple[str | None, set[str]]] = []
    for v in history:
        writer = v.turn_id if v.author_kind in ("assistant", "undo", "redo") else None
        if writer and v.author_kind in ("undo", "redo"):
            standing = [w for w in standing if w[0] != writer]
        # Undone, another reply wrote nothing; this one's newest undo is what a redo takes back.
        if v.author_kind != "undo" or writer == turn:
            standing.append((writer, set(v.changes)))
    parts: dict[str, list[str | None]] = {}
    for writer, changed in standing:
        for part in changed:
            parts.setdefault(part, []).append(writer)
    wrote: dict[str | None, set[str]] = {}
    for writer, changed in standing:
        wrote.setdefault(writer, set()).update(changed)

    def over(writer: str | None, part: str) -> set[str | None]:
        """Who wrote `part` after `writer` first did."""
        by = parts.get(part, [])
        return set(by[by.index(writer) + 1 :]) - {writer} if writer in by else set()

    needed: set[str | None] = set()
    for part in blocked:
        if not (found := over(turn, part)):
            return None
        needed |= found
    waiting = list(needed)
    while waiting:
        if (writer := waiting.pop()) is None or writer == turn:
            return None
        for part in wrote[writer]:
            new = over(writer, part) - needed
            needed |= new
            waiting.extend(new)
    newest = [writer for writer, _ in reversed(standing) if writer in needed]
    undone: set[str | None] = set()
    first: str | None = None
    while needed - undone:
        free = next((w for w in newest if w not in undone and all(over(w, x) <= undone for x in wrote[w])), None)
        if free is None:
            return None
        undone.add(free)
        first = first or free
    return first


def _off(code: str, reason: str, later: str | None) -> TurnAllowed:
    if later:
        reason = "A later reply changed the same things."
    return TurnAllowed(ok=False, code=code, reason=reason, later_turn_id=later)


def _allowed(who: Who, reply: _Reply, judged: _Plan | set[str] | None, later: str | None) -> TurnAllowed:
    """`judged` is None only where the reply made the item or was undone, which is answered first."""
    if not _allows(who, "edit"):
        code, reason = "role_required", "You can only read it."
    elif reply.made:
        code, reason = "made", "This reply made it."
    elif reply.undone:
        code, reason = "undone", "It was undone."
    elif isinstance(judged, set) or judged is None:
        return _off("changed_since", "It was changed after this reply.", later)
    else:
        return TurnAllowed(ok=True)
    return TurnAllowed(ok=False, code=code, reason=reason)


def _redo_allowed(who: Who, reply: _Reply, judged: _Plan | set[str] | None, later: str | None) -> TurnAllowed:
    """`judged` is the newest undo's; None where the reply made the item or stands as written."""
    if not _allows(who, "edit"):
        code, reason = "role_required", "You can only read it."
    elif reply.made:
        code, reason = "made", "This reply made it."
    elif not reply.undone:
        code, reason = "not_undone", "It has not been undone."
    elif isinstance(judged, set) or judged is None:
        return _off("changed_since", "It was changed after the undo.", later)
    else:
        return TurnAllowed(ok=True)
    return TurnAllowed(ok=False, code=code, reason=reason)


def _flat_place(part: Flat) -> Place:
    column = part.get("column")
    return str(part.get("parent") or ""), column if isinstance(column, int) else 0


def _restored_sources(current: Sources, then: dict[str, Sources], pieces: Sequence[p.Piece]) -> Sources:
    """The item's sources with each part in `then` named as its sources named it then."""
    out: Sources = []
    for entry in current:
        held = entry["pieces"]
        assert isinstance(held, list)
        kept = [uid for uid in held if uid not in then]
        if kept or not held:
            out.append({**entry, "pieces": kept})
    # The parts that share a state are put back into its sources together.
    states: dict[int, tuple[Sources, set[str]]] = {}
    for uid, before in then.items():
        states.setdefault(id(before), (before, set()))[1].add(uid)
    for before, wanted in states.values():
        for entry in before:
            named = entry["pieces"]
            assert isinstance(named, list)
            back = [uid for uid in named if str(uid) in wanted]
            if not back:
                continue
            source = {k: v for k, v in entry.items() if k != "pieces"}
            same = next((e for e in out if {k: v for k, v in e.items() if k != "pieces"} == source), None)
            if same is None:
                out.append({**source, "pieces": back})
            else:
                ids = same["pieces"]
                assert isinstance(ids, list)
                # In the order the source named them then: rows come back in an order of the database's own.
                order = {piece: n for n, piece in enumerate(cast(list[str], named))}
                same["pieces"] = sorted([*ids, *back], key=lambda i: order.get(str(i), -1))
    return _sourced(out, None, [], pieces)


def _put_back(here: list[Flat], back: dict[str, Flat], stood: Sequence[Flat], place: Place) -> None:
    """Puts each of `back` into `here` after the nearest part that stood above it and is in the list, else first."""
    present = {str(x["id"]) for x in here}
    after: dict[str | None, list[Flat]] = {}
    above: str | None = None
    for x in stood:
        uid = str(x["id"])
        if uid in back:
            after.setdefault(above, []).append(back[uid])
        elif uid in present:
            above = uid
    first = after.pop(None, [])
    # The top of a document with a cover is just below it.
    if first and place == ("", 0) and here and here[0]["kind"] == "cover" and first[0]["kind"] != "cover":
        cover = str(here[0]["id"])
        after[cover] = [*first, *after.get(cover, [])]
        first = []
    here[:] = [*first, *(y for x in here for y in (x, *after.get(str(x["id"]), [])))]


def _unnested(parts: Sequence[Flat]) -> list[Flat]:
    """The parts with each slide's elements listed after it, under its id."""
    out: list[Flat] = []
    for part in parts:
        if part["kind"] != "slide":
            out.append(part)
            continue
        out.append(part)
        for element in cast(list[Flat], part.get("elements", [])):
            out.append({**element, "parent": str(part["id"]), "column": 0})
    return out


def _in_order(ids: Sequence[str], now: Sequence[Flat], before: Sequence[Flat]) -> list[str]:
    """`ids` as they stand in `now`; those no longer there as they stood `before`; then the settings by name. A stored
    version's own keys come back in an order of the database's."""
    at = {str(x["id"]): n for n, x in enumerate(_unnested(now))}
    was = {str(x["id"]): n for n, x in enumerate(_unnested(before))}

    def place(uid: str) -> tuple[int, int, str]:
        if uid in at:
            return 0, at[uid], ""
        return (1, was[uid], "") if uid in was else (2, 0, uid)

    return sorted(ids, key=place)


def _as_part(row: UnitRow, kind: str) -> p.Part:
    """A stored row as replies show it: the page, the look and a fact under their own ids, a part in a column with the
    columns and the column it stands in."""
    uid, body = row.unit_id, dict(row.body)
    if uid == "page":
        return _page_part(_page(body))
    if uid == "theme":
        return _theme_parts(body, [uid])[0]
    if uid.startswith("field."):
        return _fact_parts(_facts({uid.removeprefix("field."): body}), [uid])[0]
    if row.kind == "slide":
        # A slide's elements are rows of their own.
        body["elements"] = []
    elif kind == "document" and row.parent_id:
        body |= {"parent": row.parent_id, "column": row.slot}
    return _PART.validate_python(body)


def _compared(uid: str, before: UnitRow | None, after: UnitRow | None, kind: str) -> PartChange | None:
    was = None if before is None else _as_part(before, kind)
    now = None if after is None else _as_part(after, kind)
    change: ChangeKind
    if before is None:
        change = "added"
        if uid == "page":
            # A page nothing was set on reads as the default.
            was, change = _page_part(_page(None)), "changed"
    elif after is None:
        change = "removed"
    elif before.body_hash != after.body_hash:
        change = "changed"
    elif _placed_at(before) != _placed_at(after):
        change = "moved"
    else:
        return None
    return PartChange(piece_id=uid, change=change, before=was, after=now)


class WrittenHistory(WrittenItems):
    async def turns(self, who: Who, ids: Sequence[str]) -> WrittenTurns:
        """For each reply in `ids`, in their order, the caller's items it wrote."""
        person = self._may(who, "view")
        self._own(person, who, "written", "view")
        asked = list(dict.fromkeys(i for i in ids if i))
        if len(asked) > MAX_TURNS:
            raise Unprocessable(f"Name at most {MAX_TURNS} replies at a time.")
        async with isolation.request_transaction():
            found = await self._rows.turn_versions(person.sub, asked, team=who.team)
            replies: list[tuple[str, _Reply]] = []
            for (turn_id, _), versions in groupby(found, key=lambda v: (v.turn_id, v.item_id)):
                if reply := _reply(list(versions)):
                    replies.append((turn_id, reply))
            wanted: dict[str, set[str]] = {}
            for _, reply in replies:
                if not reply.made and reply.own[0].deleted_at is None:
                    named = {*_net(reply.own), *_net(reply.live or reply.undid)}
                    wanted.setdefault(reply.own[0].item_id, set()).update(named)
            rows = await self._rows.part_rows(person.sub, wanted) if wanted else {}
            if off_now := [r.own[0].item_id for _, r in replies if r.undone and r.own[0].item_id in rows]:
                restored = await self._rows.restored(person.sub, off_now)
                replies = [
                    (t, _brought_back(r, restored.get(r.own[0].item_id, 0), rows.get(r.own[0].item_id, [])))
                    for t, r in replies
                ]
            judgements: list[tuple[_Plan | set[str] | None, str | None]] = []
            for turn_id, reply in replies:
                item_id = reply.own[0].item_id
                gone = reply.made or reply.own[0].deleted_at is not None
                judged = None if gone else _judge(reply.live or reply.undid, rows[item_id])
                judgements.append((judged, await self._first(person.sub, turn_id, reply, judged)))
        turns: dict[str, list[TurnItem]] = {}
        for (turn_id, reply), (judged, later) in zip(replies, judgements, strict=True):
            first, last = reply.own[0], reply.own[-1]
            count = len(_net(reply.own))
            deleted = first.deleted_at is not None
            off = TurnAllowed(ok=False, reason="This document was deleted.", code="item_deleted")
            turns.setdefault(turn_id, []).append(
                TurnItem(
                    document_id=first.item_id,
                    number=first.chat_number or 0,
                    kind=first.kind,
                    title="" if deleted else first.title,
                    unavailable="deleted" if deleted else None,
                    version=last.number,
                    made=reply.made,
                    line=f"New {first.kind}" if reply.made else f"{count} part{'' if count == 1 else 's'} changed",
                    undo=off if deleted else _allowed(who, reply, judged, later),
                    redo=off if deleted else _redo_allowed(who, reply, judged, later),
                    undone=reply.undone,
                    leftovers=[],
                )
            )
        for items in turns.values():
            items.sort(key=lambda item: (item.number, item.document_id))
        return WrittenTurns(turns=[Turn(turn_id=i, items=turns[i]) for i in asked if i in turns])

    async def turn_changes(self, who: Who, file_id: str, turn_id: str) -> TurnChanges:
        """Each part the reply changed in this item, as it was before and as the reply left it, in the order they stand
        in; the removed ones last."""
        async with isolation.request_transaction():
            maker = str((await self._written(who, file_id)).file.maker_id)
            reply = _reply(await self._rows.turn_versions(maker, [turn_id], team=who.team, item_id=file_id))
            if reply is None:
                raise NotFound("This reply changed nothing here.")
            kind, last = reply.own[0].kind, reply.own[-1]
            net = _net(reply.own)
            rows = (await self._rows.part_rows(maker, {file_id: {*net, *_net(reply.live or reply.undid)}}))[file_id]
            left = await self.newest(file_id, maker, last.last_rev)
            reply = await self._standing(maker, file_id, reply, rows)
            judged = None if reply.made else _judge(reply.live or reply.undid, rows)
            later = await self._first(maker, turn_id, reply, judged)
        held = {(row.unit_id, row.from_rev): row for row in rows}
        order = {str(part["id"]): n for n, part in enumerate(left.parts)}
        changes: list[PartChange] = []
        for uid in sorted(net, key=lambda uid: order.get(uid, len(order))):
            before, after = net[uid]
            was = None if before is None else held[uid, before]
            now = None if after is None else held[uid, after]
            if change := _compared(uid, was, now, kind):
                changes.append(change)
        undo, redo = _allowed(who, reply, judged, later), _redo_allowed(who, reply, judged, later)
        return TurnChanges(version=last.number, changes=changes, undo=undo, redo=redo)

    async def _standing(self, maker: str, file_id: str, reply: _Reply, rows: Sequence[UnitRow]) -> _Reply:
        """The reply, judged undone by what the document reads once a restore came after the undo."""
        if not reply.undone:
            return reply
        return _brought_back(reply, (await self._rows.restored(maker, [file_id])).get(file_id, 0), rows)

    async def versions(self, who: Who, file_id: str, params: ListParams) -> ListResult[VersionRow]:
        """The item's versions, the newest first."""
        async with isolation.request_transaction():
            row = await self._written(who, file_id)
            maker = str(row.file.maker_id)
            if (state := await self._rows.state(file_id, maker)) is None:
                raise FileMissingError(file_id)
            found = await self._rows.versions(file_id, maker, params)
        rows = [
            VersionRow(
                version=v["number"],
                at=v["updated_at"],
                by="assistant" if v["author_kind"] == "assistant" else "you",
                turn_id=v["turn_id"] if v["author_kind"] == "assistant" else None,
                thread_id=v["thread_id"],
                line=v["line"] or _line(v["author_kind"], v["number"], state.kind, len(v["changes"])),
                also_by_you=v["author_kind"] == "assistant" and bool(v["also_by_person"]),
                current=v["number"] == state.version,
            )
            for v in found["data"]
        ]
        return ListResult[VersionRow].model_validate({**found, "data": rows})

    async def restore(self, who: Who, file_id: str, body: RestoreIn) -> WrittenRestored:
        """Adds a version equal to `body.version` over the revision the caller read; nothing is removed, so the newer
        text is in the version before. Sent again, it answers what it did. Restoring what the item already reads
        writes nothing."""
        maker = str((await self._written(who, file_id, "edit")).file.maker_id)
        request = hashlib.sha256(f"restore:{body.version}".encode()).hexdigest()
        base = body.base_revision
        for _ in range(_ATTEMPTS):
            newest = whole(await self.newest(file_id, maker))
            row = await self._written(who, file_id, "edit")
            pieces, page, facts = self._content(newest), _page(newest.page), _facts(newest.facts)
            later = await self._rows.later(file_id, maker, base)
            known = sum(r.version <= newest.version for r in later)
            unknown = base > newest.version or known < newest.version - base
            every = _every(pieces, facts, newest.theme, page=newest.page is not None)
            for r in later:
                if (r.version, r.turn_id, r.author, r.request_hash) == (base + 1, None, who.actor, request):
                    since = [x for x in later if x is not r]
                    return self._back(
                        revision=newest.version,
                        version=newest.number,
                        updated_at=newest.created_at,
                        changed=r.changed,
                        item=Edited(pieces, page, facts, newest.theme),
                        others=every if unknown else _others(since, upto=newest.version),
                        previous=r.number - 1,
                    )
            others = every if unknown else _others(later, upto=newest.version)
            if base != newest.version:
                details = ChangedDetails(
                    revision=newest.version,
                    others=others,
                    ids=[str(x.id) for x in pieces],
                    pieces=_parts(pieces, page, facts, newest.theme, others),
                )
                raise Conflict(
                    "This was changed after you read it, so nothing was restored.",
                    code="changed_since",
                    details=details.model_dump(mode="json", by_alias=True),
                )
            old = whole(await self.numbered(file_id, maker, body.version))
            then = Edited(self._content(old), _page(old.page), _facts(old.facts), old.theme)
            done = _restored(Edited(pieces, page, facts, newest.theme), then)
            if not done.changed:
                return self._back(
                    revision=newest.version,
                    version=newest.number,
                    updated_at=newest.created_at,
                    changed=[],
                    item=done,
                    others=others,
                    previous=newest.number,
                )
            save = await self._commit(
                who,
                row,
                newest,
                done,
                sources=old.sources,
                cited=[],
                turn_id=None,
                sitting_id=None,
                run_id=None,
                request=request,
                press="restore",
                line=f"Restored version {body.version}",
            )
            if save is not None:
                return self._back(
                    revision=save.rev,
                    version=save.number,
                    updated_at=save.at,
                    changed=list(done.changed),
                    item=done,
                    others=others,
                    previous=newest.number,
                )
        newest = await self.newest(file_id, maker)
        pieces, facts = self._content(newest), _facts(newest.facts)
        every = _every(pieces, facts, newest.theme, page=newest.page is not None)
        raise self._stale(newest.version, pieces, _page(newest.page), facts, newest.theme, others=every)

    def _back(
        self,
        *,
        revision: int,
        version: int,
        updated_at: datetime,
        changed: list[str],
        item: Edited,
        others: list[str],
        previous: int,
    ) -> WrittenRestored:
        return WrittenRestored(
            revision=revision,
            version=version,
            updated_at=updated_at,
            changed=changed,
            others=others,
            ids=[str(x.id) for x in item.pieces],
            pieces=_parts(item.pieces, item.page, item.facts, item.theme, [*changed, *others]),
            previous_version=previous,
            to_fill=to_fill(item.pieces, item.facts, item.page),
        )

    async def undo(self, who: Who, file_id: str, turn_id: str, body: WrittenBase) -> WrittenUndone:
        """Puts back what the reply wrote in this item, all of it or nothing, as a new version by the person. A press
        after the undo writes nothing; of two at once, the second finds the first's."""
        return await self._press(who, file_id, turn_id, body, "undo")

    async def redo(self, who: Who, file_id: str, turn_id: str, body: WrittenBase) -> WrittenUndone:
        """Takes the newest undo of the reply back, judged and saved as an undo is. A press on a reply that stands
        writes nothing."""
        return await self._press(who, file_id, turn_id, body, "redo")

    async def _press(
        self, who: Who, file_id: str, turn_id: str, body: WrittenBase, press: Literal["undo", "redo"]
    ) -> WrittenUndone:
        maker = str((await self._written(who, file_id, "edit")).file.maker_id)
        for _ in range(_ATTEMPTS):
            newest = whole(await self.newest(file_id, maker))
            row = await self._written(who, file_id, "edit")
            reply = _reply(await self._rows.turn_versions(maker, [turn_id], team=who.team, item_id=file_id))
            if reply is None:
                raise NotFound("This reply changed nothing here.")
            pieces, page, facts = self._content(newest), _page(newest.page), _facts(newest.facts)
            every = _every(pieces, facts, newest.theme, page=newest.page is not None)
            if body.base_revision > newest.version:
                raise self._stale(newest.version, pieces, page, facts, newest.theme, others=every)
            if reply.made:
                raise Conflict("This reply made the document, so there is nothing to put back.", code="made")
            if reply.undone:
                rows = (await self._rows.part_rows(maker, {file_id: _net(reply.own)}))[file_id]
                reply = await self._standing(maker, file_id, reply, rows)
            later = await self._rows.later(file_id, maker, body.base_revision)
            known = sum(r.version <= newest.version for r in later)
            others = every if known < newest.version - body.base_revision else _others(later, upto=newest.version)
            if reply.undone == (press == "undo"):
                return self._answer(
                    undone=reply.undone,
                    revision=newest.version,
                    version=newest.number,
                    updated_at=newest.created_at,
                    changed=[],
                    pieces=pieces,
                    page=page,
                    facts=facts,
                    theme=newest.theme,
                    others=others,
                )
            versions = reply.live or reply.undid
            rows = (await self._rows.part_rows(maker, {file_id: _net(versions)}))[file_id]
            judged = _judge(versions, rows)
            if isinstance(judged, set):
                # A save that landed between these reads, another press of Undo among them, is judged again.
                state = await self._rows.state(file_id, maker)
                if state is None or state.revision != newest.version:
                    continue
                raise await self._moved_on(newest, versions, judged, others)
            done, sources = await self._rebuilt(newest, versions, judged, others)
            save = await self._commit(
                who,
                row,
                newest,
                done,
                sources=sources,
                cited=[],
                turn_id=turn_id,
                sitting_id=None,
                run_id=None,
                request=None,
                press=press,
            )
            if save is not None:
                return self._answer(
                    undone=press == "undo",
                    revision=save.rev,
                    version=save.number,
                    updated_at=save.at,
                    changed=list(done.changed),
                    pieces=done.pieces,
                    page=done.page,
                    facts=done.facts,
                    theme=done.theme,
                    others=others,
                )
        newest = await self.newest(file_id, maker)
        pieces, facts = self._content(newest), _facts(newest.facts)
        every = _every(pieces, facts, newest.theme, page=newest.page is not None)
        raise self._stale(newest.version, pieces, _page(newest.page), facts, newest.theme, others=every)

    def _answer(
        self,
        *,
        revision: int,
        version: int,
        updated_at: datetime,
        changed: list[str],
        pieces: Sequence[p.Piece],
        page: p.PageSettings,
        facts: dict[str, p.Fact],
        theme: dict[str, JsonValue] | None,
        others: list[str],
        undone: bool,
    ) -> WrittenUndone:
        return WrittenUndone(
            revision=revision,
            version=version,
            updated_at=updated_at,
            changed=changed,
            others=others,
            ids=[str(x.id) for x in pieces],
            pieces=_parts(pieces, page, facts, theme, [*changed, *others]),
            undone=undone,
            to_fill=to_fill(pieces, facts, page),
        )

    async def _first(self, maker: str, turn_id: str, reply: _Reply, judged: _Plan | set[str] | None) -> str | None:
        """The reply the card says to undo first; None unless this one is off for what was changed since."""
        if not isinstance(judged, set):
            return None
        history = await self._rows.writers((reply.live or reply.undid)[0].item_id, maker)
        return _later_reply(turn_id, history, judged)

    async def _moved_on(
        self, newest: RevisionRow, versions: Sequence[TurnVersion], blocked: set[str], others: list[str]
    ) -> Conflict:
        """The refusal, naming the parts in the way: `later_change` when undoing later replies would clear them."""
        history = await self._rows.writers(newest.file_id, newest.maker_id)
        later = _later_reply(versions[0].turn_id, history, blocked)
        pieces, page, facts = self._content(newest), _page(newest.page), _facts(newest.facts)
        details = ChangedDetails(
            revision=newest.version,
            others=others,
            ids=[str(x.id) for x in pieces],
            pieces=_parts(pieces, page, facts, newest.theme, sorted(blocked)),
            reason="later_change" if later else "edited",
        )
        return Conflict(
            "This was changed since, so nothing was put back.",
            code="changed_since",
            details=details.model_dump(mode="json", by_alias=True),
        )

    async def _rebuilt(
        self, newest: RevisionRow, versions: Sequence[TurnVersion], plan: _Plan, others: list[str]
    ) -> tuple[Edited, Sources]:
        """The item with the reply's writes put back. A part that goes back to a place takes it after the nearest part
        that stood above it there and is still in that list, else first."""
        states: dict[int, RevisionRow] = {}
        then: dict[str, RevisionRow] = {}
        for uid in sorted({*plan.content, *plan.moved, *plan.back}):
            rev = next(v.first_rev for v in versions if uid in v.changes) - 1
            if rev not in states:
                states[rev] = await self.newest(newest.file_id, newest.maker_id, rev)
            then[uid] = states[rev]

        lists: dict[Place, list[Flat]] = {}
        for now in _unnested(newest.parts):
            uid, part = str(now["id"]), now
            if uid in plan.drop:
                continue
            if was := plan.content.get(uid):
                part = {**was.body, **{k: now[k] for k in ("parent", "column") if k in now}}
            lists.setdefault(_flat_place(part), []).append(part)

        returning: dict[str, Flat] = {}
        for held in lists.values():
            returning |= {str(x["id"]): x for x in held if str(x["id"]) in plan.moved}
            held[:] = [x for x in held if str(x["id"]) not in plan.moved]
        returning |= {uid: dict(row.body) for uid, row in plan.back.items()}

        stands = {rev: _unnested(state.parts) for rev, state in states.items()}
        order = {rev: {str(x["id"]): n for n, x in enumerate(parts)} for rev, parts in stands.items()}
        stood = {**plan.moved, **plan.back}
        # What returns to one list from one state goes back in a single pass over that list.
        groups: dict[tuple[int, Place], dict[str, Flat]] = {}
        for uid in sorted(stood, key=lambda uid: (then[uid].version, order[then[uid].version][uid])):
            row = stood[uid]
            part = {k: v for k, v in returning[uid].items() if k not in ("parent", "column")}
            if row.parent_id:
                part |= {"parent": row.parent_id, "column": row.slot}
            groups.setdefault((then[uid].version, (row.parent_id, row.slot)), {})[uid] = part
        for (version, place), back in groups.items():
            _put_back(lists.setdefault(place, []), back, [x for x in stands[version] if _flat_place(x) == place], place)

        flat: list[Flat] = []
        for top in lists.get(("", 0), []):
            part = top
            if part["kind"] == "slide":
                held = lists.get((str(part["id"]), 0), [])
                shown = [{k: v for k, v in x.items() if k not in ("parent", "column")} for x in held]
                part = {**part, "elements": cast(JsonValue, shown)}
            flat.append(part)
            if part["kind"] == "columns":
                for column in range(COLUMNS_MOST):
                    flat += lists.get((str(part["id"]), column), [])
        try:
            pieces = p.PIECES.validate_python(flat)
        except ValidationError:
            # What came back breaks a limit of the item as it is now.
            raise await self._moved_on(newest, versions, set(plan.changed), others) from None
        changed = _in_order(plan.changed, flat, newest.parts)
        sources = _restored_sources(newest.sources, {uid: then[uid].sources for uid in changed if uid in then}, pieces)
        page, theme, facts = newest.page, newest.theme, dict(newest.facts)
        for uid, body in plan.settings.items():
            if uid == "page":
                page = body
            elif uid == "theme":
                theme = body
            elif body is None:
                facts.pop(uid.removeprefix("field."), None)
            else:
                facts[uid.removeprefix("field.")] = body
        done = Edited(
            pieces=pieces,
            page=_page(page),
            facts=_facts(facts),
            theme=theme,
            changed=dict.fromkeys(changed),
            touched={*(uid for uid in plan.changed if uid not in plan.settings), *plan.marks},
        )
        return done, sources
