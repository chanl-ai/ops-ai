# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A PDF read page by page: the text layer through pdfplumber, OCR where the page has no text layer or where pictures
cover enough of it, and the fields of a fillable form.

Text-layer words are grouped into lines (tops within 2 points, split where a gap is wider than three times the font
size, so two columns stay apart), lines into paragraphs where the gap to the next line is no more than 0.8 of a line's
height, and a line set larger than the body text is a heading. Heading levels and the body size are measured over the
whole file before any page is read, so a page read on its own (after a restart) gets the same levels as in one pass.
Table regions are cut out of the text so a table's cells are not read twice. A table that opens a page with the columns
of the table that closed the page before is that table continued: its rows are read under the first part's headings.
Prose set in columns is read down each column in turn, and a line printed in the top or bottom margin of most pages, at
the same height (a running head, a page number), is its own block marked as page furniture, so cleaning can drop it.
"""

from __future__ import annotations

import io
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from itertools import groupby, pairwise
from operator import itemgetter
from typing import Any, Literal, TypedDict, cast

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils.clustering import cluster_objects
from pdfplumber.utils.exceptions import PdfminerException
from pdfplumber.utils.text import WordExtractor
from PIL import Image

from ops_ingest.reading.drawing import draw
from ops_ingest.reading.forms import page_fields
from ops_ingest.reading.images import (
    OCR_OFF,
    Engines,
    as_words,
    ocr_blocks,
    ocr_page,
    ocr_words,
    quality,
)
from ops_ingest.reading.models import (
    NO_WORDS,
    Block,
    Box,
    Cell,
    FileFacts,
    Line,
    Page,
    ReadingError,
    ReadingSettings,
    Word,
    page_number_line,
    page_text,
)

MAX_PAGES = 2_000
# pdfplumber keeps every letter of a page it has read, about 3 MB a page. Pages up to this one are kept from the
# measuring to their own reading; later ones are let go and taken apart again, so memory does not grow with the file.
KEPT_PAGES = 50
OCR_RESOLUTION = 200
#: The most pixels a page is drawn at for OCR: 4,000 x 4,000, a letter page at about 450 DPI. A larger page is drawn
#: at a lower resolution, so a poster-sized page cannot exhaust memory.
MAX_RENDER_PIXELS = 16_000_000
#: Under `auto`, a page with a text layer whose pictures cover at least this share of it has its picture areas OCR'd.
#: Set from one sample (a half-scanned form at 25%) so a logo does not start OCR; each page records its share so the
#: line can be checked on real files.
MIXED_IMAGE_SHARE = 0.2
HEADING_RATIO = 1.15
TITLE_RATIO = 1.5
HEADING_MAX_CHARS = 150
#: The most space between two lines of one heading, as a share of its line height: set lines sit about 0.2 apart, and a
#: heading under another sits half a line or more below it.
WRAP_GAP = 0.4
#: A line that sits wholly in this share of the page at its top or bottom is in the margin (a running head, a page
#: number): it does not stand between the two parts of a table that runs over a page break.
MARGIN_SHARE = 0.08
#: The most two parts of one table differ in where a column starts or ends, in points.
COLUMN_DRIFT = 2.0
#: How far down its page a table must reach to go on over the page break, as a share of the page height: a table that
#: stops with room left under it has ended.
TABLE_FOOT_SHARE = 0.75
#: A column of prose holds at least this many lines, is at least this share of the text's width, and its typical line
#: fills this share of it with at least this many characters. Labels beside their values and the cells of a table
#: drawn without rules are short, so they stay in rows.
COLUMN_MIN_LINES = 3
COLUMN_MIN_SHARE = 0.25
COLUMN_FILL = 0.6
COLUMN_LINE_CHARS = 25
#: Columns inside a column are looked for this deep.
COLUMN_DEPTH = 3
#: On how many pages a line in the margin must be printed, at the same height (and on more than half of the pages with
#: text), to be page furniture. A heading or a sentence repeated inside the body of every page is content.
FURNITURE_MIN_PAGES = 3
_DIGITS = re.compile(r"\d+")
_CAPTION = re.compile(r"^table\b", re.IGNORECASE)
_NUMBERED = re.compile(r"^(\d+(\.\d+)*|[IVXLC]+|[A-Z])[.)]?\s")

Rect = tuple[float, float, float, float]


@dataclass
class _Segment:
    top: float
    bottom: float
    x0: float
    x1: float
    text: str
    size: float


@dataclass
class _Table:
    top: float
    x0: float
    box: Rect
    cells: list[Cell]
    #: Where its columns start and end across the page, in points, left to right.
    edges: list[float] = field(default_factory=list[float])
    #: Whether its first row looks like a heading row of its own: set in bold over rows that are not, or words over
    #: rows with numbers. The rows a table goes on with after a page break do not.
    titled: bool = False

    @property
    def headings(self) -> list[Cell]:
        return [c for c in self.cells if c.header]


class _Word(TypedDict):
    """A word as pdfplumber's `extract_words(extra_attrs=["size"])` gives it: page points, origin top left."""

    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float


