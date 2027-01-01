# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A written item's pieces under edit operations, with nothing read or stored. A call applies whole or not at all.

Each revision records what it wrote, so a later call from an older revision is refused only where the two meet: an id
for a piece or element written or removed, `<id>/*` for a slide or sheet something inside which changed, and
`<id>!<cell>` for a cell."""

from __future__ import annotations

import itertools
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel

from ops_contracts import facts as named_facts
from ops_contracts import pieces as p
from ops_document_model.places import carried, cut_apart, standing
from ops_document_model.slides import refusal
from ops_service_kit.errors import ServiceUnavailable, Unprocessable
from ops_service_kit.http import Json
from ops_service_kit.names import Name

# A whole `{name}`, or an escaped brace: what `replaceText` may not cut.
_KEPT_WHOLE = re.compile(rf"\\[{{}}]|\{{{p.FACT_NAME}\}}")
# A new title is held to the rule the create request holds it to.
_TITLE: TypeAdapter[str] = TypeAdapter(Name)


def _new_id() -> str:
    return f"pc_{uuid.uuid4().hex[:16]}"


def refused(where: str, reason: str, *, field: str | None = None, code: str = "invalid_piece") -> Unprocessable:
    details = {"piece": where, "reason": reason, "field": field}
    return Unprocessable(f"{where}: {reason}", code=code, details=details)


def _all_of(failed: list[Unprocessable]) -> Unprocessable:
    """One refusal for a batch: the first one's code and details, and every reason up to ten."""
    first = failed[0]
    if len(failed) == 1:
        return first
    reasons = [e.message for e in failed[:10]]
    if len(failed) > len(reasons):
        reasons.append(f"and {len(failed) - len(reasons)} more")
    return Unprocessable("; ".join(reasons), code=first.code, details=first.details)


def _said(error: ValidationError) -> str:
    """The first problem a model found, as the field and what is wrong with it. The location starts with the kind or
    operation the model was chosen by, which the caller already names."""
    first = error.errors()[0]
    path = [str(part) for part in first["loc"]][1:]
    if path[:1] == ["piece"]:
        del path[1:2]
    loc = ".".join(path)
    message = str(first["msg"]).removeprefix("Value error, ")
    return f"{loc}: {message}" if loc else message


def _named(raw: Json, key: str) -> str:
    value = raw.get(key)
    return value if isinstance(value, str) else "?"


def parse_piece(raw: Json, where: str) -> p.Piece:
    try:
        return p.PIECE.validate_python(raw)
    except ValidationError as e:
        raise refused(f"{where} ({_named(raw, 'kind')})", _said(e)) from None


def _setting(error: ValidationError) -> str | None:
    """The page setting an operation was refused for, as `page.margins.top`."""
    path = [str(part) for part in error.errors()[0]["loc"]][1:]
    if error.errors()[0]["loc"][:1] == ("setField",):
        return path[0] if path else None
    if path[:1] == ["theme"]:
        # `theme.colors.brand`, or `theme.chart` for one colour of a chart's.
        return ".".join(path[: 3 if path[1:2] == ["colors"] else 2])
    return ".".join(path[:3]) if path[:1] in (["page"], ["title"]) else None


def parse_operations(raw: Sequence[Json]) -> list[p.Operation]:
    out: list[p.Operation] = []
    for n, op in enumerate(raw):
        where = f"ops[{n}] ({_named(op, 'op')})"
        if op.get("op") == "setField":
            where = f"{where} on fact {_named(op, 'name')[:41]}"
        try:
            parsed = p.OPERATION.validate_python(op)
        except ValidationError as e:
            raise refused(where, _said(e), field=_setting(e)) from None
        if isinstance(parsed, p.SetTitle):
            try:
                parsed = parsed.model_copy(update={"title": _TITLE.validate_python(parsed.title)})
            except ValidationError as e:
                raise refused(where, str(e.errors()[0]["msg"]), field="title") from None
        out.append(parsed)
    return out


