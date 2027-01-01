# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A document's running header and footer as Word's own, so Word repeats them and numbers the pages. A paragraph holds
one line of each side, parted by tab stops. With a picture, the sides are the cells of a table with no lines, so the
words beside it stand at its top as on the screen."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Emu, Mm, Pt, RGBColor

from ops_contracts import pieces as p
from ops_contracts.facts import NAMED
from ops_documents.word_theme import chosen

_SIZE = 9
# How far from the paper's edge Word starts a header or footer when the margin leaves room for it, and the room kept
# between it and the text. One taller than that pushes the text on; the screen does the same.
_DISTANCE_MM = 12.7
# Printers leave the outer few millimetres blank.
_EDGE_MM = 5
_GAP_MM = 3.2
# The thin line under a header or over a footer lies in that room: its eighths of a point, and the points to the words.
_RULE, _TO_RULE = 6, 4
# What one line of words takes.
_LINE = Pt(_SIZE * 1.22)
# A character's width, roughly, to share a table's width between its sides.
_CHARACTER = Pt(_SIZE * 0.55)
# The paragraphs Word wants before or after a table, too low to see.
_SLIVER = Pt(1)
# Characters XML cannot hold.
_UNWRITABLE = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
# What would start a new line, or jump to the next tab stop, inside a header's or footer's line.
_BREAKS = re.compile(r"\r\n|[\t\r\n]")
_FIELDS = {"pageNumber": "PAGE", "pageCount": "NUMPAGES"}

# Puts the picture of one run into a Word run at a width in EMU, and the width and height it asks for.
type Place = Callable[[Any, p.ZonePicture, int], None]
type Size = Callable[[p.ZonePicture], tuple[int, int]]


@dataclass(frozen=True)
class Facts:
    """The item's facts as a file prints them: each value, and the label of one that has none."""

    values: Mapping[str, str] = field(default_factory=dict[str, str])
    labels: Mapping[str, str] = field(default_factory=dict[str, str])

    def mark(self, name: str) -> str:
        """What stands where a fact with no value is named, so no file has an empty gap there."""
        return f"[{self.labels.get(name) or name}]"


# The facts of the file being drawn.
FACTS: ContextVar[Facts] = ContextVar("facts")


def highlighted(run: Any) -> None:
    run.font.highlight_color = WD_COLOR_INDEX.YELLOW


def _filled(text: str) -> list[tuple[str, bool]]:
    """A header's or footer's words with each `{name}` become its value, and whether it is a missing one's mark. They
    carry no marks of their own, so a backslash stays as typed."""
    facts = FACTS.get()
    out: list[tuple[str, bool]] = []
    after = 0
    for found in NAMED.finditer(text):
        if name := found[1]:
            value = facts.values.get(name)
            out += [(text[after : found.start()], False), (value or facts.mark(name), not value)]
            after = found.end()
    out.append((text[after:], False))
    return [(words, missing) for words, missing in out if words]


def values(title: str, version: int, saved: date | None, paper: p.PageSize) -> Mapping[str, str]:
    """What the fields that Word does not work out read as, as the screen writes them."""
    # US paper writes the month first.
    us = paper in ("Letter", "Legal")
    day = "" if saved is None else f"{saved:%B} {saved.day}, {saved.year}" if us else f"{saved.day} {saved:%B %Y}"
    return {"title": title, "version": f"Version {version}", "date": day}


def clean(text: str) -> str:
    """`text` without the characters a Word file cannot hold; `word.build` puts all a file is made from through it."""
    return _UNWRITABLE.sub("", text)


def _one_line(text: str) -> str:
    return _BREAKS.sub(" ", text)


def _styled(run: Any, *, bold: bool = False, italic: bool = False) -> Any:
    run.bold, run.italic = bold or None, italic or None
    run.font.size = Pt(_SIZE)
    run.font.color.rgb = RGBColor.from_string(chosen().muted)
    return run


def _mark(run: Any, kind: str) -> None:
    mark = OxmlElement("w:fldChar")
    mark.set(qn("w:fldCharType"), kind)
    run._r.append(mark)  # pyright: ignore[reportPrivateUsage]


def _field(paragraph: Any, instruction: str) -> None:
    """A field Word works out: it shows 1 until then."""
    _mark(_styled(paragraph.add_run()), "begin")
    code = OxmlElement("w:instrText")
    code.set(qn("xml:space"), "preserve")
    code.text = f" {instruction} "
    _styled(paragraph.add_run())._r.append(code)  # pyright: ignore[reportPrivateUsage]
    _mark(_styled(paragraph.add_run()), "separate")
    _styled(paragraph.add_run("1"))
    _mark(_styled(paragraph.add_run()), "end")


def _pictured(zone: p.Zone) -> bool:
    return any(isinstance(run, p.ZonePicture) for side in _sides(zone) for line in side for run in line)


def _sides(zone: p.Zone) -> tuple[list[list[p.ZoneRun]], ...]:
    return zone.left, zone.center, zone.right