class _Picture(TypedDict):
    """A picture's box as pdfplumber's `page.images` gives it, in page points."""

    x0: float
    x1: float
    top: float
    bottom: float


class _Info(TypedDict, total=False):
    """The document information dictionary keys read here; pdfplumber leaves values as the file holds them."""

    Title: object
    Author: object
    CreationDate: object
    ModDate: object


@dataclass
class _Sizes:
    body: float
    levels: dict[float, int] = field(default_factory=dict[float, int])
    #: By page number, the headings its first table is read under: those of the table it continues.
    continued: dict[int, list[Cell]] = field(default_factory=dict[int, list[Cell]])
    #: The lines printed in the top or bottom margin of most pages, as `_margin_lines` keys them.
    furniture: set[tuple[str, str, int]] = field(default_factory=set[tuple[str, str, int]])


def _frac(box: Rect, width: float, height: float) -> Box:
    x0, top, x1, bottom = box
    return [round(x0 / width, 4), round(top / height, 4), round(x1 / width, 4), round(bottom / height, 4)]


def _centre_in(box: Rect, rects: list[Rect]) -> bool:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return any(x0 <= cx <= x1 and top <= cy <= bottom for x0, top, x1, bottom in rects)


def _word_rect(word: _Word) -> Rect:
    return (float(word["x0"]), float(word["top"]), float(word["x1"]), float(word["bottom"]))


def _segments(words: list[_Word]) -> list[_Segment]:
    rows: list[list[_Word]] = []
    for w in sorted(words, key=lambda w: (float(w["top"]), float(w["x0"]))):
        if rows and abs(float(rows[-1][0]["top"]) - float(w["top"])) <= 2:
            rows[-1].append(w)
        else:
            rows.append([w])
    groups: list[list[_Word]] = []
    for row in rows:
        row.sort(key=lambda w: float(w["x0"]))
        current = [row[0]]
        for w in row[1:]:
            if float(w["x0"]) - float(current[-1]["x1"]) > 3 * float(w["size"]):
                groups.append(current)
                current = [w]
            else:
                current.append(w)
        groups.append(current)
    out: list[_Segment] = []
    for group in groups:
        text = " ".join(str(w["text"]) for w in group)
        chars = sum(len(str(w["text"])) for w in group) or 1
        size = sum(float(w["size"]) * len(str(w["text"])) for w in group) / chars
        out.append(
            _Segment(
                top=min(float(w["top"]) for w in group),
                bottom=max(float(w["bottom"]) for w in group),
                x0=min(float(w["x0"]) for w in group),
                x1=max(float(w["x1"]) for w in group),
                text=text,
                size=size,
            )
        )
    return out


def _wraps(above: _Segment, line: _Segment) -> bool:
    """Whether heading line `line` continues `above`: the same size, on the next line at line spacing, and not numbered.
    A heading under a title sits a paragraph gap below it (half a line or more) or starts with its number; two
    segments on one line (columns, a contents entry and its page number) never join."""
    height = max(above.bottom - above.top, 1.0)
    gap = line.top - above.bottom
    next_line = line.top >= above.top + 0.5 * height and gap <= WRAP_GAP * height
    return round(line.size, 1) == round(above.size, 1) and next_line and not _NUMBERED.match(line.text)


class _Mark(TypedDict):
    """Where pdfplumber found something on a page, in points from its top left."""

    x0: float
    x1: float
    top: float
    bottom: float


class _Rect(_Mark):
    fill: bool


class _Char(_Mark):
    text: str
    fontname: str


#: The thickest a drawn line between two rows is, and the shortest piece of one, in points.
RULE_THICK = 2.0
RULE_SHORT = 20.0