def numbered(piece: p.Piece, *, own: str | None = None, kept: frozenset[str] = frozenset()) -> p.Piece:
    """The piece under ids the server gives: `own` for itself when named, and an element keeps an id of `kept`, the
    ids it replaces."""
    free = set(kept)

    def inner[T: p.Element](child: T) -> T:
        if child.id is not None and child.id in free:
            free.discard(child.id)
            return child
        return child.model_copy(update={"id": _new_id()})

    # Only a copy made by the server has an origin, and only the server says what stands in a column.
    out = piece.model_copy(update={"id": own or _new_id(), "origin": None, "parent": None, "column": None})
    if isinstance(out, p.Columns):
        count = len(out.parts) if out.parts is not None else 0
        equal = [34, 33, 33] if count == 3 else [50, 50]
        return out.model_copy(update={"attrs": out.attrs or p.ColumnsAttrs(widths=equal), "parts": None})
    if isinstance(out, p.Slide):
        return out.model_copy(update={"elements": [inner(e) for e in out.elements]})
    if isinstance(out, p.Sheet) and out.charts is not None:
        return out.model_copy(update={"charts": [inner(c) for c in out.charts]})
    return out


def unfolded(piece: p.Piece, where: str) -> list[p.Piece]:
    """A new piece under the server's ids, as the item holds it: columns first, then what stands in each in turn. Its
    slot is kept for `_add`, which knows whether it goes on a slide."""
    out = [numbered(piece)]
    if isinstance(piece, p.Columns):
        for column, held in enumerate(piece.parts or []):
            for child in held:
                _fits_column(child, f"{where} (columns)")
                out.append(numbered(child).model_copy(update={"parent": out[0].id, "column": column, "slot": None}))
    return out


def _fits_column(piece: p.Piece, where: str) -> None:
    callout = isinstance(piece, p.Text) and piece.attrs is not None and piece.attrs.style == "callout"
    if piece.kind not in p.COLUMN_KINDS or callout:
        what = "callout" if callout else piece.kind
        raise refused(where, f"a {what} does not stand in a column; headings, text, lists, charts and pictures do")


def parts(piece: p.Piece) -> Iterator[p.Piece]:
    """The piece and everything inside it that has an id."""
    yield piece
    if isinstance(piece, p.Slide):
        yield from piece.elements
    if isinstance(piece, p.Sheet):
        yield from piece.charts or []


def _inside(piece: p.Piece) -> frozenset[str]:
    return frozenset(x.id for x in parts(piece) if x.id and x is not piece)


def _ids(piece: p.Piece) -> list[str]:
    return [x.id for x in parts(piece) if x.id]


def check_kind(kind: p.ItemKind, piece: p.Piece, where: str) -> None:
    if piece.kind not in p.TOP_KINDS[kind]:
        held = ", ".join(sorted(p.TOP_KINDS[kind]))
        raise refused(f"{where} ({piece.kind})", f"a {kind} holds these kinds of piece: {held}")


def check_slide(slide: p.Slide, where: str, *, stored: str | None = None) -> None:
    """`stored` is the layout the slide already has: one that a newer version stored and this one does not know stays
    through a change to what stands on the slide."""
    found = refusal(slide)
    if found and not (found[0] == "layout" and slide.layout == stored):
        raise refused(where, found[1], field=found[0])


def check_cover(pieces: Sequence[p.Piece]) -> None:
    if any(isinstance(piece, p.Cover) for piece in pieces[1:]):
        raise refused("cover", "a document holds one cover, and it is the first piece")


@dataclass(frozen=True)
class Place:
    top: int
    # The element's position on its slide; None for a piece of the item's own list.
    element: int | None = None


def find(pieces: Sequence[p.Piece], piece_id: str) -> Place | None:
    for top, piece in enumerate(pieces):
        if piece.id == piece_id:
            return Place(top)
        if isinstance(piece, p.Slide):
            for n, element in enumerate(piece.elements):
                if element.id == piece_id:
                    return Place(top, n)
    return None


def places(pieces: Sequence[p.Piece]) -> dict[str, Place]:
    """Where every part and element with an id stands, read in one pass: `find` for many ids."""
    out: dict[str, Place] = {}
    for top, piece in enumerate(pieces):
        out.setdefault(str(piece.id), Place(top))
        if isinstance(piece, p.Slide):
            for n, element in enumerate(piece.elements):
                out.setdefault(str(element.id), Place(top, n))
    return out


