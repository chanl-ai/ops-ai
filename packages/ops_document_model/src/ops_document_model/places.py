# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Places to write in a document and the one list of what is left to fill in.

A place is words in the part: a passage in square brackets that the part's `toConfirm` also lists. It stands while a
reader still sees it in one string of the part, so both are read through `marks`. The screen runs the same rules
(`apps/console/src/lib/written/places.ts`) over `packages/ops_document_model/place-cases.json`."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Literal, cast

from pydantic import Field as Given
from pydantic import JsonValue

from ops_contracts import facts
from ops_contracts import pieces as p
from ops_contracts.wire import ReplyShape
from ops_document_model.marks import Field, runs

# The note on page one, one tuple per wording ever used, so that an older document's note is still known.
NOTES: tuple[tuple[str, ...], ...] = (
    (
        "This text is a starting point.",
        "Read every sentence and have the terms checked before you send it.",
        "Then delete this note.",
    ),
)
NOTE = " ".join(NOTES[-1])
_PLACE = re.compile(r"\[[^\[\]\n]+\]")
# Keys whose strings are not words a person reads. `parts` and `elements` are parts of their own.
_NOT_READ = frozenset(
    {"id", "kind", "type", "parent", "column", "slot", "layout", "shape", "origin", "toConfirm", "attrs", "parts"}
    | {"elements", "fileId", "pictureFileId", "logoFileId", "alt", "categories", "series", "target", "cells", "formats"}
)
# Drawn above the body of a table or a chart, whatever the order the shape declares them in.
_ABOVE = ("label", "title", "unit")


def _unsaid(value: object) -> bool:
    return value is None


class ToFillItem(ReplyShape):
    kind: Literal["fact", "place", "figures", "note"]
    name: str | None = Given(default=None, exclude_if=_unsaid)
    words: str | None = Given(default=None, exclude_if=_unsaid)
    piece_id: str | None = Given(default=None, exclude_if=_unsaid)
    # Only a place in a table: the title shown above it, or the heading of its section where it has none.
    table: str | None = Given(default=None, exclude_if=_unsaid)
    # Only the note: every part that holds some of it.
    piece_ids: list[str] | None = Given(default=None, exclude_if=_unsaid)


class ToFill(ReplyShape):
    count: int
    items: list[ToFillItem]


