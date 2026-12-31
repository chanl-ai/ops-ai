# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A written document drawn as a Word file, part by part in order. The paper size, orientation and margins are taken
from the item, and its running header and footer are Word's own (word_running). A chart is a Word chart with its
values in a workbook beside it."""

from __future__ import annotations

import io
import itertools
import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date
from functools import partial
from typing import Any, TypedDict, cast

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.image.exceptions import UnrecognizedImageError
from docx.image.image import Image as Picture
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement, parse_xml  # pyright: ignore[reportUnknownVariableType]
from docx.oxml.ns import nsdecls, qn
from docx.shared import Emu, Mm, Pt, RGBColor
from docx.table import _Cell  # pyright: ignore[reportPrivateUsage]
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from PIL import Image, ImageOps
from pydantic import BaseModel, JsonValue

from ops_contracts import pieces as p
from ops_document_model.marks import Field, runs
from ops_document_model.places import is_note, shown_places
from ops_documents.word_chart import add_chart, target_said
from ops_documents.word_running import FACTS, Facts, add_running, clean, highlighted, values
from ops_documents.word_theme import DEFAULT, choose, chosen
from ops_office.cover_lines import picture as cover_lines
from ops_service_kit.logging import get_logger

MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
log = get_logger("ops_documents.word")
# Millimetres, portrait.
_PAPER = {"A4": (210, 297), "Letter": (216, 279), "Legal": (216, 356)}
_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
}
_HEADINGS = ("Title", *(f"Heading {n}" for n in range(1, 7)), "Caption", "Quote", "Intense Quote")
# Between two columns, and how high a chart in one is as a percent of its width where none is set.
_BETWEEN, _COLUMN_CHART = int(Pt(20)), 66
# The air a second level heading has above it, in points.
_ABOVE_COLUMNS = 10
# A picture's own pixel is a ninety-sixth of an inch, as on screen.
_EMU_PER_PIXEL = 914400 // 96


class BadPicture(Exception):
    """A picture Word cannot hold, by its file id."""


# The most pixels a picture saved again may have, 4096 by 3072: a much larger one takes more memory than a drawing is
# allowed, and the refusal would then name no picture.
_PIXELS_MAX = 12_600_000


def _readable(data: bytes) -> bool:
    """Whether the Word library can read the picture and size it."""
    try:
        picture = Picture.from_blob(data)
        return picture.px_width > 0 and picture.px_height > 0
    except Exception:
        return False


def _for_word(file_id: str, data: bytes) -> bytes:
    """The picture as the file holds it. The Word library reads a JPEG only when it starts as a camera or an editor
    writes one, so any other valid picture is saved again, for this file alone."""
    if _readable(data):
        return data
    made = io.BytesIO()
    try:
        with Image.open(io.BytesIO(data)) as opened:
            if opened.width * opened.height > _PIXELS_MAX:
                raise BadPicture(file_id)
            turned = ImageOps.exif_transpose(opened)
            if "A" in turned.getbands() or "transparency" in turned.info:
                turned.convert("RGBA").save(made, "PNG")
            else:
                turned.convert("RGB").save(made, "JPEG", quality=92)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise BadPicture(file_id) from e
    return made.getvalue()


@dataclass(frozen=True)
class Drawn:
    """What one Word file is made from. `pictures` holds each picture's bytes by file id."""

    title: str
    version: int
    pieces: Sequence[p.Piece]
    page: p.PageSettings
    pictures: Mapping[str, bytes]
    # The day this version was saved.
    saved: date | None = None
    # The values of the item's facts, and the labels a fact with no value is marked by.
    fields: Mapping[str, str] = field(default_factory=dict[str, str])
    labels: Mapping[str, str] = field(default_factory=dict[str, str])
    # The item's look, whole, when any of it was set.
    theme: Mapping[str, JsonValue] | None = None


def _paragraph(document: Any, style: str | None = None) -> Any:
    """A paragraph at the end of the body. `add_paragraph` searches the body from the top for where to put each one,
    so a long list would take time that grows with the square of its length."""
    element: Any = OxmlElement("w:p")
    # The section settings are always the body's last element.
    document.element.body[-1].addprevious(element)
    paragraph = Paragraph(element, document._body)  # pyright: ignore[reportPrivateUsage]
    if style is not None:
        paragraph.style = style
    return paragraph


def _keep_with_next(document: Any) -> None:
    """The line above stays on the same page as what follows, as a line introducing a chart should."""
    body = document.element.body
    if len(body) > 1 and body[-2].tag == qn("w:p"):
        Paragraph(body[-2], document._body).paragraph_format.keep_with_next = True  # pyright: ignore[reportPrivateUsage]


class _Look(TypedDict, total=False):
    """How `_write` sets a run of words, past their size."""

    bold: bool
    color: str
    face: str


def _write(
    paragraph: Any,
    text: str,
    *,
    bold: bool = False,
    size: float | None = None,
    color: str | None = None,
    face: str | None = None,
) -> None:
    facts = FACTS.get()
    for words, strong, slanted, url in runs(text, bold, fields=facts.values):
        missing = isinstance(words, Field) and words.missing
        run = paragraph.add_run(facts.mark(words.name) if isinstance(words, Field) and missing else str(words))
        if missing:
            highlighted(run)
        run.bold = strong or None
        run.italic = slanted or None
        if size is not None:
            run.font.size = Pt(size)
        if color is not None:
            run.font.color.rgb = RGBColor.from_string(color)
        if face is not None:
            run.font.name = face
        if url is not None:
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True))
            run.underline = True
            run._r.addprevious(link)  # pyright: ignore[reportPrivateUsage]
            link.append(run._r)  # pyright: ignore[reportPrivateUsage]