def at(pieces: Sequence[p.Piece], place: Place) -> p.Piece:
    piece = pieces[place.top]
    if place.element is None:
        return piece
    assert isinstance(piece, p.Slide)
    return piece.elements[place.element]


def collisions(pieces: Sequence[p.Piece], ops: Sequence[p.Operation], theirs: frozenset[str]) -> list[str]:
    """The ids these operations name that were written since the revision they started from."""
    met: list[str] = []
    present = places(pieces)
    inside: dict[str, list[str]] = {}
    for x in pieces:
        if x.parent is not None:
            inside.setdefault(x.parent, []).append(str(x.id))
    for op in ops:
        match op:
            case p.Replace() | p.Delete():
                if op.id in theirs or f"{op.id}/*" in theirs:
                    met.append(op.id)
                # Deleting columns takes what stands in them, so it meets a change to any of those.
                if isinstance(op, p.Delete):
                    met += [x for x in inside.get(op.id, []) if x in theirs]
            case p.ReplaceText() | p.Move() | p.SetAttrs():
                if op.id in theirs:
                    met.append(op.id)
            case p.SetCells():
                if op.id in theirs or any(f"{op.id}!{cell}" in theirs for cell in op.cells):
                    met.append(op.id)
            # An insert meets nothing by its own id; the title is refused when applied.
            case p.Insert() | p.SetTitle():
                pass
            case p.SetField():
                if f"field.{op.name}" in theirs:
                    met.append(f"field.{op.name}")
            case p.SetTheme():
                if _theme_marks(op.theme) & theirs:
                    met.append("theme")
            # Each setting of the page is its own: two writers meet only in the same one.
            case p.SetPage():
                if any(f"page/{name}" in theirs for name in op.page.model_fields_set):
                    met.append("page")
        # A part cannot go into a column that another save took away: its block is gone, or has fewer columns.
        if isinstance(op, p.Insert | p.Move) and op.parent is not None and op.parent in theirs:
            place = present.get(op.parent)
            block = None if place is None else at(pieces, place)
            widths = block.attrs.widths if isinstance(block, p.Columns) and block.attrs else []
            if (op.column or 0) >= len(widths):
                met.append(op.parent)
        # A piece added or moved goes after its anchor whatever that now says; only a removed anchor refuses it.
        if isinstance(op, p.Insert | p.Move) and op.after in theirs and op.after not in present:
            met.append(op.after)
    return list(dict.fromkeys(met))


@dataclass
class Edited:
    pieces: list[p.Piece]
    page: p.PageSettings
    facts: dict[str, p.Fact] = field(default_factory=dict[str, p.Fact])
    # The settings of the item's look, those set only. None while none was.
    theme: dict[str, JsonValue] | None = None
    # The pieces this call wrote or removed, in the order of its operations.
    changed: dict[str, None] = field(default_factory=dict[str, None])
    touched: set[str] = field(default_factory=set[str])
    # The id each columns block this save inserts was given, by the caller's name for it.
    refs: dict[str, str] = field(default_factory=dict[str, str])
    # Where parts stood when last read; each answer is checked against `pieces` before it is used.
    stood: dict[str, Place] | None = None


def apply(
    kind: p.ItemKind,
    pieces: Sequence[p.Piece],
    ops: Sequence[p.Operation],
    page: p.PageSettings,
    *,
    facts: Mapping[str, p.Fact],
    theme: Mapping[str, JsonValue] | None = None,
) -> Edited:
    done = Edited(list(pieces), page, dict(facts), None if theme is None else dict(theme))
    failed: list[Unprocessable] = []
    stored = {x.id: x.layout for x in done.pieces if isinstance(x, p.Slide)}
    for n, op in enumerate(ops):
        # The rest are tried too, so one answer names every operation to fix; nothing of the batch is kept.
        try:
            _apply(kind, done, op, f"ops[{n}] ({op.op})")
        except Unprocessable as e:
            failed.append(e)
    if failed:
        raise _all_of(failed)
    check_cover(done.pieces)
    # Checked as the whole call leaves it, so one call may change a layout and move the parts to fit it.
    for piece in done.pieces:
        if isinstance(piece, p.Slide) and not done.touched.isdisjoint((*_ids(piece), f"{piece.id}/*")):
            check_slide(piece, f"slide {piece.id}", stored=stored.get(piece.id))
    return done


