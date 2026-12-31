# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The top of a document's first page, small enough to come with each row of a list. It is kept beside the version it
was taken from, so a list reads no item's bytes."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import JsonValue

from ops_contracts import pieces as p

MAX_PIECES = 8
MAX_TEXT = 280
MAX_ITEMS = 5
MAX_CELL = 40
MAX_COLUMNS = 4
MAX_ROWS = 5
MAX_POINTS = 8
MAX_SERIES = 3


def _short(text: str, most: int = MAX_TEXT) -> str:
    return text if len(text) <= most else f"{text[:most].rstrip()}…"


def _clipped(piece: p.Piece) -> p.Piece | None:
    match piece:
        case p.Heading() | p.Text():
            return piece.model_copy(update={"text": _short(piece.text)})
        case p.Bullets():
            return piece.model_copy(update={"items": [_short(i) for i in piece.items[:MAX_ITEMS]]})
        case p.Table():
            rows = [[_short(c, MAX_CELL) for c in row[:MAX_COLUMNS]] for row in piece.rows[:MAX_ROWS]]
            columns = [_short(c, MAX_CELL) for c in piece.columns[:MAX_COLUMNS]]
            return piece.model_copy(update={"columns": columns, "rows": rows})
        case p.Chart():
            series = [
                s.model_copy(update={"name": _short(s.name, MAX_CELL), "values": s.values[:MAX_POINTS]})
                for s in piece.series[:MAX_SERIES]
            ]
            categories = [_short(c, MAX_CELL) for c in piece.categories[:MAX_POINTS]]
            return piece.model_copy(update={"categories": categories, "series": series})
        case p.Cover():
            return piece
        case p.Image():
            return piece.model_copy(update={"alt": _short(piece.alt)})
        case _:
            return None


def preview(kind: p.ItemKind, pieces: Sequence[p.Piece]) -> list[dict[str, JsonValue]]:
    """The first pieces up to a page break, cut short. Empty for a deck or a sheet."""
    out: list[dict[str, JsonValue]] = []
    if kind != "document":
        return out
    for piece in pieces[:MAX_PIECES]:
        # The small page draws none of these, and what follows them still shows.
        if isinstance(piece, p.Figures | p.Facts | p.Signature | p.Columns):
            continue
        if (cut := _clipped(piece)) is None:
            break
        # The small page is one column: a part that stands in one is drawn like any other.
        out.append(cut.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"parent", "column"}))
        # The cover is the first page.
        if isinstance(piece, p.Cover):
            break
    return out