def _ruled(page: Any, taken: list[Rect]) -> list[Any]:
    """Tables drawn with lines between the rows and none between the columns, which pdfplumber's line search does not
    find. A web page printed to PDF draws each row's line in one piece per column, so the pieces' ends are the column
    edges: three or more such lines with the same ends are a table of two or more rows."""
    pieces: dict[float, set[tuple[float, float]]] = {}
    marks = [*cast(list[_Mark], page.rects), *cast(list[_Mark], page.lines)]
    for mark in marks:
        x0, x1, top, bottom = float(mark["x0"]), float(mark["x1"]), float(mark["top"]), float(mark["bottom"])
        if bottom - top <= RULE_THICK and x1 - x0 >= RULE_SHORT:
            pieces.setdefault(round(top), set()).add((round(x0), round(x1)))
    by_edges: dict[tuple[float, ...], list[float]] = {}
    for top, parts in pieces.items():
        ordered = sorted(parts)
        joined = all(a[1] == b[0] for a, b in pairwise(ordered))
        if len(ordered) >= 2 and joined:
            by_edges.setdefault((ordered[0][0], *(p[1] for p in ordered)), []).append(top)
    out: list[Any] = []
    for edges, tops in by_edges.items():
        if len(tops) < 3:
            continue
        tops.sort()
        # A line of text that crosses the last rule stands below the table, not in its last row.
        crossing = [
            float(w["top"])
            for w in cast(list[_Mark], page.extract_words())
            if float(w["top"]) < tops[-1] < float(w["bottom"]) and edges[0] - 1 <= float(w["x0"]) < edges[-1]
        ]
        rows = [*tops[:-1], min([tops[-1], *crossing])]
        box = (edges[0], rows[0], edges[-1], rows[-1])
        if any(box[0] < t[2] and t[0] < box[2] and box[1] < t[3] and t[1] < box[3] for t in taken):
            continue
        settings = {
            "vertical_strategy": "explicit",
            "horizontal_strategy": "explicit",
            "explicit_vertical_lines": list(edges),
            "explicit_horizontal_lines": rows,
        }
        out.extend(cast(list[Any], page.find_tables(settings)))
    return out


def _cuts_words(page: Any, found: Any) -> bool:
    """Whether a line between two columns runs through a word: boxes drawn over running text (a bar a web page keeps
    on screen, printed on top of the article), which are no table."""
    x0, top, x1, bottom = (float(v) for v in found.bbox)
    inner = {
        float(cell[0]) for row in found.rows for cell in cast(list[Any], row.cells) if cell and float(cell[0]) > x0 + 1
    }
    return any(
        float(w["x0"]) + 1 < edge < float(w["x1"]) - 1
        for w in cast(list[_Mark], page.extract_words())
        if top <= (float(w["top"]) + float(w["bottom"])) / 2 <= bottom and x0 <= float(w["x0"]) and float(w["x1"]) <= x1
        for edge in inner
    )


def _tables(page: Any, number: int) -> list[_Table]:
    width, height = float(page.width), float(page.height)
    out: list[_Table] = []
    drawn = [t for t in cast(list[Any], page.find_tables()) if not _cuts_words(page, t)]
    for t_index, found in enumerate(
        [*drawn, *_ruled(page, [cast(Rect, tuple(float(v) for v in t.bbox)) for t in drawn])]
    ):
        texts = cast(list[list[str | None]], found.extract())
        cells: list[Cell] = []
        header_row: int | None = None
        for r_index, row in enumerate(found.rows):
            raw = cast(list[Any], row.cells)
            for c_index, cell in enumerate(raw):
                if cell is None:
                    continue  # covered by a merged cell to its left
                span = 1
                while c_index + span < len(raw) and raw[c_index + span] is None:
                    span += 1
                text = " ".join((texts[r_index][c_index] or "").split())
                if text and header_row is None:
                    header_row = r_index
                rect = cast(Rect, tuple(float(v) for v in cell))
                cells.append(
                    Cell(
                        id=f"p{number}.t{t_index}.r{r_index}.c{c_index}",
                        row=r_index,
                        col=c_index,
                        col_span=span,
                        text=text,
                        box=_frac(rect, width, height),
                    )
                )
        if header_row is None:
            continue
        for cell in cells:
            cell.header = cell.row == header_row
        x0, top, x1, bottom = (float(v) for v in found.bbox)
        sides = {
            float(v) for row in found.rows for cell in cast(list[Any], row.cells) if cell for v in (cell[0], cell[2])
        }
        titled = _titled(page, found, header_row, cells)
        out.append(_Table(top=top, x0=x0, box=(x0, top, x1, bottom), cells=cells, edges=sorted(sides), titled=titled))
    return out


def _bold(page: Any, row: Any) -> bool | None:
    """Whether the row's letters are all set in a bold font; None for a row with no letters."""
    x0, top, x1, bottom = (float(v) for v in row.bbox)
    fonts = [
        str(c.get("fontname", ""))
        for c in cast(list[_Char], page.chars)
        if str(c.get("text", "")).strip()
        and x0 <= (float(c["x0"]) + float(c["x1"])) / 2 <= x1
        and top <= (float(c["top"]) + float(c["bottom"])) / 2 <= bottom
    ]
    return all("bold" in f.lower() for f in fonts) if fonts else None


def _titled(page: Any, found: Any, header_row: int, cells: list[Cell]) -> bool:
    rows = cast(list[Any], found.rows)
    below = [c for c in cells if c.row > header_row and c.text]
    if not below:
        return False
    if _bold(page, rows[header_row]) and any(_bold(page, r) is False for r in rows[header_row + 1 :]):
        return True
    first = [c.text for c in cells if c.row == header_row and c.text]
    return not any(ch.isdigit() for text in first for ch in text) and any(ch.isdigit() for c in below for ch in c.text)