def _set_page(held: p.PageSettings, change: p.PageChange) -> p.PageSettings:
    """The settings with those sent put in: a margin or a whole zone at a time."""
    update: dict[str, BaseModel | str | bool | None] = {}
    for name in change.model_fields_set:
        value = getattr(change, name)
        if isinstance(value, p.MarginsChange):
            sides = {side: getattr(value, side) for side in value.model_fields_set}
            value = held.margins.model_copy(update=sides)
        # An empty first page zone is the same as none: page 1 is empty either way while it is its own.
        if name in ("first_header", "first_footer") and value == p.Zone():
            value = None
        update[name] = value
    return held.model_copy(update=update)


# The mark of every setting a look has, which taking the look away writes.
_WHOLE_LOOK = frozenset(
    {f"theme/{to_camel(n)}" for n in p.ThemeChange.model_fields if n != "colors"}
    | {f"theme/colors.{to_camel(n)}" for n in p.ThemeColorsChange.model_fields}
)


def _theme_marks(change: p.ThemeChange | None) -> set[str]:
    """One mark for each setting sent, a colour on its own, so two writers meet only in the same one."""
    if change is None:
        return set(_WHOLE_LOOK)
    wire = change.wire()
    colours = cast(dict[str, JsonValue], wire.pop("colors", {}))
    return {*(f"theme/{name}" for name in wire), *(f"theme/colors.{name}" for name in colours)}


def _set_theme(done: Edited, change: p.ThemeChange | None) -> None:
    if change is None:
        done.theme = None
    else:
        held = dict(done.theme or {})
        sent = change.wire()
        if not sent.get("colors", True):
            del sent["colors"]
        # A change that sets nothing is none: it must not give a plain item an empty look.
        if not sent:
            return
        if "colors" in sent:
            kept = cast(dict[str, JsonValue], held.get("colors") or {})
            sent["colors"] = {**kept, **cast(dict[str, JsonValue], sent["colors"])}
        done.theme = {**held, **sent}
    done.changed["theme"] = None
    done.touched.update(_theme_marks(change))


def _set_fact(done: Edited, op: p.SetField, where: str) -> None:
    """The fact with the keys sent put in, or removed when its value is given as null."""
    sent = op.model_fields_set
    done.changed[f"field.{op.name}"] = None
    done.touched.add(f"field.{op.name}")
    if "value" in sent and op.value is None:
        done.facts.pop(op.name, None)
        return
    held = done.facts.get(op.name)
    if held is None and len(done.facts) >= p.FACTS_MAX:
        raise refused(where, f"an item holds at most {p.FACTS_MAX} facts", field="name")
    fact = (held or p.Fact()).model_copy(update={k: getattr(op, k) for k in sent - {"op", "name"}})
    # Choices and a date's order belong to one type each; a change of type drops the ones it leaves behind.
    if fact.type != "enum":
        if "options" in sent:
            raise refused(where, "only a fact of type enum has options", field="options")
        fact = fact.model_copy(update={"options": None})
    if fact.type != "date":
        if "date_order" in sent:
            raise refused(where, "only a fact of type date has a dateOrder", field="dateOrder")
        fact = fact.model_copy(update={"date_order": None})
    if "value" in sent:
        others = [f.value for n, f in done.facts.items() if n != op.name and f.type == "money"]
        fact = fact.model_copy(update={"value": _written_out(fact.type, fact.value, others)})
    done.facts[op.name] = fact


# A number with nothing of the writer's own on it. The length keeps the value within a fact's limit once separated.
_BARE = re.compile(r"(-?)([0-9]{1,15})(\.[0-9]{1,6})?")


_CURRENCY = "$€£¥₹"


def _currency(amounts: list[str]) -> str:
    """The sign the document's amounts stand behind; none when no amount has one or they do not agree."""
    own = {(mark, a.lstrip("- ").startswith(mark)) for a in amounts if (mark := re.sub(r"[0-9.,\s-]", "", a))}
    mark, leads = own.pop() if len(own) == 1 else ("", False)
    return mark if leads and len(mark) == 1 and mark in _CURRENCY else ""