def _styles(document: Any) -> None:
    """The document's styles, set in this one place: a PDF drawn from the file takes them too."""
    for fonts in document.styles.element.iter(qn("w:rFonts")):
        # A theme's face would win over a named one.
        for theme in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            fonts.attrib.pop(qn(theme), None)
        for script in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            fonts.set(qn(script), chosen().text_font)
    # No first or last line of a paragraph alone on a page, as the screen breaks them; unsaid, it is off.
    document.styles["Normal"].paragraph_format.widow_control = True
    normal = document.styles["Normal"].font
    normal.name, normal.size = chosen().text_font, Pt(chosen().text_size)
    normal.color.rgb = RGBColor.from_string(chosen().text)
    for name in _HEADINGS:
        document.styles[name].font.color.rgb = RGBColor.from_string(chosen().brand)
    # As the screen has it: the first level alone takes the heading face.
    document.styles["Heading 1"].font.name = chosen().heading_font
    document.styles["Heading 1"].font.size = Pt(21)
    first, second = (document.styles[f"Heading {n}"].paragraph_format for n in (1, 2))
    first.space_before, first.space_after, first.line_spacing = Pt(12), Pt(8), 1.05
    second.space_after = Pt(4)
    # The template's heading sizes are for text of the usual size; another size moves them along.
    if chosen().text_size != DEFAULT.text_size:
        for name in _HEADINGS:
            if (size := document.styles[name].font.size) is not None:
                document.styles[name].font.size = Pt(round(size.pt * chosen().text_size / DEFAULT.text_size * 2) / 2)
    for borders in document.styles["Table Grid"].element.iter(qn("w:tblBorders")):
        for side in list(borders):
            # Lines between the rows and none between the columns; the heading row's fill is the top edge.
            if side.tag in (qn("w:insideH"), qn("w:bottom")):
                side.set(qn("w:color"), chosen().line)
            else:
                borders.remove(side)


def _shaded(cell: Any, colour: str | None = None) -> None:
    fill = OxmlElement("w:shd")
    fill.set(qn("w:val"), "clear")
    fill.set(qn("w:color"), "auto")
    fill.set(qn("w:fill"), colour or chosen().tint)
    cell._tc.get_or_add_tcPr().append(fill)  # pyright: ignore[reportPrivateUsage]


def _bordered(cell: Any, **sides: tuple[float, str]) -> None:
    """Lines on the named sides of a cell, each (points, colour). Given before any fill, as a cell's settings are
    ordered."""
    box: Any = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        if side not in sides:
            continue
        points, color = sides[side]
        line = OxmlElement(f"w:{side}")
        line.set(qn("w:val"), "single")
        line.set(qn("w:sz"), str(int(points * 8)))
        line.set(qn("w:color"), color)
        box.append(line)
    cell._tc.get_or_add_tcPr().append(box)  # pyright: ignore[reportPrivateUsage]


def _room(document: Any, points: float = 10) -> None:
    """Room under a table, which also keeps two tables in a row apart."""
    gap = _paragraph(document).paragraph_format
    gap.space_before, gap.space_after, gap.line_spacing = Pt(0), Pt(0), Pt(points)


def _inset(table: Any, *, top: float = 0, left: float = 0, bottom: float = 0, right: float = 0) -> None:
    """The room inside every cell, in points, with the table's left edge on the text's. The file opens in Word's
    compatibility mode, where a table's indent places the words of its first cell, so it equals their left room."""
    settings: Any = table._tbl.tblPr
    indent = OxmlElement("w:tblInd")
    indent.set(qn("w:w"), str(int(left * 20)))
    indent.set(qn("w:type"), "dxa")
    settings.insert_element_before(indent, "w:tblBorders", "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook")
    settings.insert_element_before(_margins("w:tblCellMar", top, left, bottom, right), "w:tblLook")


def _margins(tag: str, top: float, left: float, bottom: float, right: float) -> Any:
    box: Any = OxmlElement(tag)
    for side, points in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        margin = OxmlElement(f"w:{side}")
        margin.set(qn("w:w"), str(int(points * 20)))
        margin.set(qn("w:type"), "dxa")
        box.append(margin)
    return box


def _line(cell: Any, text: str, *, first: bool = False, after: float = 0, keep: bool = False, **look: Any) -> None:
    """One paragraph of a cell: its own when `first`, else one more."""
    paragraph = cell.paragraphs[0] if first else cell.add_paragraph()
    spacing = paragraph.paragraph_format
    spacing.space_before, spacing.space_after = Pt(0), Pt(after)
    spacing.keep_with_next = keep or None
    _write(paragraph, text, **look)


def _around(document: Any, text: str | None, *, above: bool, **look: Any) -> None:
    """The title or unit above a table or chart, or the source note below it; nothing when there are no words."""
    if not text:
        return
    paragraph = _paragraph(document)
    spacing = paragraph.paragraph_format
    spacing.space_before, spacing.space_after = Pt(0 if above else 3), Pt(2 if above else 8)
    spacing.keep_with_next = above or None
    _write(paragraph, text, **look)


def _title(document: Any, text: str | None) -> None:
    _around(document, text, above=True, bold=True, color=chosen().brand, size=chosen().text_size + 0.5)


def _source(document: Any, text: str | None) -> None:
    _around(document, text, above=False, color=chosen().muted, size=8.5)


def _layout(document: Any, rows: int, shares: Sequence[float], width: int) -> tuple[Any, list[list[Any]]]:
    """A table with no lines of its own, its columns at these shares of the text's width, and its cells."""
    table = document.add_table(rows=rows, cols=len(shares))
    table.autofit = False
    widths = [Emu(int(width * share / sum(shares))) for share in shares]
    for column, wide in zip(table.columns, widths, strict=True):
        column.width = wide
    cells: list[list[Any]] = []
    for tr in table._tbl.tr_lst:  # pyright: ignore[reportPrivateUsage]
        tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        row = [_Cell(tc, table) for tc in tr.tc_lst]
        for cell, wide in zip(row, widths, strict=True):
            cell.width = wide
        cells.append(row)
    return table, cells


def _figures(document: Any, piece: p.Figures, width: int) -> None:
    """A tinted tile each with a line on top, a narrow empty cell between."""
    shares: list[float] = []
    for n in range(len(piece.items)):
        shares += [2.0, 25.0] if n else [25.0]
    table, cells = _layout(document, 1, shares, width)
    _inset(table, top=8, left=10, bottom=9, right=8)
    # The cells between are narrower than the room a tile's words are given.
    for between in cells[0][1::2]:
        between._tc.get_or_add_tcPr().append(_margins("w:tcMar", 0, 0, 0, 0))  # pyright: ignore[reportPrivateUsage]
    for item, cell in zip(piece.items, cells[0][::2], strict=True):
        _bordered(cell, top=(2.25, chosen().accent))
        _shaded(cell)
        _line(cell, item.label, first=True, size=9, color=chosen().muted)
        _line(cell, item.value, bold=True, size=19, color=chosen().brand, face=chosen().heading_font)
        _line(cell, item.note, size=9)
    _room(document, 12)