def _fitted(side: list[list[p.ZoneRun]], most: int, size: Size) -> float:
    """What one side's pictures are scaled by for the side to be at most `most` high."""
    tallest = [max((size(x)[1] for x in line if isinstance(x, p.ZonePicture)), default=0) for line in side]
    words = sum(_LINE for high in tallest if high <= _LINE)
    pictured = sum(high for high in tallest if high > _LINE)
    return min(1.0, (most - words) / pictured) if pictured else 1.0


def _height(side: list[list[p.ZoneRun]], scale: float, size: Size) -> int:
    """How tall one side is with its pictures drawn at `scale`."""
    return sum(
        max(_LINE, int(max((size(x)[1] for x in line if isinstance(x, p.ZonePicture)), default=0) * scale))
        for line in side
    )


def _held(zone: p.Zone, *, most: int, width: int, said: Mapping[str, str], size: Size) -> tuple[list[int], list[float]]:
    """The three cells' widths, and what each side's pictures are scaled by to stay inside its cell and inside `most`
    high, keeping their shape. The screen follows the same cases: packages/contracts/zone-cases.json."""
    sides = _sides(zone)
    scales = [_fitted(side, most, size) for side in sides]
    shares = _shares([_need(x, k, said, size) for x, k in zip(sides, scales, strict=True)], width)
    for n, side in enumerate(sides):
        widest = max((size(x)[0] for line in side for x in line if isinstance(x, p.ZonePicture)), default=0)
        if widest * scales[n] > shares[n]:
            scales[n] = shares[n] / widest
    return shares, scales


def _need(side: list[list[p.ZoneRun]], scale: float, said: Mapping[str, str], size: Size) -> int:
    """The width the side's longest line asks for."""

    def wide(run: p.ZoneRun) -> int:
        match run:
            case p.ZonePicture():
                return int(size(run)[0] * scale)
            case p.ZoneText():
                return sum(len(words) for words, _ in _filled(run.text)) * _CHARACTER
            case p.ZoneValue():
                return len(said.get(run.field, "000")) * _CHARACTER

    return max((sum(wide(run) for run in line) for line in side), default=0)