def _written_out(kind: str | None, value: str, others: list[str]) -> str:
    """A bare number as a document prints it: an amount with its thousands separated, a rate with its percent sign.
    A value with a sign, separator or word of its own stays as typed. The currency sign is the one the document's other
    amounts (`others`) carry; without one there none is added, since nothing says which."""
    if not (found := _BARE.fullmatch(value.strip())):
        return value
    sign, whole, decimals = found[1], found[2], found[3] or ""
    if kind == "rate":
        return f"{found[0]}%"
    # A leading zero marks a number that is not an amount.
    if kind != "money" or whole.startswith("0"):
        return value
    return f"{sign}{_currency(others)}{int(whole):,}{decimals}"


def _replaced(done: Edited, op: p.ReplaceText, text: str, where: str) -> str:
    """`text` with the one place `find` stands become `with`. A `{name}` goes whole or stays whole: its value is set
    with setField."""
    first = text.find(op.find)
    if first < 0:
        shown = [n for n in named_facts.names(text) if (f := done.facts.get(n)) and op.find in f.value]
        if shown:
            raise refused(where, f"that text is the value of the fact {shown[0]}; change it with setField")
        raise refused(where, "that text is not in the piece; read it and copy the words exactly")
    if text.find(op.find, first + 1) >= 0:
        raise refused(where, "that text is there more than once; give more of the words around")
    end = first + len(op.find)
    for mark in _KEPT_WHOLE.finditer(text):
        if mark.start() < end and first < mark.end() and not (first <= mark.start() and mark.end() <= end):
            raise refused(where, f"that would cut {mark[0]} apart; replace all of it, or set a fact with setField")
    return text[:first] + op.with_ + text[end:]


def _place(done: Edited, piece_id: str, where: str) -> Place:
    if done.stood is None:
        done.stood = places(done.pieces)
    place = done.stood.get(piece_id)
    if place is None or not _holds(done.pieces, place, piece_id):
        place = find(done.pieces, piece_id)
    if place is None:
        raise refused(
            f"{where} on {piece_id}",
            "this item has no piece with that id, so nothing in this call was saved; it may be in another item, which "
            "takes a call of its own",
        )
    return place


def _holds(pieces: Sequence[p.Piece], place: Place, piece_id: str) -> bool:
    if place.top >= len(pieces):
        return False
    piece = pieces[place.top]
    if place.element is None:
        return piece.id == piece_id
    return (
        isinstance(piece, p.Slide)
        and place.element < len(piece.elements)
        and (piece.elements[place.element].id == piece_id)
    )


def _put(done: Edited, place: Place, piece: p.Piece | None) -> None:
    """Writes `piece` at `place`, or removes what is there."""
    if place.element is None:
        if piece is None:
            del done.pieces[place.top]
        else:
            done.pieces[place.top] = piece
    else:
        _elements(done, place.top, place.element, 1, piece)


def _take(done: Edited, place: Place, inside: Sequence[p.Piece]) -> None:
    """Removes what is at `place` and, for columns, the parts in them, which stood right after it."""
    _put(done, place, None)
    for _ in inside:
        del done.pieces[place.top]


def _elements(done: Edited, top: int, start: int, drop: int, add: p.Piece | None) -> None:
    slide = done.pieces[top]
    assert isinstance(slide, p.Slide)
    # Every caller has checked that `add` is a kind a slide holds.
    held = list[p.Piece](slide.elements)
    if drop:
        del held[start]
    if add is not None:
        held.insert(start, add)
    done.pieces[top] = slide.model_copy(update={"elements": held})
    done.touched.add(f"{slide.id}/*")


def _column(done: Edited, block: str) -> list[p.Piece]:
    """What stands in the columns `block`: the parts that follow it in the list and name it."""
    place = _place(done, block, "")
    if place.element is not None:
        return []
    after = itertools.islice(done.pieces, place.top + 1, None)
    return list(itertools.takewhile(lambda x: x.parent == block, after))