def _facts(document: Any, piece: p.Facts, width: int) -> None:
    """Labels and values in two columns with a line under each row and no heading row."""
    table, cells = _layout(document, len(piece.rows), [27, 73], width)
    _inset(table, top=5.5, bottom=5.5, right=6)
    for n, (row, (name, value)) in enumerate(zip(cells, piece.rows, strict=True)):
        for cell, text, color in ((row[0], name, chosen().muted), (row[1], value, chosen().text)):
            top = {"top": (1.0, chosen().brand)} if n == 0 else {}
            _bordered(cell, bottom=(0.5, chosen().line), **top)
            _line(cell, text, first=True, color=color)
    _room(document, 12)


def _signature(document: Any, piece: p.Signature, width: int) -> None:
    """One flat table, two parties to a row of it: for whom, room to sign and date, then the name and role. A table
    inside a table loses its contents in some readers."""
    pairs = list(itertools.batched(piece.parties, 2))
    one = [30.0, 3.0, 15.0]
    table, cells = _layout(document, 4 * len(pairs), [*one, 6.0, *one], width)
    _inset(table)
    for block, pair in enumerate(pairs):
        top = 4 * block
        table.rows[top + 1].height = Pt(40)
        for side, party in enumerate(pair):
            at = 4 * side
            named = cells[top][at].merge(cells[top][at + 2])
            whom = f"For {party.for_}" if party.for_ else ""
            _line(named, whom, first=True, keep=True, bold=True, color=chosen().brand)
            for column, label in ((at, "Signature"), (at + 2, "Date")):
                _bordered(cells[top + 1][column], bottom=(0.75, chosen().text))
                _line(cells[top + 2][column], label, first=True, after=8, keep=True, size=8.5, color=chosen().muted)
            person = cells[top + 3][at].merge(cells[top + 3][at + 2])
            _line(person, party.name, first=True, bold=True)
            _write(person.paragraphs[0], "\n" + party.role)
    _room(document, 18)


def _page(document: Any, settings: p.PageSettings) -> int:
    """The paper and margins set on the document; the width left for text, in EMU."""
    section = document.sections[0]
    width, height = _PAPER[settings.size]
    if settings.orientation == "landscape":
        width, height = height, width
        section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Mm(width), Mm(height)
    margins = settings.margins
    section.top_margin, section.bottom_margin = Mm(margins.top), Mm(margins.bottom)
    section.left_margin, section.right_margin = Mm(margins.left), Mm(margins.right)
    return int(Mm(width - margins.left - margins.right))


def _flush(inline: Any) -> None:
    """No room around a picture or chart in its line: unsaid, some readers leave 3 mm."""
    for side in ("distT", "distB", "distL", "distR"):
        inline.set(side, "0")


def _titled(text: str) -> bool:
    """Whether a shaded box's first line is its title: all in bold, with more under it."""
    first, _, rest = text.partition("\n")
    words = [(str(said), strong) for said, strong, _, _ in runs(first, fields=FACTS.get().values)]
    return bool(rest and words) and all(strong for _, strong in words)


def _callout(paragraph: Any) -> None:
    """A tinted box with an accent edge around the paragraph, as the screen draws one."""
    box: Any = OxmlElement("w:pBdr")
    # Each side: its line's eighths of a point, its colour, and the points between it and the words.
    for side, size, color, space in (("top", 4, chosen().tint, 9), ("left", 24, chosen().accent, 12),
                                     ("bottom", 4, chosen().tint, 9), ("right", 4, chosen().tint, 12)):  # fmt: skip
        line = OxmlElement(f"w:{side}")
        for name, value in (("val", "single"), ("sz", str(size)), ("space", str(space)), ("color", color)):
            line.set(qn(f"w:{name}"), value)
        box.append(line)
    fill = OxmlElement("w:shd")
    for name, value in (("val", "clear"), ("color", "auto"), ("fill", chosen().tint)):
        fill.set(qn(f"w:{name}"), value)
    settings = paragraph._p.get_or_add_pPr()  # pyright: ignore[reportPrivateUsage]
    later = ("w:tabs", "w:suppressAutoHyphens", "w:spacing", "w:ind", "w:jc", "w:outlineLvl", "w:rPr", "w:sectPr")
    settings.insert_element_before(box, *later)
    settings.insert_element_before(fill, *later)
    look = paragraph.paragraph_format
    # The box's edges stand inside the text's.
    look.left_indent, look.right_indent = Pt(15), Pt(12.5)
    look.space_before, look.keep_together = Pt(9), True


# How a numbered list's levels are written, over and over down the levels: 1. then a. then i.
_NUMBERED = ("decimal", "lowerLetter", "lowerRoman")


def _element(tag: str, **attributes: object) -> Any:
    element = OxmlElement(f"w:{tag}")
    for name, value in attributes.items():
        element.set(qn(f"w:{name}"), str(value))
    return element


def _numbering(document: Any) -> int:
    """A numbering of its own for one ordered list: it counts from 1, and each level starts again under every item
    above it, which is what Word does between the levels of one numbering."""
    numbering = document.part.numbering_part.element
    number = 1 + max((int(x.get(qn("w:abstractNumId"))) for x in numbering.findall(qn("w:abstractNum"))), default=0)
    abstract = _element("abstractNum", abstractNumId=number)
    for level in range(9):
        shown = _element("lvl", ilvl=level)
        shown.append(_element("start", val=1))
        shown.append(_element("numFmt", val=_NUMBERED[level % len(_NUMBERED)]))
        shown.append(_element("lvlText", val=f"%{level + 1}."))
        shown.append(_element("lvlJc", val="left"))
        look = _element("pPr")
        look.append(_element("ind", left=360 * (level + 1), hanging=360))
        shown.append(look)
        abstract.append(shown)
    # The schema puts every abstract numbering before the first numbering that names one.
    numbering.find(qn("w:num")).addprevious(abstract)
    return int(numbering.add_num(number).numId)


def _list(document: Any, piece: p.Bullets) -> None:
    levels = (piece.attrs.levels if piece.attrs else None) or []
    base = "List Number" if piece.ordered else "List Bullet"
    number = _numbering(document) if piece.ordered else None
    for n, item in enumerate(piece.items):
        level = levels[n] if n < len(levels) else 0
        deeper = min(level, 2)
        paragraph = _paragraph(document, base if deeper == 0 else f"{base} {deeper + 1}")
        if number is not None:
            num = paragraph._p.get_or_add_pPr().get_or_add_numPr()  # pyright: ignore[reportPrivateUsage]
            num.get_or_add_ilvl().val = level
            num.get_or_add_numId().val = number
        elif level > 2:
            paragraph.paragraph_format.left_indent = Pt(18 * (level + 1))
        _write(paragraph, item)