def _in_margin(segment: _Segment, height: float) -> bool:
    return segment.bottom <= MARGIN_SHARE * height or segment.top >= (1 - MARGIN_SHARE) * height


_Printed = tuple[str, str, int]


def _margin_lines(segments: list[_Segment], height: float) -> list[tuple[_Printed, _Segment]]:
    """The page's lines in its top and bottom margins, each keyed by its end of the page, its text with every number
    levelled (so "Page 3 of 9" and "Page 4 of 9" are one line) and the height it is printed at."""
    out: list[tuple[_Printed, _Segment]] = []
    for segment in segments:
        if _in_margin(segment, height):
            end = "top" if segment.bottom <= MARGIN_SHARE * height else "bottom"
            out.append(((end, _DIGITS.sub("#", segment.text), round(segment.top)), segment))
    return out


def _furniture(layer: _Layer, height: float, known: set[_Printed]) -> dict[int, str]:
    """The page's furniture lines by `id`, each with the end of the page it is printed at."""
    return {id(segment): key[0] for key, segment in _margin_lines(layer.segments, height) if key in known}


def _opens(layer: _Layer, height: float, furniture: dict[int, str]) -> _Table | None:
    """The table the page's content starts with: nothing but margin lines and furniture above it."""
    if not layer.tables:
        return None
    table = min(layer.tables, key=lambda t: t.top)
    above = [s for s in layer.segments if s.top < table.top and not _in_margin(s, height) and id(s) not in furniture]
    return None if above else table


def _closes(layer: _Layer, height: float, furniture: dict[int, str]) -> _Table | None:
    """The table the page's content ends with: nothing but margin lines and furniture below it."""
    if not layer.tables:
        return None
    table = max(layer.tables, key=lambda t: t.box[3])
    below = [s for s in layer.segments if s.top > table.box[3] and not _in_margin(s, height) and id(s) not in furniture]
    return None if below else table


def _span(item: _Segment | _Table) -> Rect:
    return item.box if isinstance(item, _Table) else (item.x0, item.top, item.x1, item.bottom)


def _prose(lines: list[_Segment], extent: float) -> bool:
    """Whether the lines are a column of prose: enough of them, wide enough, and most filling the column."""
    if len(lines) < COLUMN_MIN_LINES:
        return False
    width = max(s.x1 for s in lines) - min(s.x0 for s in lines)
    widths = sorted(s.x1 - s.x0 for s in lines)
    chars = sorted(len(s.text) for s in lines)
    middle = len(lines) // 2
    return (
        width >= COLUMN_MIN_SHARE * extent
        and widths[middle] >= COLUMN_FILL * width
        and chars[middle] >= COLUMN_LINE_CHARS
    )


def _gutter(items: list[_Segment | _Table]) -> float | None:
    """Where the right-hand column of prose starts, when the lines stand in two columns side by side: a column of
    prose on each side of it, the two sharing at least half of the shorter one's height. Of several places, the one
    the fewest lines cross."""
    lines = [i for i in items if isinstance(i, _Segment)]
    if len(lines) < 2 * COLUMN_MIN_LINES:
        return None
    extent = max(s.x1 for s in lines) - min(s.x0 for s in lines)
    best: tuple[int, float] | None = None
    for start in sorted({s.x0 for s in lines}):
        left = [s for s in lines if s.x1 <= start]
        right = [s for s in lines if s.x0 >= start]
        if not (_prose(left, extent) and _prose(right, extent)):
            continue
        tops = min(s.top for s in left), min(s.top for s in right)
        bottoms = max(s.bottom for s in left), max(s.bottom for s in right)
        shorter = min(bottoms[0] - tops[0], bottoms[1] - tops[1])
        if min(bottoms) - max(tops) < 0.5 * shorter:
            continue
        crossing = len(lines) - len(left) - len(right)
        if best is None or crossing < best[0]:
            best = (crossing, start)
    return best[1] if best else None


def _reading_order(items: list[_Segment | _Table], depth: int = 0) -> list[_Segment | _Table]:
    """The lines and tables in the order a person reads them: top to bottom, and where prose stands in two columns,
    down the left one and then the right one. A line or table that crosses both columns (a title, a wide table) ends
    the columns above it, which are read before it."""
    ordered = sorted(items, key=lambda i: (_span(i)[1], _span(i)[0]))
    gutter = _gutter(ordered) if depth < COLUMN_DEPTH else None
    if gutter is None:
        return ordered
    out: list[_Segment | _Table] = []
    left: list[_Segment | _Table] = []
    right: list[_Segment | _Table] = []

    def close() -> None:
        out.extend([*_reading_order(left, depth + 1), *_reading_order(right, depth + 1)])
        left.clear()
        right.clear()

    for item in ordered:
        x0, _, x1, _ = _span(item)
        if x1 <= gutter:
            left.append(item)
        elif x0 >= gutter:
            right.append(item)
        else:
            close()
            out.append(item)
    close()
    return out


