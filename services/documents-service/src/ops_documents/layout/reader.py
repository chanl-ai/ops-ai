# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The local reader: Docling (with RapidOCR on scanned pages, CPU only) turns a PDF into pages of words with ids and
boxes, tables as grids of word ids, and flagged regions. Nothing leaves the process; there is no hosted OCR.

Regions are flagged from what the page itself shows, so the vision model is asked only about them:

- chart: a picture Docling found.
- struck: a horizontal line drawn through the middle of words (a strike-through), one region per line. The lines come
  from pdfplumber, since Docling keeps no drawn lines; a scanned page has none, so its strikes are not flagged.
- handwriting: words drawn rotated off the baseline, or OCR words below HANDWRITING_CONFIDENCE.

Docling is the optional `layout` extra and is imported only when a reader is built, so the service and its tests
import this module without it. Boxes are in points from the page's top left."""

from __future__ import annotations

import io
import itertools
import time
from typing import Any, cast

import pdfplumber

from ops_documents.layout.words import Box, Page, Region, Table, Word

HANDWRITING_CONFIDENCE = 0.5
# A strike-through crosses a word between these fractions of its height, measured from the top.
STRIKE_BAND = (0.3, 0.8)
ROTATED_DEGREES = 2.0


class Reader:
    """One Docling converter, built once: building it loads the layout, table and OCR models (tens of seconds)."""

    def __init__(self) -> None:
        from docling.datamodel.base_models import InputFormat  # noqa: PLC0415
        from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions  # noqa: PLC0415
        from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption  # noqa: PLC0415

        options = PdfPipelineOptions(
            do_ocr=True, do_table_structure=True, generate_parsed_pages=True, ocr_options=RapidOcrOptions()
        )
        self._converter = DocumentConverter(
            allowed_formats=[InputFormat.PDF, InputFormat.IMAGE, InputFormat.DOCX],
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options),
                            InputFormat.IMAGE: ImageFormatOption(pipeline_options=options)},
        )  # fmt: skip

    def read(self, data: bytes, name: str = "file.pdf") -> list[Page]:
        """A PDF, a page image (PNG, JPEG) or a DOCX, by the name's extension."""
        from docling.datamodel.base_models import DocumentStream  # noqa: PLC0415

        started = time.perf_counter()
        result = self._converter.convert(DocumentStream(name=name, stream=io.BytesIO(data)))
        lines: dict[int, list[tuple[float, float, float]]] = {}
        swatches: dict[int, list[tuple[float, float, float, str]]] = {}
        if name.lower().endswith(".pdf"):
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                lines = {n: _lines(p) for n, p in enumerate(pdf.pages, start=1)}
                swatches = {n: _swatches(p) for n, p in enumerate(pdf.pages, start=1)}
        pages = [_page(p, lines.get(p.page_no, [])) for p in result.pages]
        for page in pages:
            _colour_legend(page, swatches.get(page.number, []))
        if not pages:
            pages = [_flowing(result.document)]
        by_number = {p.number: p for p in pages}
        doc: Any = result.document
        for t, item in enumerate(doc.tables):
            if item.prov and (page := by_number.get(item.prov[0].page_no)):
                whole = _table(f"p{page.number}t{t}", item, page, _height(result, page.number))
                page.tables += split(whole, page)
                page.source_tables += 1
        for c, item in enumerate(doc.pictures):
            if item.prov and (page := by_number.get(item.prov[0].page_no)):
                box = _box(item.prov[0].bbox, _height(result, page.number))
                page.regions.append(Region(f"p{page.number}chart{c}", page.number, "chart", box))
        seconds = (time.perf_counter() - started) / max(len(pages), 1)
        for page in pages:
            page.seconds = seconds
            page.readable = bool(page.words)
        return pages


def _height(result: Any, number: int) -> float:
    page = next(p for p in result.pages if p.page_no == number)
    return float(page.size.height) if page.size else 0.0


def _box(bbox: Any, height: float) -> Box:
    b = bbox.to_top_left_origin(height)
    return Box(float(b.l), float(b.t), float(b.r), float(b.b))