def _strings(value: JsonValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for x in value:
            yield from _strings(x)
    elif isinstance(value, dict):
        for key in sorted(value, key=lambda k: _ABOVE.index(k) if k in _ABOVE else len(_ABOVE)):
            if key not in _NOT_READ:
                yield from _strings(value[key])


def _held(piece: p.Piece) -> dict[str, JsonValue]:
    return cast("dict[str, JsonValue]", piece.model_dump(mode="json", by_alias=True, exclude_none=True))


def _seen(text: str) -> str:
    """The words a reader sees in `text`, a link left out: a passage that became one is no longer a place."""
    return "".join("\0" if link else words for words, _, _, link in runs(text))


def _readable(piece: p.Piece) -> list[str]:
    return [_seen(text) for text in _strings(_held(piece))]


def _stands(entry: str, readable: Sequence[str]) -> bool:
    words = _seen(entry)
    return bool(words) and any(words in text for text in readable)


def typed(part: p.Piece) -> list[tuple[str, str]]:
    """Each string of the part, as `masked` gives it."""
    names = [s.name for s in part.series] if isinstance(part, p.Chart) else []
    return [masked(text) for text in (*_strings(_held(part)), *names)]


def masked(text: str) -> tuple[str, str]:
    """The words a reader sees in `text`, links' own among them, and the same with every fact's name blanked out."""
    spans = [words for words, *_ in runs(text)]
    return "".join(spans), "".join("\0" * len(words) if isinstance(words, Field) else words for words in spans)


def standing(part: p.Piece) -> list[str]:
    """The entries of the part's `toConfirm` that still stand."""
    readable = _readable(part)
    return [entry for entry in part.to_confirm or [] if _stands(entry, readable)]


def is_note(part: p.Piece) -> bool:
    if not isinstance(part, p.Text | p.Heading):
        return False
    words = "".join(words for words, *_ in runs(part.text))
    return any(sentence in words for wording in NOTES for sentence in wording)


def flat(pieces: Sequence[p.Piece]) -> Iterator[p.Piece]:
    """Each part, followed by what is still nested in it: a new columns part's parts, a slide's elements."""
    for piece in pieces:
        yield piece
        if isinstance(piece, p.Columns) and piece.parts:
            for column in piece.parts:
                yield from flat(column)
        elif isinstance(piece, p.Slide):
            yield from flat(piece.elements)


def _found(piece: p.Piece, left: Mapping[str, p.Fact | None]) -> list[tuple[tuple[int, int], ToFillItem]]:
    """What one part holds that is left to fill in, each with where it stands: which string, and how far into it."""
    readable = _readable(piece)
    found: list[tuple[tuple[int, int], ToFillItem]] = []
    for n, text in enumerate(_strings(_held(piece))):
        at = 0
        for words, *_ in runs(text):
            if isinstance(words, Field) and words.name in left:
                fact = left[words.name]
                label = fact.label if fact and fact.label else words.name
                found.append(((n, at), ToFillItem(kind="fact", name=words.name, words=label, piece_id=piece.id)))
            at += len(words)
    cells: list[tuple[tuple[int, int], str]] = []
    # A table's cells count together; its title and note are places of their own.
    rows = {_seen(cell) for row in piece.rows for cell in row} if isinstance(piece, p.Table) else set[str]()
    for entry in piece.to_confirm or []:
        words = _seen(entry)
        if not _PLACE.fullmatch(words) or not _stands(entry, readable):
            continue
        where = next((n, text.index(words)) for n, text in enumerate(readable) if words in text)
        if any(words in cell for cell in rows):
            cells.append((where, words))
        else:
            found.append((where, ToFillItem(kind="place", words=words, piece_id=piece.id)))
    if cells:
        where, words = min(cells)
        found.append((where, ToFillItem(kind="place", words=words, piece_id=piece.id)))
    if isinstance(piece, p.Chart) and not piece.categories:
        found.append(((0, 0), ToFillItem(kind="figures", words=piece.title or "", piece_id=piece.id)))
    return found


def to_fill(pieces: Sequence[p.Piece], values: Mapping[str, p.Fact], page: p.PageSettings) -> ToFill:
    """Every empty fact, place, empty chart and the note, once each, in the order of the page: parts first, then facts
    only a header or footer names, then required facts named nowhere."""
    named = facts.named(pieces, page)
    empty: dict[str, p.Fact | None] = {
        name: values.get(name) for name in named if name not in values or not values[name].value
    }
    items: list[ToFillItem] = []
    counted: set[str] = set()
    note_ids = [piece.id for piece in flat(pieces) if piece.id and is_note(piece)]
    noted = False

    def fact(name: str, piece_id: str | None) -> ToFillItem:
        held = values.get(name)
        return ToFillItem(kind="fact", name=name, words=held.label if held and held.label else name, piece_id=piece_id)

    heading = ""
    for piece in flat(pieces):
        if isinstance(piece, p.Heading):
            heading = _seen(piece.text)
        if not noted and is_note(piece):
            items.append(ToFillItem(kind="note", piece_ids=note_ids))
            noted = True
        for _, found in sorted(_found(piece, empty), key=lambda x: x[0]):
            item = found
            if item.name is None:
                if item.kind == "place" and isinstance(piece, p.Table):
                    title = piece.title or ""
                    name = heading if not title or _PLACE.search(title) else title
                    item = item.model_copy(update={"table": name or None})
                items.append(item)
            elif item.name not in counted:
                counted.add(item.name)
                items.append(item)
    for name in named:
        if name in empty and name not in counted:
            counted.add(name)
            items.append(fact(name, None))
    for name, held in values.items():
        if held.required and not held.value and name not in counted:
            items.append(fact(name, None))
    return ToFill(count=len(items), items=items)


def carried(old: p.Piece, new: p.Piece) -> list[str] | None:
    """The `toConfirm` of `new`, written over `old`: the entries of its own list that stand, or, where it says nothing
    of places, those of `old` that still do. A passage in brackets that is new to a string where a place just ended is
    that place reworded, so it is marked too."""
    entries = new.to_confirm
    if entries is None:
        entries = standing(old)
        ended = [words for entry in entries if _PLACE.fullmatch(words := _seen(entry))]
        for before, after in zip(_readable(old), _readable(new), strict=False):
            if any(words in before and words not in after for words in ended):
                entries += [x for x in _PLACE.findall(after) if x not in before and x not in entries]
    return standing(new.model_copy(update={"to_confirm": entries})) or None


def cut_apart(old: p.Piece, new: p.Piece, find: str) -> str | None:
    """The place that writing over `find` would end without having covered all of it."""
    left = standing(new)
    return next(
        (e for e in standing(old) if _PLACE.fullmatch(_seen(e)) and e not in left and _seen(e) not in _seen(find)),
        None,
    )


def shown_places(part: p.Piece) -> list[str]:
    """The words of each place that stands in the part, as a reader sees them: what a drawing highlights."""
    return [words for entry in standing(part) if _PLACE.fullmatch(words := _seen(entry))]