def _same_columns(first: _Table, second: _Table) -> bool:
    return len(first.edges) == len(second.edges) and all(
        abs(a - b) <= COLUMN_DRIFT for a, b in zip(first.edges, second.edges, strict=True)
    )


def _under(table: _Table, headings: list[Cell]) -> None:
    """Puts the headings of the table's first part above its rows, which all become rows of values."""
    stem = table.cells[0].id.rsplit(".r", 1)[0]
    for cell in table.cells:
        cell.row += 1
        cell.header = False
        cell.id = f"{stem}.r{cell.row}.c{cell.col}"
    # The headings are drawn on the first part's page only, so here they have no box.
    table.cells[:0] = [
        h.model_copy(update={"id": f"{stem}.r0.c{h.col}", "row": 0, "box": None, "header": True}) for h in headings
    ]


@dataclass
class _Layer:
    segments: list[_Segment]
    tables: list[_Table]
    words: list[_Word]


# How a /Rotate page's text runs as shown: drawn upright on the unturned page, its letters run top to bottom at 90,
# right to left at 180 and bottom to top at 270, so pdfplumber reads them in that order or they come out reversed.
_Dir = Literal["ttb", "btt", "ltr", "rtl"]


class _Turned(TypedDict, total=False):
    char_dir: _Dir
    line_dir: _Dir
    char_dir_rotated: _Dir
    line_dir_rotated: _Dir


_TURNED: dict[int, _Turned] = {
    90: {"char_dir_rotated": "ttb", "line_dir_rotated": "rtl"},
    180: {"char_dir": "rtl", "line_dir": "btt"},
    270: {"char_dir_rotated": "btt", "line_dir_rotated": "ltr"},
}


def _words(page: Any) -> list[_Word]:
    """The page's words in page points as shown, with the font size each was set in."""
    turn = int(page.rotation or 0) % 360
    chars = page.chars
    if turn in (90, 270):
        # pdfplumber gives a sideways letter's advance as its `size`, so every letter would differ and end its own
        # word; across the line its box is the font size.
        chars = [{**c, "size": float(c["x1"]) - float(c["x0"])} if not c["upright"] else c for c in chars]
    found = WordExtractor(extra_attrs=["size"], **_TURNED.get(turn, _Turned())).extract_words(chars)
    return [cast(_Word, w) for w in found]


# How far, in points, two words' boxes must cross each way to count as drawn one over the other.
OVER_WORD = 2.0
# A filled box taller than this, in points, is a panel of the page and not a bar or button laid over it.
BAR_TALL = 100.0


def _overlaid(page: Any, words: list[_Word]) -> list[_Word]:
    """The words of a bar or button a web page keeps on screen, printed over the article: a line of words that lies
    wholly inside a small filled box and crosses words of a line that runs out of the box. Words in a filled box that
    cross nothing (a callout, a table's heading row) are the page's own text."""
    out: list[_Word] = []
    boxes = [_word_rect(w) for w in words]
    for rect in cast(list[_Rect], page.rects):
        if not rect.get("fill") or float(rect["bottom"]) - float(rect["top"]) > BAR_TALL:
            continue
        x0, top, x1, bottom = float(rect["x0"]), float(rect["top"]), float(rect["x1"]), float(rect["bottom"])
        inside = {i for i, b in enumerate(boxes) if x0 <= b[0] and b[2] <= x1 and top <= b[1] and b[3] <= bottom}
        lines: dict[int, list[int]] = {}
        for i, b in enumerate(boxes):
            lines.setdefault(round(b[1]), []).append(i)
        kept = [line for line in lines.values() if inside.issuperset(line)]
        under = [boxes[j] for line in lines.values() if not inside.issuperset(line) for j in line]
        for line in kept:
            if any(
                min(boxes[i][2], b[2]) - max(boxes[i][0], b[0]) > OVER_WORD
                and min(boxes[i][3], b[3]) - max(boxes[i][1], b[1]) > OVER_WORD
                for i in line
                for b in under
            ):
                out.extend(words[i] for i in line)
    return out


_DRAWN_ALIKE = itemgetter("upright", "text", "fontname", "size")


def _letters_once(page: Any) -> Any:
    """The page with each letter once: a browser's print to PDF draws bold text twice, a fraction of a point apart.
    pdfplumber's own `dedupe_chars` keeps the same letters but searches the whole page for each one, about a second
    for a dense page."""
    kept: set[int] = set()
    for _, alike in groupby(sorted(page.chars, key=_DRAWN_ALIKE), key=_DRAWN_ALIKE):
        for line in cluster_objects(list(alike), itemgetter("doctop"), 1):
            for spot in cluster_objects(line, itemgetter("x0"), 1):
                kept.add(id(min(spot, key=itemgetter("doctop", "x0"))))

    def once(drawn: Any) -> bool:
        return drawn["object_type"] != "char" or id(drawn) in kept

    return page.filter(once)


