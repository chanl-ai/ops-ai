# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A PowerPoint file made from slides. Titles are the file's own title boxes, tables and charts stay editable, the
item's fonts and colours are the file's own theme, and the speaker notes come along.

Where things stand comes from the layouts of `ops_document_model.slides`, which the screen draws from too."""

from __future__ import annotations

import io
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import cycle, islice
from typing import Any

from lxml import etree
from PIL import Image, ImageOps
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

from ops_contracts import pieces as p
from ops_contracts.theme import DEFAULT_LOOK
from ops_document_model.marks import Field as FactName
from ops_document_model.marks import runs
from ops_document_model.places import shown_places
from ops_document_model.slide_layouts import Layout, Slot, layouts
from ops_document_model.slides import SlideDraft
from ops_office.cover_lines import picture as cover_lines
from ops_office.slides_chart import add_chart, rgb

MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_WIDTH, _HEIGHT = Inches(13.333), Inches(7.5)
_SIDE = Inches(0.75)
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
# A table style with no lines and no fills of its own.
_PLAIN_TABLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"
_ALIGN = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}
# Characters XML cannot hold.
_UNWRITABLE = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_YELLOW = "FFFF00"
# The most pixels a picture may have, 4096 by 3072.
_PIXELS_MAX = 12_600_000


class BadPicture(Exception):
    """A picture the file cannot hold, by its file id."""


@dataclass(frozen=True)
class Deck:
    """What one file is made from. `pictures` holds each picture's bytes by file id."""

    title: str
    slides: Sequence[SlideDraft]
    look: p.ThemeLook = DEFAULT_LOOK
    # The values of the item's facts, and the labels a fact with no value is marked by.
    fields: Mapping[str, str] = field(default_factory=dict[str, str])
    labels: Mapping[str, str] = field(default_factory=dict[str, str])
    pictures: Mapping[str, bytes] = field(default_factory=dict[str, bytes])


@dataclass(frozen=True)
class _Box:
    x: int
    y: int
    w: int
    h: int

    def part(self, *, x: int = 0, y: int = 0, w: int | None = None, h: int | None = None) -> _Box:
        """A box inside this one, `x` and `y` from its corner."""
        return _Box(self.x + x, self.y + y, self.w - x if w is None else w, self.h - y if h is None else h)


def _clean(text: str) -> str:
    return _UNWRITABLE.sub("", text)


def _lighter(color: str, share: float) -> str:
    pairs = (int(color[n : n + 2], 16) for n in (0, 2, 4))
    return "".join(f"{round(a + (255 - a) * share):02X}" for a in pairs)