def _table(document: Any, piece: p.Table, width: int) -> None:
    attrs = piece.attrs
    _title(document, piece.title)
    table = document.add_table(rows=1 + len(piece.rows), cols=len(piece.columns))
    table.style = "Table Grid"
    _inset(table, top=4.5, left=8, bottom=4.5, right=8)
    # The row and cell elements are walked once: table.cell() rebuilds the whole list of cells on every call.
    rows = table._tbl.tr_lst  # pyright: ignore[reportPrivateUsage]
    # The heading row is drawn again at the top of each page the table runs on to.
    rows[0].get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    aligns = (attrs.align if attrs else None) or []
    total = bool(attrs and attrs.total_row and piece.rows)
    shares = attrs.column_widths if attrs else None
    widths = None
    if shares and len(shares) == len(piece.columns):
        widths = [Emu(width * share // sum(shares)) for share in shares]
        # The grid too: some readers take the widths from it and not from the cells.
        table.autofit = False
        for column, wide in zip(table.columns, widths, strict=True):
            column.width = wide
    for r, (tr, texts) in enumerate(zip(rows, [piece.columns, *piece.rows], strict=True)):
        bold = r == 0 or (total and r == len(piece.rows))
        # A row is read whole, on one page.
        tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for c, (tc, text) in enumerate(zip(tr.tc_lst, texts, strict=True)):
            cell = _Cell(tc, table)
            paragraph = cell.paragraphs[0]
            if c < len(aligns):
                paragraph.alignment = _ALIGN[aligns[c]]
            totals = total and r == len(piece.rows)
            _write(
                paragraph, text, bold=bold, color=chosen().on_brand if r == 0 else chosen().brand if totals else None
            )
            if widths:
                cell.width = widths[c]
            if totals:
                _bordered(cell, top=(1.0, chosen().brand), bottom=(1.0, chosen().brand))
                _shaded(cell)
            if r == 0:
                _bordered(cell, top=(0.5, chosen().brand), bottom=(0.5, chosen().brand))
                _shaded(cell, chosen().brand)
    # The last two rows stay together, so a total never stands alone under a repeated heading.
    if len(rows) > 1:
        for tc in rows[-2].tc_lst:
            _Cell(tc, table).paragraphs[0].paragraph_format.keep_with_next = True
    if piece.source_note:
        _source(document, piece.source_note)
    else:
        _room(document)


def _image(document: Any, piece: p.Image, data: bytes, width: int) -> None:
    """The picture at its own size, never wider than the text, centred; the part's width (percent of the text's) and
    alignment stand in place of both."""
    attrs = piece.attrs
    align = _ALIGN[(attrs.align if attrs else None) or "center"]
    paragraph = _paragraph(document)
    paragraph.alignment = align
    paragraph.paragraph_format.keep_with_next = bool(attrs and attrs.caption) or None
    try:
        if attrs and attrs.width:
            wide = width * attrs.width // 100
        else:
            wide = min(width, Picture.from_blob(data).px_width * _EMU_PER_PIXEL)
        picture = paragraph.add_run().add_picture(io.BytesIO(data), width=Emu(int(wide)))
    except (UnrecognizedImageError, ValueError, ZeroDivisionError) as e:
        raise BadPicture(piece.file_id) from e
    picture._inline.docPr.set("descr", piece.alt)  # pyright: ignore[reportPrivateUsage]
    _flush(picture._inline)  # pyright: ignore[reportPrivateUsage]
    if attrs and attrs.caption:
        caption = _paragraph(document, "Caption")
        caption.alignment = align
        _write(caption, attrs.caption)


def _running_size(shown: p.ZonePicture, data: bytes, width: int) -> tuple[int, int]:
    """The size a header's or footer's picture asks for, in EMU: its own width, never wider than the text, and
    the height that keeps its shape."""
    try:
        picture = Picture.from_blob(data)
        wide = int(min(width, Mm(shown.width_mm)))
        return wide, wide * picture.px_height // picture.px_width
    except (UnrecognizedImageError, ValueError, ZeroDivisionError) as e:
        raise BadPicture(shown.file_id) from e


def _running_picture(run: Any, shown: p.ZonePicture, data: bytes, wide: int, number: int) -> None:
    """A header's or footer's picture, `wide` EMU wide."""
    try:
        picture = run.add_picture(io.BytesIO(data), width=Emu(wide))
    except (UnrecognizedImageError, ValueError, ZeroDivisionError) as e:
        raise BadPicture(shown.file_id) from e
    picture._inline.docPr.set("descr", shown.alt)  # pyright: ignore[reportPrivateUsage]
    # A header counts its drawings by itself, and Word wants a number once in the file.
    picture._inline.docPr.set("id", str(number))  # pyright: ignore[reportPrivateUsage]
    _flush(picture._inline)  # pyright: ignore[reportPrivateUsage]


def _cut(graphic: Any, data: bytes, wide: int, high: int) -> None:
    """Fills `wide` by `high` without stretching: what is over is taken evenly off both sides."""
    picture = Picture.from_blob(data)
    keep = (wide * picture.px_height) / (high * picture.px_width)
    across, down = (1 - keep, 0.0) if keep < 1 else (0.0, 1 - 1 / keep)
    x, y = round(across * 50_000), round(down * 50_000)
    crop = parse_xml(f'<a:srcRect {nsdecls("a")} l="{x}" t="{y}" r="{x}" b="{y}"/>')
    next(graphic.iter(qn("a:blip"))).addnext(crop)


def _behind(document: Any, data: bytes, wide: int, high: int, number: int) -> None:
    """A picture at the paper's top left corner, behind the words, cut to fit."""
    paragraph = _paragraph(document)
    look = paragraph.paragraph_format
    look.space_before, look.space_after, look.line_spacing = Pt(0), Pt(0), Pt(1)
    picture: Any = paragraph.add_run().add_picture(io.BytesIO(data), width=Emu(wide), height=Emu(high))._inline  # pyright: ignore[reportPrivateUsage]
    graphic = picture.find(qn("a:graphic"))
    _cut(graphic, data, wide, high)
    at = "".join(
        f'<wp:position{axis} relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:position{axis}>' for axis in "HV"
    )
    anchor: Any = parse_xml(
        f'<wp:anchor {nsdecls("wp", "a")} distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="1" '
        'behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
        f'{at}<wp:extent cx="{wide}" cy="{high}"/><wp:wrapNone/><wp:docPr id="{number}" name="Cover" descr=""/>'
        "<wp:cNvGraphicFramePr/></wp:anchor>"
    )
    anchor.append(graphic)
    picture.getparent().replace(picture, anchor)


def _lighter(colour: str, by: float = 0.25) -> str:
    return "".join(f"{round(c + (255 - c) * by):02X}" for c in bytes.fromhex(colour))


def _logo(paragraph: Any, data: bytes, number: int, tall: int) -> None:
    """The logo, at most `tall` mm high and 60 mm wide."""
    shown = Picture.from_blob(data)
    wide = int(min(Mm(60), Mm(tall) * shown.px_width // shown.px_height))
    high = wide * shown.px_height // shown.px_width
    picture: Any = paragraph.add_run().add_picture(io.BytesIO(data), width=Emu(wide), height=Emu(high))._inline  # pyright: ignore[reportPrivateUsage]
    picture.docPr.set("descr", "Logo")
    picture.docPr.set("id", str(number))
    _flush(picture)


def _filled(text: str) -> str:
    """The words as they will be read, facts filled in."""
    facts = FACTS.get()
    return "".join(
        facts.mark(words.name) if isinstance(words, Field) and words.missing else str(words)
        for words, *_ in runs(text, fields=facts.values)
    )


def _tall(text: str, size: float, wide: float) -> float:
    """About how many points high these words are in a column `wide` points across."""
    lines = sum(max(1, math.ceil(len(line) * size * 0.5 / wide)) for line in _filled(text).split("\n"))
    return lines * size * 1.2


# A character's width in ems, roughly and on the wide side, and how much wider each face sets than the usual one.
_NARROW, _SLIM, _BROAD = frozenset("iIjl.,:;'|! "), frozenset("frt()[]-/"), frozenset("MW@%")
_FACES = {"Calibri": 1.0, "Cambria": 1.08, "Times New Roman": 1.02, "Arial": 1.12, "Georgia": 1.26}
# A line in ems of its size. The converter sets Georgia in a face with taller lines.
_LINES = {"Georgia": 1.38}


def _ems(c: str) -> float:
    if c in _NARROW:
        return 0.24
    if c in _SLIM:
        return 0.36
    if c in _BROAD:
        return 0.93
    if c in "LJEF":
        return 0.43 if c in "LJ" else 0.49
    if c in "mw":
        return 0.76
    if c >= "\u2e80":
        return 1.0
    return 0.62 if c.isupper() else 0.49


def _wrapped(text: str, size: float, wide: float, face: str, *, bold: bool = False) -> float:
    """About how many points high these words are in a column `wide` points across, broken between words as a reader
    breaks them, and inside a word only when it is wider than the column."""
    em = size * _FACES.get(face, 1.12) * (1.05 if bold else 1.0)
    lines = 0
    for line in _filled(text).split("\n"):
        lines += 1
        used = 0.0
        for n, word in enumerate(line.split(" ")):
            gap = 0.26 * em if n else 0.0
            long = sum(_ems(c) for c in word) * em
            if used and used + gap + long > wide:
                lines, used, gap = lines + 1, 0.0, 0.0
            used += gap + long
            while used > wide:
                lines, used = lines + 1, used - wide
    return lines * size * _LINES.get(face, 1.24)


# How the block and the rows under it are set, roomiest first: whether the words are small, the air above the figures,
# below them and above the facts, and a share of every size. The last ones are for words no page holds at a usual size.
_COVER_SETTINGS = (
    (False, 20, 8, 12, 1.0),
    (True, 20, 8, 12, 1.0),
    (True, 12, 8, 8, 1.0),
    (True, 8, 8, 8, 1.0),
    (True, 4, 4, 6, 1.0),
    (True, 4, 4, 6, 0.85),
    (True, 4, 4, 6, 0.72),
    (True, 4, 4, 6, 0.6),
    (True, 4, 4, 6, 0.5),
    (True, 4, 4, 6, 0.4),
)


def _pushed(section: Any, bands: Mapping[str, int]) -> tuple[int, int]:
    """How far the first page's header and footer push its text in past the margins, in EMU. An empty one is made as
    low as a paragraph can be: a line of the usual size does not fit a narrow margin."""
    pushed: list[int] = []
    for name, distance, margin in (
        ("first_page_header", section.header_distance, section.top_margin),
        ("first_page_footer", section.footer_distance, section.bottom_margin),
    ):
        high = bands.get(name, 0)
        if not high:
            look = getattr(section, name).paragraphs[0].paragraph_format
            look.space_before, look.space_after, look.line_spacing = Pt(0), Pt(0), Pt(1)
        pushed.append(max(0, distance + (high + Mm(3.2) if high else Pt(1)) - margin))
    return pushed[0], pushed[1]


def _cover(
    document: Any,
    piece: p.Cover,
    width: int,
    numbers: Iterator[int],
    pictures: Mapping[str, bytes],
    *,
    bands: Mapping[str, int],
    kept: float = 0,
) -> None:
    """The first page: a block from the paper's top edge, of the cover's picture or else fine lines on the brand
    colour, with the logo, label, title and subtitle on it, then a row of figures and a row of facts. Heights are
    shares of the page and grow with their words, never cutting them."""
    section = document.sections[0]
    above_text, below_text = _pushed(section, bands)
    usable = section.page_height - section.top_margin - section.bottom_margin - above_text - below_text
    # Room is left under it, or a reader starts an empty page after a table as tall as the text.
    # What stands under the cover on its page takes its height from the cover.
    room = (usable - Mm(12)) / Pt(1) - kept
    figures, facts = piece.figures or [], piece.facts or []
    across = 4 if figures or facts else 1
    wide = width / Pt(1)
    column = wide / across - (8 if across > 1 else 0)
    block = wide - (8 if across > 1 else 0)
    heading_face, text_face = chosen().heading_font, chosen().text_font
    long = len(_filled(piece.title))
    # What a page has room for first. Where the words are more than it holds, the block's words shrink, then the air
    # around the figures and facts, and then everything together: one page always wins. `below` keeps the figures'
    # labels off the line over the facts.
    settings = iter(_COVER_SETTINGS)
    setting = next(settings)
    while True:
        tight, before, below, above, share = setting

        def sized(points: float, share: float = share) -> float:
            return round(points * share * 2) / 2

        title = 36 if long <= 30 else 30 if long <= 50 else 24
        title = sized(min(title, 20) if tight else title)
        under_title, logo, gap = (13, 10, 4) if tight else (17, 14, 18)
        under_title, label_size = sized(under_title), sized(13)
        small, fact_label, fact_value = sized(10), sized(9), sized(10.5)
        # A figure is kept on one line while it can be read at that size, and all of them share the size the widest
        # one takes, so their labels sit level.
        widest = max((len(_filled(value)) for value, _ in figures), default=1)
        figure_size = sized(max(12, min(22, int(column / (max(widest, 1) * 0.55)))))
        # A number never breaks. A wide face takes the whole row as far down as its longest figure needs.
        if figures and (stretch := _FACES.get(heading_face, 1.12)) > 1.1:
            ems = max(sum(_ems(c) for c in _filled(value)) for value, _ in figures) * stretch * 1.05
            figure_size = min(figure_size, int(2 * column / ems) / 2) if ems else figure_size
        under: list[tuple[float, float]] = []
        if figures:
            high_figure = max(
                _wrapped(value, figure_size, column, heading_face, bold=True) + _wrapped(said, small, column, text_face)
                for value, said in figures
            )
            under.append((room * 0.14 * share, before + 2 + high_figure + below))
        if facts:
            high_fact = max(
                _wrapped(said, fact_label, column, text_face) + _wrapped(value, fact_value, column, text_face)
                for said, value in facts
            )
            under.append((room * 0.13 * share, above + 2 + high_fact))
        words = (
            (piece.label, label_size, 4, text_face, True),
            (piece.title, title, 6, heading_face, True),
            (piece.subtitle, under_title, 0, text_face, False),
        )
        words_high = sum(
            _wrapped(said, size, block, face, bold=bold) + after for said, size, after, face, bold in words if said
        )
        # The logo and the gap under it, and a little of the block under the last line.
        words_high += (logo * 2.84 + gap if piece.logo_file_id else 0) + 10
        rows_under = sum(max(held, needs) for held, needs in under)
        following = next(settings, None)
        if words_high + rows_under <= room or following is None:
            break
        setting = following
    # The block gives way to the rows under it, down to the height of its own words.
    high = max(words_high, min(room * 0.73, room - rows_under))
    own = pictures[piece.picture_file_id] if piece.picture_file_id else None
    ground = own or cover_lines(chosen().brand, chosen().accent, chosen().on_brand)
    try:
        _behind(document, ground, section.page_width, section.top_margin + above_text + Pt(high), next(numbers))
    except (UnrecognizedImageError, ValueError, ZeroDivisionError) as e:
        raise BadPicture(piece.picture_file_id or "") from e
    # The first page's own header lies on the block, so it takes the block's text colour. Its footer is on white paper.
    if bands.get("first_page_header"):
        for element in section.first_page_header._element.iter(qn("w:r")):  # pyright: ignore[reportPrivateUsage]
            run = Run(element, cast(Any, None))
            # The mark of a missing fact stays dark on its yellow.
            marked = run.font.highlight_color is not None
            run.font.color.rgb = RGBColor.from_string("000000" if marked else chosen().on_brand)
    table, cells = _layout(document, 1 + len(under), [1] * across, width)
    _inset(table, right=8 if across > 1 else 0)
    heights = [high, *(share for share, _ in under)]
    for row, tall in zip(table.rows, heights, strict=True):
        row.height, row.height_rule = Emu(int(Pt(tall))), WD_ROW_HEIGHT_RULE.AT_LEAST
    top = cells[0][0].merge(cells[0][-1]) if across > 1 else cells[0][0]
    lines: list[tuple[str, float, float, _Look]] = [
        (piece.label or "", label_size, 4, {"bold": True, "color": _lighter(chosen().accent)}),
        (piece.title, title, 6, {"bold": True, "color": chosen().on_brand, "face": chosen().heading_font}),
        (piece.subtitle or "", under_title, 0, {"color": chosen().on_brand}),
    ]
    paragraph = top.paragraphs[0]
    paragraph.paragraph_format.space_before = Pt(max(0.0, min(high * 0.3, high - words_high)))
    if piece.logo_file_id:
        paragraph.paragraph_format.space_after = Pt(gap)
        try:
            _logo(paragraph, pictures[piece.logo_file_id], next(numbers), logo)
        except (UnrecognizedImageError, ValueError, ZeroDivisionError) as e:
            raise BadPicture(piece.logo_file_id) from e
    for n, (words, size, after, look) in enumerate(x for x in lines if x[0]):
        if n or piece.logo_file_id:
            paragraph = top.add_paragraph()
            paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after, paragraph.paragraph_format.line_spacing = Pt(after), 1.0
        _write(paragraph, words, size=size, **look)
        for run in paragraph.runs:
            # The mark of a missing fact is dark on its yellow, whatever the ground.
            if run.font.highlight_color is not None:
                run.font.color.rgb = RGBColor(0, 0, 0)
    if figures:
        for (value, label), cell in zip(figures, cells[1], strict=False):
            strong: _Look = {"bold": True, "color": chosen().brand, "face": chosen().heading_font}
            _line(cell, value, first=True, after=2, size=figure_size, **strong)
            cell.paragraphs[0].paragraph_format.space_before = Pt(before)
            _line(cell, label, size=small, color=chosen().muted, after=below)
    if facts:
        for (label, value), cell in zip(facts, cells[-1], strict=False):
            _bordered(cell, top=(0.75, chosen().line))
            _line(cell, label, first=True, after=2, size=fact_label, color=chosen().muted)
            cell.paragraphs[0].paragraph_format.space_before = Pt(above)
            _line(cell, value, size=fact_value, color=chosen().text)


def _end(document: Any) -> int:
    """Where the next part is put in the body: before the section's settings, which stay last."""
    return len(document.element.body) - 1


def _mark_places(document: Any, start: int, places: Sequence[str]) -> None:
    """Highlights each place wherever it stands in what was drawn from `start` on. A place partly in bold is in more
    than one run, so runs are cut where it begins and ends. A link's words are not a place."""
    if not places:
        return
    drawn = list(document.element.body)[start:-1]
    for paragraph in [x for element in drawn for x in element.iter(qn("w:p"))]:
        parts: list[tuple[Any, str]] = []
        for child in paragraph:
            if child.tag == qn("w:r"):
                parts.append((child, Run(child, cast(Any, None)).text))
            elif child.tag == qn("w:hyperlink"):
                parts.append((None, "\0"))
        line = "".join(words for _, words in parts)
        found = [(m.start(), m.end()) for place in places for m in re.finditer(re.escape(place), line)]
        if not found:
            continue
        at = 0
        for element, words in parts:
            end = at + len(words)
            cuts = sorted({at, end, *(x for span in found for x in span if at < x < end)})
            if element is not None and words and any(a < end and at < b for a, b in found):
                for a, b in itertools.pairwise(cuts):
                    piece = deepcopy(element)
                    element.addprevious(piece)
                    run = Run(piece, cast(Any, None))
                    run.text = words[a - at : b - at]
                    if any(x <= a and b <= y for x, y in found):
                        highlighted(run)
                        # Dark on its yellow, whatever the ground.
                        run.font.color.rgb = RGBColor(0, 0, 0)
                paragraph.remove(element)
            at = end


def _draw(document: Any, piece: p.Piece, width: int, charts: Iterator[int], pictures: Mapping[str, bytes]) -> None:
    """One part at the end of the body, `width` EMU across, its places highlighted."""
    start = _end(document)
    _drawn_part(document, piece, width, charts, pictures)
    _mark_places(document, start, shown_places(piece))


def _drawn_part(
    document: Any, piece: p.Piece, width: int, charts: Iterator[int], pictures: Mapping[str, bytes]
) -> None:
    match piece:
        case p.Heading():
            paragraph = _paragraph(document, f"Heading {piece.level}")
            _write(paragraph, piece.text)
            if piece.attrs and piece.attrs.align:
                paragraph.alignment = _ALIGN[piece.attrs.align]
        case p.Text():
            attrs = piece.attrs
            style = attrs.style if attrs else None
            paragraph = _paragraph(document, "Quote" if style == "quote" else None)
            text = piece.text
            if style == "callout":
                _callout(paragraph)
                if _titled(text):
                    first, _, rest = text.partition("\n")
                    _write(paragraph, first, color=chosen().brand)
                    text = "\n" + rest
            _write(paragraph, text)
            if attrs and attrs.align:
                paragraph.alignment = _ALIGN[attrs.align]
        case p.Bullets():
            _list(document, piece)
        case p.Table():
            _table(document, piece, width)
        case p.Chart() if not piece.categories:
            _title(document, piece.title)
            highlighted(_paragraph(document).add_run("[No figures yet]"))
        case p.Chart():
            try:
                drawing = add_chart(document, piece, next(charts), width)
                _title(document, piece.title)
                _around(document, piece.unit, above=True, color=chosen().muted, size=8.5)
                _keep_with_next(document)
                paragraph = _paragraph(document)
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                paragraph.add_run()._r.append(drawing)  # pyright: ignore[reportPrivateUsage]
                _source(document, target_said(piece))
                _source(document, piece.source_note)
            except MemoryError:
                raise
            except Exception as e:
                # Said at its place: a chart is never left out without a word.
                log.warning("chart_not_drawn", error=type(e).__name__)
                _paragraph(document, "Caption").add_run("A chart could not be put in this file.")
        case p.Image():
            _image(document, piece, pictures[piece.file_id], width)
        case p.Figures():
            _figures(document, piece, width)
        case p.Facts():
            _facts(document, piece, width)
        case p.Signature():
            _signature(document, piece, width)
        case p.PageBreak():
            _paragraph(document).add_run().add_break(WD_BREAK.PAGE)
        case _:
            raise ValueError(f"a document holds no {piece.kind}")


def _as_in_a_column(part: p.Piece) -> p.Piece:
    """A chart with no height of its own is drawn taller in a column, where it is narrow."""
    if not isinstance(part, p.Chart) or part.type == "pie":
        return part
    attrs = part.attrs or p.ChartAttrs()
    if attrs.height is not None:
        return part
    return part.model_copy(update={"attrs": attrs.model_copy(update={"height": _COLUMN_CHART})})


def _about(part: p.Piece, wide: float, pictures: Mapping[str, bytes]) -> float:
    """About how many points high a part stands in a column `wide` points across. It leans low, so a row is let split
    only when it surely does not fit a page."""
    size = chosen().text_size
    match part:
        case p.Heading() | p.Text():
            return _tall(part.text, size, wide) + 8
        case p.Bullets():
            return sum(_tall(item, size, wide - 18) for item in part.items) + 8
        case p.Chart():
            shown = _as_in_a_column(part)
            assert isinstance(shown, p.Chart)
            high = shown.attrs.height if shown.attrs and shown.attrs.height else _COLUMN_CHART
            return wide * high / 100 + 40
        case p.Image():
            picture = Picture.from_blob(pictures[part.file_id])
            # As _image sizes it: its own width, never past the column, or the share the part asks for.
            share = part.attrs.width if part.attrs else None
            across = wide * share / 100 if share else min(wide, picture.px_width * _EMU_PER_PIXEL / Pt(1))
            return across * picture.px_height / picture.px_width
        case _:
            return 0


def _columns(
    document: Any,
    block: p.Columns,
    held: Sequence[p.Piece],
    width: int,
    draw: Callable[[p.Piece, int], None],
    *,
    pictures: Mapping[str, bytes],
    under_heading: bool,
) -> None:
    """A table of one row with no lines, a narrow empty cell between the columns. Each part is drawn at the end of the
    body, at its column's width, and then taken into its cell."""
    widths = block.attrs.widths if block.attrs else [50, 50]
    room = width - _BETWEEN * (len(widths) - 1)
    shares: list[float] = []
    for n, share in enumerate(widths):
        shares += [_BETWEEN, room * share / 100] if n else [room * share / 100]
    table, cells = _layout(document, 1, shares, width)
    _inset(table)
    section = document.sections[-1]
    page = (section.page_height - section.top_margin - section.bottom_margin) / Pt(1)
    tallest = max(
        sum(_about(x, room * share / 100 / Pt(1), pictures) for x in held if x.column == n)
        for n, share in enumerate(widths)
    )
    if tallest > page:
        # Kept whole, it would leave the page it starts on empty and still have to split.
        row = table._tbl.tr_lst[0].trPr  # pyright: ignore[reportPrivateUsage]
        row.remove(row.find(qn("w:cantSplit")))
    # A column that opens on a title would sit on the heading above the row, so every column gets the same air.
    tops = [next((x for x in held if x.column == n), None) for n in range(len(widths))]
    titled = any(isinstance(x, p.Heading) or (isinstance(x, p.Chart) and x.title) for x in tops)
    air = Pt(_ABOVE_COLUMNS if under_heading and titled else 0)
    body = document.element.body
    for column, (cell, share) in enumerate(zip(cells[0][::2], widths, strict=True)):
        start = len(body) - 1
        for part in held:
            if part.column == column:
                draw(_as_in_a_column(part), room * share // 100)
        drawn = list(body)[start:-1]
        if drawn:
            cell._tc.remove(cell.paragraphs[0]._p)  # pyright: ignore[reportPrivateUsage]
        for element in drawn:
            cell._tc.append(element)  # pyright: ignore[reportPrivateUsage]
        # The columns start level: a heading keeps no room of its own above it at the top of one.
        cell.paragraphs[0].paragraph_format.space_before = air
    # Room under, which also keeps a table that follows from joining this one.
    _room(document)


def _notes(pieces: Sequence[p.Piece]) -> list[p.Text]:
    """The shaded note that follows the cover without a gap, which stands on the cover's page."""
    notes: list[p.Text] = []
    for piece in pieces:
        if not isinstance(piece, p.Text) or not piece.attrs or piece.attrs.style != "callout" or not is_note(piece):
            break
        notes.append(piece)
    return notes


def _new_page(document: Any, at: int) -> None:
    """Starts page 2 with what stands at `at` in the body. A break of its own would leave an empty page behind a
    full one, so the paragraph there is told to start a page; a table gets a small one before it, which also keeps it
    apart from the cover's table."""
    body = document.element.body
    if at >= len(body) - 1:
        return
    if body[at].tag != qn("w:p"):
        element: Any = OxmlElement("w:p")
        body[at].addprevious(element)
        look = Paragraph(element, document._body).paragraph_format  # pyright: ignore[reportPrivateUsage]
        look.space_before, look.space_after, look.line_spacing = Pt(0), Pt(0), Pt(1)
    Paragraph(body[at], document._body).paragraph_format.page_break_before = True  # pyright: ignore[reportPrivateUsage]


def _writable(value: Any) -> Any:
    """`value` with every text in it held to what a Word file can hold."""
    match value:
        case str():
            return clean(value)
        case BaseModel():
            changed = {name: new for name, held in value if (new := _writable(held)) != held}
            return value.model_copy(update=changed) if changed else value
        case Mapping():
            return {name: _writable(held) for name, held in cast(Mapping[object, object], value).items()}
        case list() | tuple():
            return type(cast(Sequence[object], value))(_writable(x) for x in cast(Sequence[object], value))  # pyright: ignore[reportCallIssue]
        case _:
            return value


def _writable_file(drawn: Drawn) -> Drawn:
    """Everything a file is written from, cleaned here and nowhere after: a text a person or an assistant gave
    may hold a character that would stop the whole file being made."""
    return replace(
        drawn,
        title=clean(drawn.title),
        pieces=_writable(list(drawn.pieces)),
        page=_writable(drawn.page),
        fields=_writable(drawn.fields),
        labels=_writable(drawn.labels),
    )


def build(drawn: Drawn) -> bytes:
    """The Word file of a document's parts."""
    drawn = _writable_file(drawn)
    drawn = replace(drawn, pictures={file_id: _for_word(file_id, data) for file_id, data in drawn.pictures.items()})
    FACTS.set(Facts(drawn.fields, drawn.labels))
    choose(drawn.theme)
    document = Document()
    document.core_properties.title = drawn.title[:255]
    _styles(document)
    width = _page(document, drawn.page)
    numbers = itertools.count(900_001)
    said = values(drawn.title, drawn.version, drawn.saved, drawn.page.size)
    pieces, settings = list(drawn.pieces), drawn.page
    front = pieces[0] if pieces and isinstance(pieces[0], p.Cover) else None
    if front is not None:
        del pieces[0]
        # A cover ends its page by itself.
        if pieces and isinstance(pieces[0], p.PageBreak):
            del pieces[0]
        # Its page shows a header or footer only where the first page was given its own.
        own = settings.different_first_page
        settings = settings.model_copy(
            update={
                "different_first_page": True,
                "first_header": settings.first_header if own else None,
                "first_footer": settings.first_footer if own else None,
            }
        )
    bands = add_running(
        document,
        settings,
        width,
        covered=front is not None,
        said=said,
        size=lambda shown: _running_size(shown, drawn.pictures[shown.file_id], width),
        place=lambda run, shown, wide: _running_picture(run, shown, drawn.pictures[shown.file_id], wide, next(numbers)),
    )
    charts = itertools.count(1)
    notes: list[p.Text] = []
    if front is not None:
        notes = _notes(pieces)
        del pieces[: len(notes)]
        # A break straight after the note would leave an empty page behind the one the next part starts.
        if notes and pieces and isinstance(pieces[0], p.PageBreak):
            del pieces[0]
        # Its words, and about what the box's edges, padding and spacing add.
        inside = width / Pt(1) - 28
        kept = sum(_tall(x.text, chosen().text_size, inside) + 40 for x in notes)
        start = _end(document)
        _cover(document, front, width, numbers, drawn.pictures, bands=bands, kept=kept)
        _mark_places(document, start, shown_places(front))
    for note in notes:
        _draw(document, note, width, charts=charts, pictures=drawn.pictures)
    after_cover = _end(cast(Any, document))
    for n, piece in enumerate(pieces):
        if isinstance(piece, p.Columns):
            under = isinstance(next((x for x in reversed(pieces[:n]) if x.parent is None), None), p.Heading)
            # The heading above goes with them.
            if under:
                _keep_with_next(document)
            held = [x for x in pieces[n + 1 :] if x.parent == piece.id]
            draw = partial(_draw, document, charts=charts, pictures=drawn.pictures)
            _columns(document, piece, held, width, draw, pictures=drawn.pictures, under_heading=under)
        elif piece.parent is None:
            _draw(document, piece, width, charts=charts, pictures=drawn.pictures)
    if front is not None:
        _new_page(document, after_cover)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