def _layer(page: Any, number: int) -> _Layer:
    page = _letters_once(page)
    tables = _tables(page, number)
    words = _words(page)
    if int(page.rotation or 0) % 360 == 0:
        over = _overlaid(page, words)
        words = [w for w in words if not any(w is o for o in over)]
    rects = [t.box for t in tables]
    outside = [w for w in words if not _centre_in(_word_rect(w), rects)]
    return _Layer(_segments(outside) if outside else [], tables, words)


def _image_rects(page: Any) -> list[Rect]:
    width, height = float(page.width), float(page.height)
    out: list[Rect] = []
    for image in cast(list[_Picture], page.images):
        x0, top = max(0.0, float(image["x0"])), max(0.0, float(image["top"]))
        x1, bottom = min(width, float(image["x1"])), min(height, float(image["bottom"]))
        if x1 > x0 and bottom > top:
            out.append((x0, top, x1, bottom))
    return out


def _covered(rects: list[Rect], width: float, height: float) -> float:
    """The share of the page under at least one picture, overlaps counted once."""
    if not rects or width <= 0 or height <= 0:
        return 0.0
    xs = sorted({x for r in rects for x in (r[0], r[2])})
    ys = sorted({y for r in rects for y in (r[1], r[3])})
    area = 0.0
    for x0, x1 in pairwise(xs):
        for y0, y1 in pairwise(ys):
            if any(r[0] <= x0 and x1 <= r[2] and r[1] <= y0 and y1 <= r[3] for r in rects):
                area += (x1 - x0) * (y1 - y0)
    return round(area / (width * height), 4)


def _merged(rects: list[Rect]) -> list[Rect]:
    """Overlapping pictures as one area, so the same pixels are not OCR'd twice."""
    areas = list(rects)
    changed = True
    while changed:
        changed = False
        for i in range(len(areas)):
            for j in range(i + 1, len(areas)):
                a, b = areas[i], areas[j]
                if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                    areas[i] = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
                    del areas[j]
                    changed = True
                    break
            if changed:
                break
    return areas