def _lines(page: Any) -> list[tuple[float, float, float]]:
    """Horizontal strokes on a page as (x0, x1, y from the top): drawn lines, and rectangles under 2 points tall."""
    out = [
        (float(ln["x0"]), float(ln["x1"]), float(ln["top"])) for ln in page.lines if abs(ln["top"] - ln["bottom"]) <= 1
    ]
    out += [(float(r["x0"]), float(r["x1"]), (float(r["top"]) + float(r["bottom"])) / 2) for r in page.rects
            if float(r["bottom"]) - float(r["top"]) < 2]  # fmt: skip
    return out


def _swatches(page: Any) -> list[tuple[float, float, float, str]]:
    """Small filled squares, a chart legend's swatches, as (right edge, top, bottom, fill colour)."""
    out = list[tuple[float, float, float, str]]()
    for r in page.rects:
        w, h, fill = float(r["x1"]) - float(r["x0"]), float(r["bottom"]) - float(r["top"]), r.get("non_stroking_color")
        if 3 <= w <= 20 and 3 <= h <= 20 and fill is not None:
            out.append((float(r["x1"]), float(r["top"]), float(r["bottom"]), _hex(fill)))
    return out


def _hex(colour: Any) -> str:
    """pdfplumber's fill colour (grey, RGB or CMYK components from 0 to 1) as #rrggbb."""
    parts: list[Any] = list(cast(list[Any], colour)) if isinstance(colour, list | tuple) else [colour]
    c = [float(v) for v in parts]
    if len(c) == 1:
        c = c * 3
    elif len(c) == 4:
        k = c[3]
        c = [(1 - v) * (1 - k) for v in c[:3]]
    return "#" + "".join(f"{round(v * 255):02x}" for v in c[:3])


def _colour_legend(page: Page, swatches: list[tuple[float, float, float, str]]) -> None:
    """A word starting just right of a swatch, on its line, is a legend entry: it and the words after it on that line
    up to the next swatch take the swatch's colour, so a series read from another colour can be caught."""
    for right, top, bottom, fill in swatches:

        def on_line(w: Word, right: float = right, top: float = top, bottom: float = bottom) -> bool:
            return 0 <= w.box.x0 - right <= 160 and top - 4 <= (w.box.y0 + w.box.y1) / 2 <= bottom + 4

        line = sorted((w for w in page.words if on_line(w)), key=lambda w: w.box.x0)
        nexts = [r for r, t, b, _ in swatches if r > right and t - 4 <= (top + bottom) / 2 <= b + 4]
        stop = min(nexts) if nexts else float("inf")
        if line and line[0].box.x0 - right <= 12:
            for w in line:
                if w.box.x0 < stop:
                    w.colour = fill


def _page(p: Any, lines: list[tuple[float, float, float]]) -> Page:
    # Docling numbers pages from 1.
    number, height = p.page_no, float(p.size.height) if p.size else 0.0
    parsed = p.parsed_page
    # The text layer's words, plus OCR's lines (OCR gives lines, not words) split into words.
    cells: list[Any] = list(parsed.word_cells) if parsed is not None else []
    text_lines: list[Any] = list(parsed.textline_cells) if parsed is not None else []
    cells += [c for c in text_lines if c.from_ocr]
    words, rotated = list[Word](), list[Word]()
    for cell in (c for c in cells if c.text.strip()):
        tilted = abs(float(cell.rect.angle) * 57.2958) % 360
        for word in _split_cell(cell, number, height, len(words)):
            words.append(word)
            if min(tilted, 360 - tilted) > ROTATED_DEGREES or (
                cell.from_ocr and word.confidence < HANDWRITING_CONFIDENCE
            ):
                rotated.append(word)
    page = Page(number=number, words=words, tables=[], regions=[])
    for s, line in enumerate(lines):
        struck = _struck_by(line, words)
        if struck:
            page.regions.append(Region(f"p{number}struck{s}", number, "struck", _union(w.box for w in struck)))
    if rotated:
        page.regions.append(Region(f"p{number}hand0", number, "handwriting", _union(w.box for w in rotated)))
    return page