def _join(done: Edited, at_top: int, piece: p.Piece, into: tuple[str, int], where: str) -> None:
    block, column = into
    _fits_column(piece, where)
    if sum(x.column == column for x in _column(done, block)) >= p.COLUMN_PARTS_MAX:
        raise refused(where, f"a column holds at most {p.COLUMN_PARTS_MAX} parts")
    done.pieces.insert(at_top, piece.model_copy(update={"parent": block, "column": column, "slot": None}))


def _add(kind: p.ItemKind, done: Edited, op: p.Insert | p.Move, added: Sequence[p.Piece], where: str) -> None:
    """Puts `added`, a piece and what stands in it, after `op.after`: in the item's own list, in the column `after`
    is in or the one named, or on the slide `after` is an element of."""
    piece, rest = added[0], added[1:]
    if op.parent is not None or op.column is not None:
        if op.after != p.START or op.parent is None or op.column is None:
            raise refused(where, "parent and column are given together, with after start", field="parent")
        parent = done.refs.get(op.parent, op.parent)
        place = _place(done, parent, where)
        block = done.pieces[place.top]
        if not isinstance(block, p.Columns) or block.attrs is None or op.column >= len(block.attrs.widths):
            raise refused(f"{where} on {op.parent}", "there is no such column", field="column")
        before = sum(cast(int, x.column) < op.column for x in _column(done, parent))
        _join(done, place.top + 1 + before, piece, (parent, op.column), f"{where} ({piece.kind})")
        return
    anchor = None if op.after == p.START else _place(done, op.after, where)
    if anchor is not None and anchor.element is not None:
        if piece.kind not in p.SLIDE_KINDS:
            raise refused(f"{where} ({piece.kind})", f"a slide holds no {piece.kind}")
        _elements(done, anchor.top, anchor.element + 1, 0, piece)
        return
    held = None if anchor is None else done.pieces[anchor.top]
    if anchor is not None and held is not None and held.parent is not None and held.column is not None:
        _join(done, anchor.top + 1, piece, (held.parent, held.column), f"{where} ({piece.kind})")
        return
    check_kind(kind, piece, where)
    if anchor is None:
        # The start of a document with a cover is just below it.
        covered = not isinstance(piece, p.Cover) and done.pieces and isinstance(done.pieces[0], p.Cover)
        at_top = 1 if covered else 0
    else:
        inside = len(_column(done, str(held.id))) if isinstance(held, p.Columns) else 0
        at_top = anchor.top + 1 + inside
    done.pieces[at_top:at_top] = [piece.model_copy(update={"parent": None, "column": None, "slot": None}), *rest]


def _replace(kind: p.ItemKind, done: Edited, op: p.Replace, where: str) -> None:
    place = _place(done, op.id, where)
    old = at(done.pieces, place)
    if isinstance(op.piece, p.Columns) and op.piece.parts is not None:
        raise refused(f"{where} on {op.id}", "parts are given when columns are inserted", field="parts")
    piece = numbered(op.piece, own=op.id, kept=_inside(old))
    # A replace that names no slot leaves the part where it stands, and only a part on a slide has one.
    slot = None if place.element is None else piece.slot or old.slot
    held = {"origin": old.origin, "parent": old.parent, "column": old.column, "slot": slot}
    piece = piece.model_copy(update=held)
    # Notes are left out of an answer when there are none, so a slide sent without them keeps its own.
    if isinstance(piece, p.Slide) and isinstance(old, p.Slide) and piece.notes is None:
        piece = piece.model_copy(update={"notes": old.notes})
    # A replace that says nothing of the look keeps it.
    look = getattr(old, "attrs", None)
    if look is not None and piece.kind == old.kind and getattr(piece, "attrs", None) is None:
        piece = piece.model_copy(update={"attrs": look})
    piece = piece.model_copy(update={"to_confirm": carried(old, piece)})
    if isinstance(old, p.Columns):
        if not isinstance(piece, p.Columns) or piece.attrs is None:
            raise refused(f"{where} on {op.id}", "columns are replaced by columns; delete them to take them away")
        if any(cast(int, x.column) >= len(piece.attrs.widths) for x in _column(done, op.id)):
            raise refused(f"{where} on {op.id}", "a column that holds a part is not taken away", field="widths")
    if old.parent is not None:
        _fits_column(piece, f"{where} ({piece.kind})")
    elif place.element is None:
        check_kind(kind, piece, where)
    elif piece.kind not in p.SLIDE_KINDS:
        raise refused(f"{where} ({piece.kind})", f"a slide holds no {piece.kind}")
    _put(done, place, piece)
    done.changed[op.id] = None
    done.touched.update(_ids(old), _ids(piece))