class PdfFile:
    """An open PDF. `page(n)` reads one page; `facts` is known once it is open."""

    def __init__(self, data: bytes, *, filename: str, settings: ReadingSettings, engines: Engines) -> None:
        try:
            self._pdf = pdfplumber.open(io.BytesIO(data))
            count = len(self._pdf.pages)
        except (PdfminerException, PDFSyntaxError, ValueError, KeyError, TypeError) as exc:
            # A PDF that opens without a password (printing or copying restricted) is read; one that needs a
            # password to open is locked, which the person fixes by sending an unlocked copy.
            if isinstance(exc.__cause__ or (exc.args[0] if exc.args else None), PDFPasswordIncorrect):
                raise ReadingError("locked_file", f"{filename} needs a password to open") from exc
            raise ReadingError("unreadable_file", f"{filename} is not a readable PDF: {exc}") from exc
        if count > MAX_PAGES:
            self._pdf.close()
            raise ReadingError("too_many_pages", f"{filename} has {count} pages; the limit is {MAX_PAGES}")
        meta = cast(_Info, self._pdf.metadata or {})  # pyright: ignore[reportUnknownMemberType]
        self.facts = FileFacts(
            filename=filename,
            mime_type="application/pdf",
            size_bytes=len(data),
            page_count=count,
            title=str(meta.get("Title") or "").strip() or None,
            author=str(meta.get("Author") or "").strip() or None,
            created=str(meta.get("CreationDate") or "") or None,
            modified=str(meta.get("ModDate") or "") or None,
        )
        self._settings = settings
        self._engines = engines
        self._sizes: _Sizes | None = None

    def close(self) -> None:
        self._pdf.close()

    def _let_go(self, page: Any, number: int) -> None:
        if number > KEPT_PAGES:
            page.close()

    def measure(self) -> None:
        if self._settings.ocr != "always":
            self._measure()

    def _measure(self) -> _Sizes:
        """The body text size (the size most characters are set in) and each heading size's level, over every page's
        text outside tables."""
        if self._sizes is None:
            counts: Counter[float] = Counter()
            segments: list[_Segment] = []
            layers: dict[int, _Layer] = {}
            printed: Counter[tuple[str, str, int]] = Counter()
            for number, page in enumerate(self._pdf.pages, start=1):
                read = _layer(page, number) if page.chars else None
                self._let_go(page, number)
                if read is None:
                    continue
                layers[number] = _Layer(read.segments, read.tables, [])
                printed.update({key for key, _ in _margin_lines(read.segments, float(page.height))})
                segments.extend(read.segments)
                # Summed line by line: a mapping keyed by size keeps one line per size, so a page's last short body
                # line weighs less than its footnote, the footnote's size reads as the body and every body line
                # becomes a heading with no text under it.
                for s in read.segments:
                    counts[round(s.size, 1)] += len(s.text)
            furniture = {k for k, n in printed.items() if n >= FURNITURE_MIN_PAGES and n > len(layers) / 2}
            continued: dict[int, list[Cell]] = {}
            # The table that closed the page before, with the headings it was read under.
            open_table: tuple[_Table, list[Cell]] | None = None
            for number, page in enumerate(self._pdf.pages, start=1):
                layer = layers.get(number)
                if layer is None:
                    open_table = None
                    continue
                height = float(page.height)
                marked = _furniture(layer, height, furniture)
                first, last = _opens(layer, height, marked), _closes(layer, height, marked)
                if open_table and first and not first.titled and _same_columns(open_table[0], first):
                    before = [h.text for h in open_table[1]]
                    # A part that draws the headings again already reads under them.
                    continued.update({} if [h.text for h in first.headings] == before else {number: open_table[1]})
                if last is None or last.box[3] < TABLE_FOOT_SHARE * height:
                    open_table = None
                else:
                    open_table = (last, continued[number] if last is first and number in continued else last.headings)
            body = counts.most_common(1)[0][0] if counts else 0.0
            sizes = sorted(
                {round(s.size, 1) for s in segments if body and s.size >= body * HEADING_RATIO}, reverse=True
            )
            self._sizes = _Sizes(
                body=body,
                levels={size: i + 1 for i, size in enumerate(sizes)},
                continued=continued,
                furniture=furniture,
            )
        return self._sizes

    def needs_ocr(self, number: int) -> bool:
        """Whether reading the page runs OCR under these settings: cheap, from the text layer and picture boxes only."""
        mode = self._settings.ocr
        if mode == "off":
            return False
        page = self._pdf.pages[number - 1]
        if mode == "always" or not page.chars:
            return True
        return _covered(_image_rects(page), float(page.width), float(page.height)) >= MIXED_IMAGE_SHARE

    def page(self, number: int) -> Page:
        started = time.perf_counter()
        page_obj = self._pdf.pages[number - 1]
        width, height = float(page_obj.width), float(page_obj.height)
        rects = _image_rects(page_obj)
        share = _covered(rects, width, height)
        fields = page_fields(
            page_obj.page_obj.attrs.get("Annots"),
            number,
            width=width,
            height=height,
            rotation=int(page_obj.rotation or 0),
        )
        mode = self._settings.ocr
        if mode == "always" or (not page_obj.chars and mode == "auto"):
            read = ocr_page(number, self._render(page_obj), self._engines.get(), width=width, height=height)
        elif not page_obj.chars:
            read = Page(number=number, width=width, height=height, source="none", unread_reason=OCR_OFF)
        else:
            read = self._text_page(
                page_obj, number, width=width, height=height, rects=rects if mode == "auto" else [], share=share
            )
        read.image_share = share
        read.form_fields = fields
        if read.unread_code == NO_WORDS and fields:
            read.warnings.append("The page has no text, but its form fields were read.")
        read.duration_ms = round((time.perf_counter() - started) * 1000)
        self._let_go(page_obj, number)
        return read

    def _render(self, page: Any) -> Image.Image:
        """The page drawn for OCR at `OCR_RESOLUTION`, or lower when that would pass `MAX_RENDER_PIXELS`."""
        inches = float(page.width) * float(page.height) / (72 * 72)
        resolution = min(float(OCR_RESOLUTION), math.sqrt(MAX_RENDER_PIXELS / inches)) if inches > 0 else OCR_RESOLUTION
        return draw(page, math.floor(resolution))

    def _text_page(
        self, page: Any, number: int, *, width: float, height: float, rects: list[Rect], share: float
    ) -> Page:
        sizes = self._measure()
        layer = _layer(page, number)
        if number in sizes.continued:
            _under(min(layer.tables, key=lambda t: t.top), sizes.continued[number])
        blocks = self._blocks(layer, number, sizes, width, height)
        words = [
            Word(text=str(w["text"]), box=_frac(_word_rect(w), width, height), confidence=1.0) for w in layer.words
        ]
        mixed = bool(rects) and share >= MIXED_IMAGE_SHARE
        ocr = None
        if mixed:
            found = self._picture_words(page, rects, layer.words, width, height)
            ocr = quality(found)
            if found:
                extra = ocr_blocks(number, found, first_id=len(blocks))
                tops = [b.box[1] if b.box else 0.0 for b in blocks if not b.furniture]
                if tops == sorted(tops):
                    # Stable: text blocks keep their order, each OCR'd paragraph lands by where it starts on the page.
                    blocks = sorted([*blocks, *extra], key=lambda b: b.box[1] if b.box else 0.0)
                else:
                    # Text read in columns is not in order of height, so the pictures' words follow it.
                    blocks = [*blocks, *extra]
                words.extend(as_words(found))
        for i, block in enumerate(blocks):
            block.order = i
        return Page(
            number=number,
            width=width,
            height=height,
            source="mixed" if mixed else "text",
            text=page_text(blocks),
            blocks=blocks,
            words=words,
            ocr=ocr,
        )

    def _picture_words(
        self, page: Any, rects: list[Rect], text_words: list[_Word], width: float, height: float
    ) -> list[tuple[Any, Box]]:
        """Words OCR'd from the page's picture areas, leaving out any that sit on a text-layer word: a scan carrying
        its own OCR text layer would otherwise be read twice."""
        engine = self._engines.get()
        drawn = self._render(page)
        sx, sy = drawn.width / width, drawn.height / height
        taken = [_word_rect(w) for w in text_words]
        out: list[tuple[Any, Box]] = []
        for x0, top, x1, bottom in _merged(rects):
            crop = drawn.crop((round(x0 * sx), round(top * sy), round(x1 * sx), round(bottom * sy)))
            region = [x0 / width, top / height, x1 / width, bottom / height]
            for word, box in ocr_words(engine, crop, region):
                on_page = (box[0] * width, box[1] * height, box[2] * width, box[3] * height)
                if not _centre_in(on_page, taken):
                    out.append((word, box))
        return out

    def _blocks(self, layer: _Layer, number: int, sizes: _Sizes, width: float, height: float) -> list[Block]:
        marked = _furniture(layer, height, sizes.furniture)
        body: list[_Segment | _Table] = [s for s in layer.segments if id(s) not in marked]
        ends = {end: sorted((s for s in layer.segments if marked.get(id(s)) == end), key=lambda s: (s.top, s.x0))
                for end in ("top", "bottom")}  # fmt: skip
        events = [*ends["top"], *_reading_order([*body, *layer.tables]), *ends["bottom"]]
        blocks: list[Block] = []
        paragraph: list[_Segment] = []
        previous: _Segment | None = None
        # The last line of the heading just added, while nothing else has followed it.
        heading: _Segment | None = None

        def add(**values: Any) -> None:
            blocks.append(Block(id=f"p{number}.b{len(blocks)}", **values))

        def flush() -> None:
            if paragraph:
                lines = [Line(text=s.text, box=_frac((s.x0, s.top, s.x1, s.bottom), width, height)) for s in paragraph]
                rect = (
                    min(s.x0 for s in paragraph),
                    min(s.top for s in paragraph),
                    max(s.x1 for s in paragraph),
                    max(s.bottom for s in paragraph),
                )
                box = _frac(rect, width, height)
                add(
                    kind="paragraph",
                    text=" ".join(s.text for s in paragraph),
                    box=box,
                    lines=lines,
                    furniture=page_number_line(box, lines),
                )
                paragraph.clear()

        for item in events:
            if not isinstance(item, _Table) and id(item) in marked:
                # A running head or page number is no part of the paragraph beside it.
                flush()
                rect = (item.x0, item.top, item.x1, item.bottom)
                line = Line(text=item.text, box=_frac(rect, width, height))
                add(kind="paragraph", text=item.text, box=line.box, lines=[line], furniture=True)
                previous = heading = None
                continue
            if isinstance(item, _Table):
                caption = paragraph.pop().text if paragraph and _CAPTION.match(paragraph[-1].text) else None
                flush()
                text = "\n".join(c.text for c in item.cells if c.text)
                add(kind="table", text=text, box=_frac(item.box, width, height), cells=item.cells, caption=caption)
                previous = heading = None
                continue
            size = round(item.size, 1)
            if size in sizes.levels and len(item.text) <= HEADING_MAX_CHARS:
                flush()
                rect = (item.x0, item.top, item.x1, item.bottom)
                if heading is not None and _wraps(heading, item) and blocks[-1].level == sizes.levels[size]:
                    # A heading set over two lines is one heading: read as two, the first holds nothing and the
                    # second names every section after it, as "Advisory Guide" did for "House View and Advisory Guide".
                    joined = f"{blocks[-1].text} {item.text}"
                    if len(joined) <= HEADING_MAX_CHARS:
                        first = blocks[-1].box or [0.0, 0.0, 0.0, 0.0]
                        top = (min(first[0] * width, item.x0), first[1] * height)
                        whole = (*top, max(first[2] * width, item.x1), item.bottom)
                        blocks[-1] = blocks[-1].model_copy(update={"text": joined, "box": _frac(whole, width, height)})
                        heading = item
                        continue
                kind = "title" if number == 1 and item.size >= sizes.body * TITLE_RATIO else "heading"
                add(kind=kind, text=item.text, box=_frac(rect, width, height), level=sizes.levels[size])
                heading = item
                previous = None
                continue
            heading = None
            line_height = max(item.bottom - item.top, 1.0)
            if previous is not None and item.top - previous.bottom > 0.8 * line_height:
                flush()
            paragraph.append(item)
            previous = item
        flush()
        return blocks