def _split_cell(cell: Any, number: int, height: float, first: int) -> list[Word]:
    """A cell's words, each with a share of the cell's box by its length."""
    box, tokens = _box(cell.rect.to_bounding_box(), height), cell.text.split()
    total, x, out = sum(len(t) + 1 for t in tokens), box.x0, list[Word]()
    for k, token in enumerate(tokens):
        width = (box.x1 - box.x0) * (len(token) + 1) / total
        out.append(
            Word(f"p{number}w{first + k}", number, token, Box(x, box.y0, x + width, box.y1), float(cell.confidence))
        )
        x += width
    return out


def _flowing(doc: Any) -> Page:
    """A DOCX has no pages to lay out: one page of its paragraphs' words in order, with no boxes, and its tables."""
    page = Page(number=1, words=[], tables=[], regions=[])
    for item in doc.texts:
        for token in str(item.text).split():
            page.words.append(Word(f"p1w{len(page.words)}", 1, token, Box(0, 0, 0, 0)))
    for t, item in enumerate(doc.tables):
        page.tables += split(_table(f"p1t{t}", item, page, 0.0), page)
    return page


def _struck_by(line: tuple[float, float, float], words: list[Word]) -> list[Word]:
    """The words a horizontal line runs through, between STRIKE_BAND of their height (an underline sits below the
    band, so it is not a strike)."""
    x0, x1, y = line
    out = list[Word]()
    for w in words:
        top, bottom = (
            w.box.y0 + STRIKE_BAND[0] * (w.box.y1 - w.box.y0),
            w.box.y0 + STRIKE_BAND[1] * (w.box.y1 - w.box.y0),
        )
        covered = min(x1, w.box.x1) - max(x0, w.box.x0)
        if top <= y <= bottom and covered >= 0.6 * (w.box.x1 - w.box.x0):
            out.append(w)
    return out


def _union(boxes: Any) -> Box:
    bs = list(boxes)
    return Box(min(b.x0 for b in bs), min(b.y0 for b in bs), max(b.x1 for b in bs), max(b.y1 for b in bs))


def _inside(word: Word, box: Box) -> bool:
    cx, cy = (word.box.x0 + word.box.x1) / 2, (word.box.y0 + word.box.y1) / 2
    return box.x0 <= cx <= box.x1 and box.y0 <= cy <= box.y1


def split(table: Table, page: Page) -> list[Table]:
    """Docling reads two statements stacked under each other as one table. A row with a label and no values is a
    section title: the table is cut there, the title dropped, and the row after it is the next table's header row."""
    from ops_documents.layout.tables import text_of  # noqa: PLC0415

    cuts = [r for r, row in enumerate(table.grid)
            if row and text_of(row[0], page) and not any(text_of(c, page) for c in row[1:])]  # fmt: skip
    if not cuts:
        return [table]
    bounds = [*cuts, len(table.grid)]
    parts = [table.grid[a + 1 : b] for a, b in itertools.pairwise(bounds)]
    if cuts[0] > 0:
        parts.insert(0, table.grid[: cuts[0]])
    tables = [Table(f"{table.id}.{i}", table.page, g) for i, g in enumerate(p for p in parts if len(p) > 1)]
    if len(tables) > 1:
        page.problems.append({"check": f"tables_merged:{table.id}", "why": f"one table read, split into {len(tables)}"})
    return tables


def _table(ident: str, item: Any, page: Page, height: float) -> Table:
    """Docling's cells as a grid of word ids: each cell holds the page's words whose centre is inside it. A cell with
    text but no matching word (Docling's text, no word box) gets a word of its own, so it can still be cited."""
    data = item.data
    grid: list[list[list[str]]] = [[[] for _ in range(data.num_cols)] for _ in range(data.num_rows)]
    for k, cell in enumerate(data.table_cells):
        r, c = cell.start_row_offset_idx, cell.start_col_offset_idx
        if r >= data.num_rows or c >= data.num_cols:
            continue
        box = _box(cell.bbox, height) if cell.bbox is not None and height else None
        ids = [w.id for w in page.words if _inside(w, box)] if box is not None else []
        if not ids and cell.text.strip():
            made = [
                Word(f"{ident}c{k}w{i}", page.number, tok, box or Box(0, 0, 0, 0))
                for i, tok in enumerate(cell.text.split())
            ]
            page.words += made
            ids = [w.id for w in made]
        grid[r][c] = ids
    return Table(id=ident, page=page.number, grid=grid)