class _File:
    """The file while it is being made."""

    def __init__(self, deck: Deck) -> None:
        self.deck, self.look, self.colors = deck, deck.look, deck.look.colors
        self.values = {name: value for name, value in deck.fields.items() if value}
        self.file: Any = Presentation()
        self.file.slide_width, self.file.slide_height = _WIDTH, _HEIGHT
        self.blank = self._prepared()

    # ── the file itself ──

    def _prepared(self) -> Any:
        """The one layout the slides stand on. The file's theme is the item's look, so a slide added later matches."""
        master = self.file.slide_master
        held = next(r.target_part for r in master.part.rels.values() if r.reltype.endswith("/theme"))
        theme = etree.fromstring(held.blob)
        one, two, three = islice(cycle(self.look.chart), 3)
        colors = {
            "dk1": self.colors.text,
            "lt1": "FFFFFF",
            "dk2": self.colors.brand,
            "lt2": self.colors.tint,
            "accent1": one,
            "accent2": two,
            "accent3": three,
            "accent4": self.colors.brand,
            "accent5": self.colors.muted,
            "accent6": self.colors.line,
            "hlink": one,
            "folHlink": self.colors.muted,
        }
        scheme: Any = theme.find(f".//{{{_A}}}clrScheme")
        for name, color in colors.items():
            element = scheme.find(f"{{{_A}}}{name}")
            for old in list(element):
                element.remove(old)
            etree.SubElement(element, f"{{{_A}}}srgbClr", val=color)
        for group, face in (("majorFont", self.look.heading_font), ("minorFont", self.look.text_font)):
            latin: Any = theme.find(f".//{{{_A}}}{group}/{{{_A}}}latin")
            latin.set("typeface", face)
        held._blob = etree.tostring(theme, xml_declaration=True, encoding="UTF-8", standalone=True)
        kept = next(x for x in self.file.slide_layouts if x.name == "Title Only")
        # The others are drawn for a narrower slide.
        for other in [x for x in self.file.slide_layouts if x is not kept and x.name != kept.name]:
            self.file.slide_layouts.remove(other)
        for shape in list(kept.placeholders):
            if shape.placeholder_format.idx != 0:
                shape._element.getparent().remove(shape._element)
        place = layouts()["message"].slot("title")
        assert place is not None
        _put(kept.placeholders[0], _box_of(place))
        return kept

    def saved(self) -> bytes:
        properties = self.file.core_properties
        properties.title, properties.author = _clean(self.deck.title)[:255], ""
        properties.last_modified_by = ""
        notes = [key for key, r in self.file.part.rels.items() if r.reltype.endswith("/notesMaster")]
        if notes:
            # The library makes a notes master and does not name it in the presentation; Keynote refuses the file.
            named = etree.Element(qn("p:notesMasterIdLst"))
            etree.SubElement(named, qn("p:notesMasterId")).set(qn("r:id"), notes[0])
            self.file.element.find(qn("p:sldMasterIdLst")).addnext(named)
        out = io.BytesIO()
        self.file.save(out)
        return out.getvalue()

    # ── words ──

    def _spans(self, text: str, part: p.Piece | None) -> Iterator[tuple[str, bool, bool, bool]]:
        """`text` as (words, bold, italic, still to fill in)."""
        waiting = [re.escape(_clean(words)) for words in (shown_places(part) if part is not None else []) if words]
        split = re.compile(f"({'|'.join(waiting)})") if waiting else None
        for words, bold, italic, _ in runs(text, fields=self.values):
            if isinstance(words, FactName):
                said = f"[{self.deck.labels.get(words.name) or words.name}]" if words.missing else str(words)
                yield _clean(said), bold, italic, words.missing
                continue
            for n, bit in enumerate(split.split(_clean(words)) if split else [_clean(words)]):
                if bit:
                    yield bit, bold, italic, n % 2 == 1

    def plain(self, text: str) -> str:
        return "".join(words for words, *_ in self._spans(text, None))

    def write(
        self,
        frame: Any,
        text: str,
        size: float,
        color: str,
        *,
        part: p.Piece | None = None,
        bold: bool = False,
        face: str | None = None,
        align: Any = None,
        after: float = 0,
        line: float = 1.05,
        first: bool = True,
    ) -> Any:
        paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
        paragraph.space_after, paragraph.line_spacing = Pt(after), line
        if align is not None:
            paragraph.alignment = align
        for words, strong, italic, waiting in self._spans(text, part):
            for n, row in enumerate(re.split(r"\r\n|[\r\n]", words)):
                if n:
                    paragraph.add_line_break()
                if not row:
                    continue
                run = paragraph.add_run()
                run.text = row
                run.font.size, run.font.bold, run.font.italic = Pt(size), bold or strong, italic or None
                run.font.color.rgb = rgb(self.colors.text if waiting else color)
                run.font.name = face or self.look.text_font
                if waiting:
                    mark = etree.Element(qn("a:highlight"))
                    etree.SubElement(mark, qn("a:srgbClr"), val=_YELLOW)
                    run._r.rPr.find(qn("a:solidFill")).addnext(mark)
        return paragraph

    # ── one slide ──

    def add(self, draft: SlideDraft) -> None:
        layout = layouts()[draft.layout]
        slide = self.file.slides.add_slide(self.blank)
        if layout.dark:
            slide.background.fill.solid()
            slide.background.fill.fore_color.rgb = rgb(self.colors.brand)
        if layout.id == "title" and "picture" not in draft.parts:
            self._lined(slide)
        for slot in layout.slots:
            part = draft.parts.get(slot.id)
            if part is None:
                continue
            place = _box_of(slot)
            if slot.wide_without and slot.wide_without not in draft.parts:
                place = place.part(w=_WIDTH - 2 * place.x)
            self._part(slide, layout, slot, part, place)
        if "title" not in draft.parts:
            title = slide.shapes.title
            title._element.getparent().remove(title._element)
        if not layout.dark:
            self._footer(slide)
        if draft.notes:
            slide.notes_slide.notes_text_frame.text = self.plain(draft.notes)

    def _lined(self, slide: Any) -> None:
        """The cover's fine lines as the slide's own ground, so nothing lies in the way of a click."""
        colors = self.colors
        drawn = cover_lines(colors.brand, colors.accent, colors.on_brand, shape=_WIDTH / _HEIGHT)
        _, held = slide.part.get_or_add_image_part(io.BytesIO(drawn))
        solid = slide.background._cSld.find(f".//{qn('a:solidFill')}")
        fill = etree.Element(qn("a:blipFill"))
        etree.SubElement(fill, qn("a:blip")).set(qn("r:embed"), held)
        etree.SubElement(etree.SubElement(fill, qn("a:stretch")), qn("a:fillRect"))
        solid.getparent().replace(solid, fill)

    def _part(self, slide: Any, layout: Layout, slot: Slot, part: p.Piece, place: _Box) -> None:
        ink = self.colors.on_brand if layout.dark else self.colors.text
        if isinstance(part, p.Heading):
            self._title(slide, layout, slot, part, place)
        elif isinstance(part, p.Text):
            self._text(slide, layout, slot, part, place)
        elif isinstance(part, p.Bullets) and layout.id != "timeline":
            self._list(slide, part, place, slot.size, ink)
        elif isinstance(part, p.Bullets | p.Table) and layout.id == "timeline":
            self._steps(slide, part, place, slot.size)
        elif isinstance(part, p.Table | p.Facts):
            self._table(slide, part, place)
        elif isinstance(part, p.Figures):
            self._figures(slide, part, place)
        elif isinstance(part, p.Chart):
            self._chart(slide, part, place)
        elif isinstance(part, p.Image):
            self._picture(slide, part, place, fill=layout.dark)
        else:
            raise ValueError(f"a slide holds no {part.kind}")

    def _title(self, slide: Any, layout: Layout, slot: Slot, part: p.Heading, place: _Box) -> None:
        frame = _bare(_put(slide.shapes.title, place).text_frame, MSO_ANCHOR.MIDDLE)
        color = self.colors.on_brand if layout.dark else self.colors.brand
        face = self.look.heading_font
        self.write(frame, part.text, slot.size, color, part=part, bold=True, face=face, align=PP_ALIGN.LEFT, line=1.0)
        if layout.dark:
            below = place.y + place.h + Inches(0.15)
            self._fill(slide, _Box(place.x, below, Inches(1.2), Pt(3)), self.colors.accent)

    def _text(self, slide: Any, layout: Layout, slot: Slot, part: p.Text, place: _Box) -> None:
        style = part.attrs.style if part.attrs else None
        if not layout.dark and (style == "callout" or slot.id == "side"):
            self._aside(slide, part, place.part(h=min(place.h, Inches(2.4))), slot.size)
            return
        color = self.colors.on_brand if layout.dark else self.colors.text
        if slot.id in ("source", "caption"):
            color = self.colors.muted
        label = slot.id == "label"
        if label and self.colors.on_brand == "FFFFFF":
            color = _lighter(self.colors.accent, 0.35)
        anchor = MSO_ANCHOR.BOTTOM if slot.id in ("contact", "details") else MSO_ANCHOR.TOP
        align = _ALIGN[part.attrs.align] if part.attrs and part.attrs.align else None
        frame = _frame(slide, place, anchor)
        self.write(frame, part.text, slot.size, color, part=part, bold=label, align=align, line=1.12)

    def _aside(self, slide: Any, part: p.Text, place: _Box, size: float) -> None:
        self._fill(slide, place, self.colors.tint)
        self._fill(slide, place.part(w=Pt(4)), self.colors.accent)
        inner = place.part(x=Inches(0.3), y=Inches(0.1), w=place.w - Inches(0.55), h=place.h - Inches(0.2))
        self.write(_frame(slide, inner, MSO_ANCHOR.MIDDLE), part.text, size, self.colors.text, part=part, line=1.12)

    def _list(self, slide: Any, part: p.Bullets, place: _Box, size: float, ink: str) -> None:
        frame = _frame(slide, place)
        levels = (part.attrs.levels if part.attrs else None) or []
        for n, item in enumerate(part.items):
            level = levels[n] if n < len(levels) else 0
            paragraph = self.write(frame, item, size, ink, part=part, after=size * 0.6, line=1.1, first=n == 0)
            look: Any = paragraph._p.get_or_add_pPr()
            step = Inches(0.32)
            look.set("marL", str(int(step * (level + 1))))
            look.set("indent", str(-int(step)))
            if level:
                look.set("lvl", str(level))
            look.append(etree.Element(qn("a:buClr")))
            etree.SubElement(look[-1], qn("a:srgbClr"), val=self.colors.accent)
            if part.ordered:
                etree.SubElement(look, qn("a:buFont"), typeface="+mj-lt")
                kinds = ("arabicPeriod", "alphaLcPeriod", "romanLcPeriod")
                etree.SubElement(look, qn("a:buAutoNum"), type=kinds[level % 3])
            else:
                etree.SubElement(look, qn("a:buFont"), typeface="Arial")
                etree.SubElement(look, qn("a:buChar"), char="\u2022")

    def _above(self, slide: Any, part: p.Table | p.Chart, place: _Box) -> int:
        """The lines above a table or a chart, and how much of the place they take."""
        unit = part.unit if isinstance(part, p.Chart) else None
        if not part.title and not unit:
            return 0
        high = Inches(0.75) if part.title and unit else Inches(0.4)
        frame = _frame(slide, place.part(h=high))
        if part.title:
            self.write(frame, part.title, 18, self.colors.brand, part=part, bold=True, after=1)
        if unit:
            self.write(frame, unit, 14, self.colors.muted, part=part, first=not part.title)
        return high

    def _below(self, slide: Any, part: p.Table | p.Chart, place: _Box) -> None:
        if part.source_note:
            self.write(_frame(slide, place), part.source_note, 14, self.colors.muted, part=part)

    def _table(self, slide: Any, part: p.Table | p.Facts, place: _Box) -> None:
        look = part.attrs if isinstance(part, p.Table) else None
        above = below = 0
        if isinstance(part, p.Table):
            above, below = self._above(slide, part, place), Inches(0.42) if part.source_note else 0
        headed = isinstance(part, p.Table)
        rows = [part.columns, *part.rows] if isinstance(part, p.Table) else part.rows
        across = len(rows[0])
        shares = (look.column_widths if look else None) or ([34, 66] if not headed else [])
        if len(shares) != across:
            shares = [1] * across
        sides = (look.align if look else None) or []
        high = int(min(Inches(0.56), (place.h - above - below) / len(rows)))
        size = 18 if len(rows) <= 7 and across <= 4 else 16 if across <= 5 else 14
        shape = slide.shapes.add_table(len(rows), across, place.x, place.y + above, place.w, high * len(rows))
        table = shape.table
        settings = table._tbl.tblPr
        for flag in ("firstRow", "bandRow"):
            settings.attrib.pop(flag, None)
        if headed:
            settings.set("firstRow", "1")
        settings.find(qn("a:tableStyleId")).text = _PLAIN_TABLE
        for column, share in zip(table.columns, shares, strict=True):
            column.width = Emu(place.w * share // sum(shares))
        total = bool(look and look.total_row) and len(rows) > 1
        for r, words in enumerate(rows):
            table.rows[r].height = Emu(high)
            top, last = headed and r == 0, total and r == len(rows) - 1
            for c, said in enumerate(words):
                cell = table.cell(r, c)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.margin_left = cell.margin_right = Inches(0.14)
                cell.margin_top = cell.margin_bottom = Inches(0.03)
                color = self.colors.on_brand if top else self.colors.brand if last else self.colors.text
                if not headed and c == 0:
                    color = self.colors.muted
                align = _ALIGN[sides[c]] if c < len(sides) else PP_ALIGN.LEFT
                self.write(cell.text_frame, said, size, color, part=part, bold=top or last, align=align)
                if top or last:
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = rgb(self.colors.brand if top else self.colors.tint)
                else:
                    cell.fill.background()
                self._edge(cell, last)
        if isinstance(part, p.Table):
            end = above + high * len(rows) + Inches(0.12)
            self._below(slide, part, place.part(y=end, h=Inches(0.3)))

    def _edge(self, cell: Any, strong: bool) -> None:
        settings = cell._tc.get_or_add_tcPr()
        edge = etree.Element(qn("a:lnB"), w="12700" if strong else "6350")
        color = self.colors.brand if strong else self.colors.line
        etree.SubElement(etree.SubElement(edge, qn("a:solidFill")), qn("a:srgbClr"), val=color)
        # A cell's lines stand before its fill.
        settings.insert(0, edge)

    def _figures(self, slide: Any, part: p.Figures, place: _Box) -> None:
        """Side by side where there is room for it, one under the other in a narrow place."""
        count, gap, down = len(part.items), Inches(0.22), place.w < 2 * place.h
        along = ((place.h if down else place.w) - gap * (count - 1)) // count
        small, large = (14, 28) if down else (16, 38)
        for n, item in enumerate(part.items):
            at = n * (along + gap)
            tile = place.part(y=at, h=along) if down else place.part(x=at, w=along)
            self._fill(slide, tile, self.colors.tint)
            self._fill(slide, tile.part(h=Pt(3)), self.colors.accent)
            inner = tile.part(x=Inches(0.25), y=Inches(0.08), w=tile.w - Inches(0.4), h=tile.h - Inches(0.12))
            frame, face = _frame(slide, inner, MSO_ANCHOR.MIDDLE), self.look.heading_font
            self.write(frame, item.label, small, self.colors.muted, part=part, after=2)
            brand = self.colors.brand
            self.write(frame, item.value, large, brand, part=part, bold=True, face=face, after=2, first=False)
            if item.note:
                self.write(frame, item.note, small, self.colors.text, part=part, first=False)

    def _chart(self, slide: Any, part: p.Chart, place: _Box) -> None:
        above, below = self._above(slide, part, place), Inches(0.35) if part.source_note else 0
        room = place.part(y=above, h=place.h - above - below)
        if part.categories:
            named = part.model_copy(
                update={
                    "categories": [self.plain(x) for x in part.categories],
                    "series": [s.model_copy(update={"name": self.plain(s.name)}) for s in part.series],
                    "target": part.target and part.target.model_copy(update={"label": self.plain(part.target.label)}),
                }
            )
            add_chart(slide, named, (room.x, room.y, room.w, room.h), self.look)
        else:
            self.write(_frame(slide, room), "[No figures yet]", 18, self.colors.muted)
        self._below(slide, part, place.part(y=place.h - below, h=Inches(0.3)))

    def _steps(self, slide: Any, part: p.Bullets | p.Table, place: _Box, size: float) -> None:
        """Steps along a line: when, what and who, or the step's words alone."""
        steps = part.rows if isinstance(part, p.Table) else [["", item] for item in part.items]
        if not steps:
            return
        each, line, dot = place.w // len(steps), Inches(0.75), Inches(0.13)
        self._fill(slide, place.part(y=line - Pt(1.5), h=Pt(3)), self.colors.line)
        for n, step in enumerate(steps):
            when, what, *who = [*step, ""] if len(step) == 1 else step
            own = place.part(x=n * each, w=each - Inches(0.18))
            self._fill(slide, own.part(y=line - dot, w=2 * dot, h=2 * dot), self.colors.brand, MSO_SHAPE.OVAL)
            if when:
                frame = _frame(slide, own.part(h=Inches(0.5)), MSO_ANCHOR.BOTTOM)
                self.write(frame, when, size, self.colors.brand, part=part, bold=True)
            frame = _frame(slide, own.part(y=line + Inches(0.35)))
            self.write(frame, what, size, self.colors.text, part=part, after=6, line=1.08)
            for words in who:
                self.write(frame, words, 14, self.colors.muted, part=part, first=False)

    def _picture(self, slide: Any, part: p.Image, place: _Box, *, fill: bool) -> None:
        """The whole picture inside its place, or, behind a title, cut to cover it."""
        data, wide, high = _readable(part.file_id, self.deck.pictures.get(part.file_id))
        shape = slide.shapes.add_picture(io.BytesIO(data), 0, 0)
        if fill:
            _put(shape, place)
            shown = min(1.0, (place.w / place.h) / (wide / high)), min(1.0, (wide / high) / (place.w / place.h))
            shape.crop_left = shape.crop_right = (1 - shown[0]) / 2
            shape.crop_top = shape.crop_bottom = (1 - shown[1]) / 2
            # Under everything else: the first two entries of the tree are its own settings.
            slide.shapes._spTree.remove(shape._element)
            slide.shapes._spTree.insert(2, shape._element)
        else:
            scale = min(place.w / wide, place.h / high)
            w, h = int(wide * scale), int(high * scale)
            _put(shape, place.part(x=(place.w - w) // 2, y=(place.h - h) // 2, w=w, h=h))
        shape._element.nvPicPr.cNvPr.set("descr", _clean(part.alt))

    def _footer(self, slide: Any) -> None:
        y, high = Inches(6.92), Inches(0.26)
        self._fill(slide, _Box(_SIDE, y - Inches(0.12), _WIDTH - 2 * _SIDE, Pt(0.75)), self.colors.line)
        left = _frame(slide, _Box(_SIDE, y, Inches(9), high), MSO_ANCHOR.MIDDLE)
        self.write(left, self.deck.title, 11, self.colors.muted)
        # A box of its own: Keynote drops the words that share a line with a slide number.
        number = _frame(slide, _Box(_WIDTH - _SIDE - Inches(0.6), y, Inches(0.6), high), MSO_ANCHOR.MIDDLE)
        paragraph = self.write(number, str(len(self.file.slides)), 11, self.colors.muted, align=PP_ALIGN.RIGHT)
        run = paragraph.runs[0]._r
        run.tag = qn("a:fld")
        run.set("id", "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}")
        run.set("type", "slidenum")

    def _fill(self, slide: Any, place: _Box, color: str, shape: Any = MSO_SHAPE.RECTANGLE) -> None:
        made = _put(slide.shapes.add_shape(shape, 0, 0, 1, 1), place)
        made.fill.solid()
        made.fill.fore_color.rgb = rgb(color)
        made.line.fill.background()
        # The shape's own style draws a shadow.
        made._element.remove(made._element.find(qn("p:style")))


def _box_of(slot: Slot) -> _Box:
    x, w = (int(_WIDTH * share / 100) for share in (slot.x, slot.w))
    y, h = (int(_HEIGHT * share / 100) for share in (slot.y, slot.h))
    return _Box(x, y, w, h)


def _put(shape: Any, place: _Box) -> Any:
    shape.left, shape.top, shape.width, shape.height = (Emu(int(v)) for v in (place.x, place.y, place.w, place.h))
    return shape


def _bare(frame: Any, anchor: Any) -> Any:
    frame.word_wrap, frame.auto_size, frame.vertical_anchor = True, MSO_AUTO_SIZE.NONE, anchor
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    return frame


def _frame(slide: Any, place: _Box, anchor: Any = MSO_ANCHOR.TOP) -> Any:
    return _bare(_put(slide.shapes.add_textbox(0, 0, 1, 1), place).text_frame, anchor)


def _readable(file_id: str, data: bytes | None) -> tuple[bytes, int, int]:
    """The picture as the file holds it, with its size. One of another kind, or turned by its camera, is saved again."""
    try:
        with Image.open(io.BytesIO(data or b"")) as opened:
            if opened.width * opened.height > _PIXELS_MAX:
                raise BadPicture(file_id)
            turned = ImageOps.exif_transpose(opened)
            if data and opened.format in ("PNG", "JPEG") and turned.size == opened.size:
                return data, opened.width, opened.height
            made = io.BytesIO()
            if "A" in turned.getbands() or "transparency" in turned.info:
                turned.convert("RGBA").save(made, "PNG")
            else:
                turned.convert("RGB").save(made, "JPEG", quality=92)
            return made.getvalue(), turned.width, turned.height
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise BadPicture(file_id) from e


def build(deck: Deck) -> bytes:
    """The PowerPoint file of the slides."""
    made = _File(deck)
    for slide in deck.slides:
        made.add(slide)
    return made.saved()