def _set_slide(done: Edited, op: p.SetAttrs, where: str) -> None:
    if op.attrs is not None or op.to_confirm is not None:
        raise refused(f"{where} on {op.id}", "set a slide's layout and notes in an operation of their own")
    place = _place(done, op.id, where)
    old = at(done.pieces, place)
    if not isinstance(old, p.Slide):
        raise refused(f"{where} on {op.id}", f"a {old.kind} has no layout and no notes; a slide has")
    notes = old.notes if op.notes is None else op.notes or None
    _put(done, place, old.model_copy(update={"layout": op.layout or old.layout, "notes": notes}))
    done.changed[op.id] = None
    done.touched.add(op.id)


def _apply(kind: p.ItemKind, done: Edited, op: p.Operation, where: str) -> None:
    match op:
        case p.Insert():
            added = unfolded(op.piece, where)
            if op.ref is not None:
                if not isinstance(op.piece, p.Columns) or op.ref in done.refs:
                    raise refused(where, "a ref names one new columns block", field="ref")
                done.refs[op.ref] = str(added[0].id)
            _add(kind, done, op, added, where)
            for piece in added:
                done.changed[str(piece.id)] = None
                done.touched.update(_ids(piece))
        case p.Replace():
            _replace(kind, done, op, where)
        case p.Delete():
            place = _place(done, op.id, where)
            old = at(done.pieces, place)
            inside = _column(done, op.id)
            _take(done, place, inside)
            for piece in (old, *inside):
                done.changed[str(piece.id)] = None
                done.touched.update(_ids(piece))
        case p.Move():
            if op.after == op.id:
                raise refused(f"{where} on {op.id}", "a piece does not go after itself")
            place = _place(done, op.id, where)
            piece = at(done.pieces, place)
            inside = _column(done, op.id)
            _take(done, place, inside)
            _add(kind, done, op, [piece, *inside], where)
            done.changed[op.id] = None
            done.touched.add(op.id)
        case p.ReplaceText():
            place = _place(done, op.id, where)
            old = at(done.pieces, place)
            if not isinstance(old, p.Heading | p.Text | p.Shape):
                raise refused(f"{where} on {op.id}", f"a {old.kind} has no single text; replace the whole piece")
            text = _replaced(done, op, old.text, f"{where} on {op.id}")
            new = old.model_copy(update={"text": text})
            if cut := cut_apart(old, new, op.find):
                raise refused(f"{where} on {op.id}", f"that would cut {cut} apart; replace all of it")
            _put(done, place, new.model_copy(update={"to_confirm": standing(new) or None}))
            done.changed[op.id] = None
            done.touched.add(op.id)
        case p.SetPage():
            if kind != "document":
                raise refused(where, "only a document has page settings", field="page")
            done.page = _set_page(done.page, op.page)
            done.changed["page"] = None
            done.touched.update(f"page/{name}" for name in op.page.model_fields_set)
        case p.SetField():
            _set_fact(done, op, where)
        case p.SetTheme():
            _set_theme(done, op.theme)
        case p.SetAttrs() if op.layout is not None or op.notes is not None:
            _set_slide(done, op, where)
        case p.SetAttrs() | p.SetTitle():
            raise ServiceUnavailable(f"{op.op} is not built yet.")
        case p.SetCells():
            place = _place(done, op.id, where)
            old = at(done.pieces, place)
            if not isinstance(old, p.Sheet):
                raise refused(f"{where} on {op.id}", f"a {old.kind} has no cells")
            cells = {**old.cells, **op.cells}
            kept = {ref: value for ref, value in cells.items() if value is not None}
            _put(done, place, old.model_copy(update={"cells": kept}))
            done.changed[op.id] = None
            done.touched.update({f"{op.id}/*", *(f"{op.id}!{cell}" for cell in op.cells)})