def _shares(needs: list[int], width: int) -> list[int]:
    """The three cells' widths, as the screen gives them: equal sides around a middle as wide as it needs, or, with
    no middle, what each side needs and half of what is left."""
    left, center, right = needs
    if center:
        middle = min(center + Pt(12), width * 2 // 3)
        return [(width - middle) // 2, middle, (width - middle) // 2]
    middle = Mm(1)
    rest = width - middle
    first = left + (rest - left - right) // 2 if left + right <= rest else rest * left // (left + right)
    return [first, middle, rest - first]


def _sliver(paragraph: Any, style: Any) -> None:
    paragraph.style = style
    paragraph.paragraph_format.line_spacing = _SLIVER
    _styled(paragraph.add_run()).font.size = _SLIVER


def _table(
    part: Any,
    style: Any,
    zone: p.Zone,
    *,
    edge: str,
    width: int,
    said: Mapping[str, str],
    size: Size,
    place: Place,
    shares: list[int],
    scales: list[float],
) -> list[Any]:
    """The zone as a table of one row, a cell a side, and the paragraphs around it."""
    first = part.paragraphs[0]
    table = part.add_table(rows=1, cols=3, width=Emu(width))
    table.autofit = False
    settings: Any = table._tbl.tblPr
    margins: Any = OxmlElement("w:tblCellMar")
    for side in ("left", "right"):
        margin = OxmlElement(f"w:{side}")
        margin.set(qn("w:w"), "0")
        margin.set(qn("w:type"), "dxa")
        margins.append(margin)
    settings.insert_element_before(margins, "w:tblLook")
    alignments = (WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER, WD_ALIGN_PARAGRAPH.RIGHT)
    for column, cell, lines, wide, scale, alignment in zip(
        table.columns, table.rows[0].cells, _sides(zone), shares, scales, alignments, strict=True
    ):
        column.width = cell.width = Emu(wide)

        def put(run: Any, shown: p.ZonePicture, scale: float = scale) -> None:
            place(run, shown, int(size(shown)[0] * scale))

        for n, line in enumerate(lines or [[]]):
            paragraph = cell.paragraphs[0] if n == 0 else cell.add_paragraph()
            paragraph.style, paragraph.alignment = style, alignment
            _write(paragraph, line, said, put)
    # A header or footer ends with a paragraph; a footer's gap to the text also needs one above its table.
    if edge == "Header":
        table._tbl.addnext(first._p)
        _sliver(first, style)
        return [first]
    last = part.add_paragraph()
    _sliver(first, style)
    _sliver(last, style)
    return [first, last]


def _write(paragraph: Any, line: list[p.ZoneRun], said: Mapping[str, str], place: Callable[..., None]) -> None:
    for run in line:
        match run:
            case p.ZoneText():
                for words, missing in _filled(run.text):
                    made = _styled(paragraph.add_run(_one_line(words)), bold=run.bold, italic=run.italic)
                    if missing:
                        highlighted(made)
            case p.ZonePicture():
                place(paragraph.add_run(), run)
            case p.ZoneValue() if run.field in _FIELDS:
                _field(paragraph, _FIELDS[run.field])
            case p.ZoneValue():
                _styled(paragraph.add_run(_one_line(said[run.field])))


def _band(
    part: Any,
    style: Any,
    zone: p.Zone,
    *,
    width: int,
    said: Mapping[str, str],
    size: Size,
    place: Place,
) -> list[Any]:
    """The zone written into a header or footer part with tab stops, and its paragraphs."""
    sides = _sides(zone)
    made: list[Any] = []
    for n in range(max(1, *(len(side) for side in sides))):
        paragraph = part.paragraphs[0] if n == 0 else part.add_paragraph()
        paragraph.style = style
        left, center, right = (side[n] if n < len(side) else [] for side in sides)
        stops = paragraph.paragraph_format.tab_stops
        made.append(paragraph)

        def put(run: Any, shown: p.ZonePicture) -> None:
            place(run, shown, size(shown)[0])

        _write(paragraph, left, said, put)
        for line, at, alignment in (
            (center, width // 2, WD_TAB_ALIGNMENT.CENTER),
            (right, width, WD_TAB_ALIGNMENT.RIGHT),
        ):
            if line:
                stops.add_tab_stop(Emu(at), alignment)
                _styled(paragraph.add_run("\t"))
                _write(paragraph, line, said, put)
    return made


def _ruled(paragraph: Any, side: str) -> None:
    line = OxmlElement(f"w:{side}")
    for name, value in (("val", "single"), ("sz", str(_RULE)), ("space", str(_TO_RULE)), ("color", chosen().line)):
        line.set(qn(f"w:{name}"), value)
    box: Any = OxmlElement("w:pBdr")
    box.append(line)
    settings = paragraph._p.get_or_add_pPr()
    settings.insert_element_before(box, "w:shd", "w:tabs", "w:spacing", "w:ind", "w:jc", "w:rPr", "w:sectPr")


def add_running(
    document: Any,
    settings: p.PageSettings,
    width: int,
    *,
    covered: bool = False,
    said: Mapping[str, str],
    size: Size,
    place: Place,
) -> dict[str, int]:
    """The header and footer of every page, and of the first when it has its own. `width` is the text's, in EMU.
    `covered` says a cover stands on page 1, whose header lies on its colour and so has no line.
    Returns about how high each one written is, by its name on the section; 0 for an empty one."""
    section = document.sections[0]
    every = (("header", settings.header), ("footer", settings.footer))
    bands = [(name, zone) for name, zone in every if zone != p.Zone()]
    if settings.different_first_page:
        section.different_first_page_header_footer = True
        # Each is made, empty when nothing was typed: page 1 would otherwise borrow none or another's.
        bands.append(("first_page_header", settings.first_header or p.Zone()))
        bands.append(("first_page_footer", settings.first_footer or p.Zone()))
    if not bands:
        return {}
    styles = {edge: document.styles[edge] for edge in ("Header", "Footer")}
    for style in styles.values():
        look = style.paragraph_format
        look.tab_stops.clear_all()
        look.space_before = look.space_after = Pt(0)
        look.line_spacing = 1.0
    # A header or footer takes a third of the page's height at most.
    most = section.page_height // 3
    tallest = {"Header": 0, "Footer": 0}
    heights: dict[str, int] = {}
    for name, zone in bands:
        edge = "Footer" if name.endswith("footer") else "Header"
        part = getattr(section, name)
        part.is_linked_to_previous = False
        if _pictured(zone):
            shares, scales = _held(zone, most=most, width=width, said=said, size=size)
            high = max(_height(x, k, size) for x, k in zip(_sides(zone), scales, strict=True))
            height = high + _SLIVER * (1 if edge == "Header" else 2)
            made = _table(
                part,
                styles[edge],
                zone,
                edge=edge,
                width=width,
                said=said,
                size=size,
                place=place,
                shares=shares,
                scales=scales,
            )
        else:
            lines = max(len(side) for side in _sides(zone))
            height = 0 if zone == p.Zone() else _LINE * max(1, lines)
            made = _band(part, styles[edge], zone, width=width, said=said, size=size, place=place)
        tallest[edge] = max(tallest[edge], height)
        heights[name] = height
        nearest, side = (made[-1], "bottom") if edge == "Header" else (made[0], "top")
        gap = Mm(_GAP_MM)
        if zone != p.Zone() and not (covered and name == "first_page_header"):
            _ruled(nearest, side)
            gap = Emu(gap - Pt(_TO_RULE + _RULE / 8))
        if edge == "Header":
            nearest.paragraph_format.space_after = gap
        else:
            nearest.paragraph_format.space_before = gap

    def distance(margin_mm: float, height: int) -> Emu:
        return Emu(max(Mm(_EDGE_MM), min(Mm(_DISTANCE_MM), Mm(margin_mm / 2), Mm(margin_mm - _GAP_MM) - height)))

    section.header_distance = distance(settings.margins.top, tallest["Header"])
    section.footer_distance = distance(settings.margins.bottom, tallest["Footer"])
    return heights
