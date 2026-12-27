# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Where on the page each extracted field came from: the cited quote's words found in the file's layout,
narrowed to the value's words when the value sits inside the quote, as one box per line and the ids of the layout
blocks (or table cells) those words are in.

A field gets boxes only when its quote is found on the page it cites, the rule its confidence already follows, so a
box never points at text the model made up. Boxes are `{page, x, y, w, h}`, fractions of the page from the top left.

Quotes come from the page Markdown, so its marks (`**`, `~~`, a heading's `#`) are dropped before matching. The words
are matched exactly, then loosely (an OCR misread, at FUZZY similarity); a quote that runs off the foot of its page
goes on at the top of the next. Group fields, list rows and records are all walked: a row's cells are found inside
their row's quote, and each row is looked for after the one before it, so a value repeated in every row is boxed in
its own. Every leaf says how it was `located`: `box` on its words, `page` on its page only, `text` with no page."""

from __future__ import annotations

import re
from collections.abc import Iterator
from difflib import SequenceMatcher

from ops_extract.checks import fold
from ops_extract.shapes import Box, Layout, LayoutWord, Located, Rect
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import Malformed, an_object, entries

# Words whose tops differ by less than this share of a word's height are on one line, so they share a box.
SAME_LINE = 0.5
# A table row the page text joins with " | " puts a separator in the quote that is not a word on the page.
SEPARATORS = {"|"}
# How alike a run of page words and a quote must be to be the quote when they are not the same words.
FUZZY = 0.9
# Markdown's emphasis, strike, code and heading marks, which are not on the page.
_MARKS = re.compile(r"\*+|~~|`+|__|^#+\s|(?<=\s)#+\s")
BOX, PAGE, TEXT = "box", "page", "text"
Words = dict[int, list[LayoutWord]]


def tokens(text: str) -> list[str]:
    """Folded words of `text`, without the row separators page text adds or Markdown's marks, as they are matched
    against layout words."""
    return [t for t in fold(_MARKS.sub(" ", text)).split() if t not in SEPARATORS]


def by_page(layout: Layout) -> Words:
    """The layout's boxed words by page, indexed once per read."""
    out: Words = {}
    for w in layout.get("words") or []:
        if w.get("box"):
            out.setdefault(w["page"], []).append(w)
    return out


def _matches(page_word: str, token: str, *, first: bool, last: bool) -> bool:
    """A quote can start inside a page word ("No.SYN-1" quoted as "SYN-1") or end inside one ("0101," as "0101")."""
    if page_word == token:
        return True
    return (first and page_word.endswith(token)) or (last and page_word.startswith(token))


def runs(words: list[LayoutWord], wanted: list[str]) -> Iterator[list[LayoutWord]]:
    """Every run of `words`, in reading order, whose folded text is `wanted`."""
    folded = [fold(w["text"]) for w in words]
    n = len(wanted)
    for start in range(len(words) - n + 1):
        if all(_matches(folded[start + i], t, first=i == 0, last=i == n - 1) for i, t in enumerate(wanted)):
            yield words[start : start + n]


def _find(words: list[LayoutWord], wanted: list[str]) -> list[LayoutWord] | None:
    """The first run of `words`, in reading order, whose folded text is `wanted`."""
    return next(runs(words, wanted), None)


def _fuzzy(words: list[LayoutWord], wanted: list[str]) -> list[LayoutWord] | None:
    """The run of as many words as `wanted` that is most like it, when at least FUZZY alike."""
    n, said = len(wanted), " ".join(wanted)
    best, at = FUZZY, None
    for start in range(len(words) - n + 1):
        run = words[start : start + n]
        alike = SequenceMatcher(None, " ".join(fold(w["text"]) for w in run), said).ratio()
        if alike >= best:
            best, at = alike, run
    return at


def _span(words: Words, page: int, wanted: list[str], cursor: int) -> tuple[list[LayoutWord], int] | None:
    """The run of `wanted` starting on `page` at or after word `cursor`, going on onto the next page when the quote
    runs off this one; exact, then loose. With the index after it on `page`, for the next row."""
    here = words.get(page, [])[cursor:]
    joined = here + words.get(page + 1, [])
    for find in (_find, _fuzzy):
        run = find(joined, wanted)
        if run is not None and run[0]["page"] == page:
            first = next(i for i, w in enumerate(here) if w is run[0])
            return run, cursor + first + sum(1 for w in run if w["page"] == page)
    return None


def union(words: list[LayoutWord]) -> Rect:
    """The box around `words`, as [x0, top, x1, bottom] fractions of the page."""
    boxes = [w["box"] for w in words]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def line_boxes(words: list[LayoutWord], page: int | None = None) -> list[Box]:
    """One box per line of `words`, each on its words' own page (a run carried onto the next page has a box on
    each)."""
    lines: list[tuple[int, list[Rect]]] = []
    for w in words:
        box = w["box"]
        last = lines[-1] if lines else None
        on = w["page"] if page is None else page
        if last is not None and last[0] == on and abs(box[1] - last[1][-1][1]) < SAME_LINE * max(box[3] - box[1], 1e-6):
            last[1].append(box)
        else:
            lines.append((on, [box]))
    out: list[Box] = []
    for number, boxes in lines:
        x0, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
        out.append(
            {"page": number, "x": round(x0, 4), "y": round(top, 4), "w": round(x1 - x0, 4), "h": round(bottom - top, 4)}
        )
    return out


def _inside(box: Rect | None, x: float, y: float) -> bool:
    return box is not None and box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _block_ids(layout: Layout, words: list[LayoutWord]) -> list[str]:
    """The block, or the table cell when the word is in one, holding each word's centre; each id once, in order."""
    ids: list[str] = []
    for w in words:
        blocks = [b for b in layout.get("blocks") or [] if b["page"] == w["page"]]
        box = w["box"]
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        for b in blocks:
            if not _inside(b.get("box"), cx, cy):
                continue
            cell = next((c for c in b.get("cells") or [] if _inside(c.get("box"), cx, cy)), None)
            found = cell["id"] if cell else b["id"]
            if found not in ids:
                ids.append(found)
            break
    return ids


def _quoted(words: Words, page: JsonValue, quote: JsonValue, cursor: int = 0) -> tuple[list[LayoutWord], int] | None:
    """The quote's run on its page from word `cursor`, with the index after it; None when it is not there."""
    if not isinstance(page, int) or isinstance(page, bool) or not quote:
        return None
    if not isinstance(quote, str):
        raise Malformed(f"quote {quote!r} is not text")
    quoted = tokens(quote)
    return _span(words, page, quoted, cursor) if quoted else None


def _narrowed(layout: Layout, run: list[LayoutWord], value: JsonValue) -> Located:
    """The run narrowed to the value's words when they sit inside it."""
    wanted = tokens(str(value)) if value is not None else []
    narrowed = _find(run, wanted) if wanted and len(wanted) < len(run) else None
    chosen = narrowed or run
    return {"boxes": line_boxes(chosen), "blocks": _block_ids(layout, chosen)}


def locate(
    layout: Layout, page: JsonValue, quote: JsonValue, value: JsonValue, *, words: Words | None = None
) -> Located | None:
    """The field's `{boxes, blocks}`, or None when the quote is not on its page or the page has no word boxes. The
    page and quote are a citation's as stored: a page that is no page number matches no words."""
    found = _quoted(words if words is not None else by_page(layout), page, quote)
    return _narrowed(layout, found[0], value) if found is not None else None


def printed(result: Json) -> JsonValue:
    """The text a field's value was printed as, which its box is narrowed to: the cleaned value when it is in the
    quote (a number without its label), else what the model said. A normalised value (a date as 2026-10-02, an amount
    as 1250.0) is not printed anywhere, so it is never used."""
    value, said = result.get("value"), result.get("extractedValue")
    quote = str(an_object(result.get("citation") or {}, "citation").get("quote") or "")
    if isinstance(value, str) and value and " ".join(tokens(value)) in " ".join(tokens(quote)):
        return value
    return said


def box_json(box: Box) -> Json:
    """A box as the JSON a field's result stores."""
    return {"page": box["page"], "x": box["x"], "y": box["y"], "w": box["w"], "h": box["h"]}


def _put(result: Json, found: Located | None) -> None:
    """A leaf's boxes and blocks, and how it was located."""
    citation = an_object(result.get("citation") or {}, "a citation")
    if found is not None and found["boxes"]:
        result["boxes"] = [box_json(b) for b in found["boxes"]]
        result["blocks"] = [*found["blocks"]]
        result["located"] = BOX
    elif isinstance(citation.get("page"), int) and citation.get("quote"):
        result["located"] = PAGE
    elif citation.get("quote"):
        result["located"] = TEXT


def with_boxes(out: Json, layout: Layout) -> Json:
    """The scored answer with `boxes` and `blocks` on every leaf whose quote was found, and `located` on every cited
    leaf: group fields, list rows (each found after the row before it) and their cells, single or several records."""
    words = by_page(layout)

    def place(fields: Json) -> None:
        for key, value in fields.items():
            result = an_object(value, f"field {key}")
            if isinstance(result.get("fields"), dict):
                place(an_object(result["fields"], f"field {key}'s fields"))
            elif isinstance(result.get("rows"), list):
                rows(entries(result["rows"]))
            else:
                citation = an_object(result.get("citation") or {}, f"field {key}'s citation")
                q = _quoted(words, citation.get("page"), citation.get("quote"))
                _put(result, _narrowed(layout, q[0], printed(result)) if q is not None else None)

    def rows(listed: list[JsonValue]) -> None:
        cursor: dict[int, int] = {}
        for item in listed:
            row = an_object(item, "a row")
            page = row.get("page")
            at = cursor.get(page, 0) if isinstance(page, int) else 0
            found = _quoted(words, page, row.get("quote"), at)
            if found is None and at:
                found = _quoted(words, page, row.get("quote"))  # rows out of reading order
            if found is not None and isinstance(page, int):
                cursor[page] = found[1]
            for key, value in an_object(row.get("cells") or {}, "a row's cells").items():
                cell = an_object(value, f"cell {key}")
                if isinstance(cell.get("fields"), dict) or isinstance(cell.get("rows"), list):
                    place({key: cell})
                else:
                    _put(cell, _narrowed(layout, found[0], printed(cell)) if found is not None else None)

    if "records" in out:
        for record in entries(out["records"]):
            place(an_object(an_object(record, "a record")["fields"], "a record's fields"))
    else:
        place(an_object(out.get("fields") or {}, "fields"))
    return out


def _number(b: Json, key: str) -> float:
    value = b[key]
    if not isinstance(value, int | float | str):
        raise Malformed(f"box {key} {value!r} is not a number")
    return float(value)


def boxes_of(value: JsonValue) -> list[Box]:
    """A field result's stored `boxes` read back; a box missing a part, or with a part that is no number, raises."""
    out: list[Box] = []
    for item in entries(value):
        b = an_object(item, "a box")
        page = b["page"]
        if not isinstance(page, int | float | str):
            raise Malformed(f"box page {page!r} is not a number")
        out.append(
            {"page": int(page), "x": _number(b, "x"), "y": _number(b, "y"), "w": _number(b, "w"), "h": _number(b, "h")}
        )
    return out
