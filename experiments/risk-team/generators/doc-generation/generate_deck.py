"""Deck data (JSON) + PowerPoint template -> .pptx with native tables and charts, plus a PDF copy when possible.

    python generate_deck.py deck.json [--template T] [--pdf] [--out out]

Slide kinds: bullets, table, chart. Layouts are looked up by name in the template. python-pptx does not shrink text
or grow shapes, so limits are checked up front and a table taller than TABLE_ROOM continues on another slide;
a problem is reported with its path (slides[3].columns) and nothing is written."""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from docfill import to_pdf

HERE = Path(__file__).parent
MAX_BULLETS, MAX_BULLET_CHARS, MAX_TITLE_CHARS, MAX_CELL_CHARS = 6, 140, 120, 80
TABLE_TOP, TABLE_ROOM, TABLE_WIDTH = 1.8, 5.0, 11.9  # inches: where a table starts and the height it may use
CHARTS = {"column": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}
NAVY = RGBColor(0x1F, 0x2A, 0x44)


class DeckError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def check(deck: dict) -> list[str]:
    bad: list[str] = []

    def text(v, path, limit=None):
        if not isinstance(v, str) or not v.strip():
            bad.append(f"missing: {path}")
        elif limit and len(v) > limit:
            bad.append(f"too long: {path} is {len(v)} characters (limit {limit})")

    text(deck.get("title"), "title", MAX_TITLE_CHARS)
    slides = deck.get("slides")
    if not isinstance(slides, list) or not slides:
        bad.append("missing: slides")
        return bad
    for i, s in enumerate(slides):
        at = f"slides[{i}]"
        kind = s.get("type")
        if kind not in ("bullets", "table", "chart"):
            bad.append(f"bad value: {at}.type {kind!r} (use bullets, table or chart)")
            continue
        text(s.get("title"), f"{at}.title", MAX_TITLE_CHARS)
        if kind == "bullets":
            b = s.get("bullets")
            if not isinstance(b, list) or not b:
                bad.append(f"missing: {at}.bullets")
            else:
                if len(b) > MAX_BULLETS:
                    bad.append(f"too long: {at}.bullets has {len(b)} items (limit {MAX_BULLETS})")
                for j, item in enumerate(b):
                    text(item, f"{at}.bullets[{j}]", MAX_BULLET_CHARS)
        elif kind == "table":
            cols, rows = s.get("columns"), s.get("rows")
            if not isinstance(cols, list) or not cols:
                bad.append(f"missing: {at}.columns")
            if not isinstance(rows, list) or not rows:
                bad.append(f"missing: {at}.rows")
            elif isinstance(cols, list):
                bad += [f"bad value: {at}.rows[{j}] has {len(r)} cells for {len(cols)} columns"
                        for j, r in enumerate(rows) if not isinstance(r, list) or len(r) != len(cols)]  # fmt: skip
                bad += [f"too long: {at}.rows[{j}][{k}] is {len(str(v))} characters (limit {MAX_CELL_CHARS})"
                        for j, r in enumerate(rows) if isinstance(r, list) for k, v in enumerate(r)
                        if len(str(v)) > MAX_CELL_CHARS]  # fmt: skip
        else:
            c = s.get("chart") or {}
            if c.get("kind") not in CHARTS:
                bad.append(f"bad value: {at}.chart.kind {c.get('kind')!r} (use {', '.join(CHARTS)})")
            cats, series = c.get("categories"), c.get("series")
            if not cats:
                bad.append(f"missing: {at}.chart.categories")
            if not series:
                bad.append(f"missing: {at}.chart.series")
            for k, ser in enumerate(series or []):
                vals = ser.get("values")
                if not ser.get("name"):
                    bad.append(f"missing: {at}.chart.series[{k}].name")
                if not isinstance(vals, list) or (cats and len(vals) != len(cats)) or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) for v in vals or []
                ):
                    bad.append(f"bad value: {at}.chart.series[{k}].values must be numbers, one per category")
            if c.get("kind") == "pie" and len(series or []) > 1:
                bad.append(f"bad value: {at}.chart a pie takes one series")
    return bad


def set_title(slide, text: str, base: int) -> None:
    slide.shapes.title.text = text
    size = base if len(text) <= 60 else base - 4 if len(text) <= 90 else base - 8  # no autoshrink in python-pptx
    for r in slide.shapes.title.text_frame.paragraphs[0].runs:
        r.font.size = Pt(size)


def cell_text(v) -> tuple[str, bool]:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return format(Decimal(str(v)), ",f"), True  # the digits as written, never 118.4 -> 118.40
    return str(v), False


def column_inches(columns, rows) -> list[float]:
    """Column widths follow content but a single long cell may not starve the others: its weight is capped, and no
    column is narrower than its longest header word (a narrower one breaks the word mid-letter)."""
    weights = []
    for c, name in enumerate(columns):
        longest = max(len(cell_text(r[c])[0]) for r in rows)
        weights.append(max(min(longest, 28), max(len(w) for w in str(name).split()) + 2))
    return [TABLE_WIDTH * w / sum(weights) for w in weights]


def row_height(cells, widths) -> float:
    """Estimated inches: lines per cell from its column width at 16 pt (about 9 characters per inch)."""
    lines = max(-(-len(text) // max(int(w * 9) - 2, 1)) for text, w in zip(cells, widths))
    return 0.2 + 0.28 * lines


def paginate(columns, rows) -> list[list]:
    widths = column_inches(columns, rows)
    header = row_height([str(c) for c in columns], widths)
    pages, page, used = [], [], header
    for r in rows:
        h = row_height([cell_text(v)[0] for v in r], widths)
        if page and used + h > TABLE_ROOM:
            pages.append(page)
            page, used = [], header
        page.append(r)
        used += h
    return pages + [page]


def add_table(slide, columns, rows) -> None:
    widths = column_inches(columns, rows)
    heights = [row_height([str(c) for c in columns], widths)] + [row_height([cell_text(v)[0] for v in r], widths) for r in rows]
    shape = slide.shapes.add_table(len(rows) + 1, len(columns), Inches(0.7), Inches(TABLE_TOP), Inches(TABLE_WIDTH), Inches(sum(heights)))
    table = shape.table
    for c, w in enumerate(widths):
        table.columns[c].width = Inches(w)
    for r, h in enumerate(heights):
        table.rows[r].height = Inches(h)
    for c, name in enumerate(columns):
        cell = table.cell(0, c)
        cell.text = str(name)
        run = cell.text_frame.paragraphs[0].runs[0]
        run.font.size, run.font.bold = Pt(16), True
    for r, row in enumerate(rows, start=1):
        for c, v in enumerate(row):
            text, numeric = cell_text(v)
            cell = table.cell(r, c)
            cell.text = text
            para = cell.text_frame.paragraphs[0]
            para.runs[0].font.size = Pt(16)
            if numeric:
                para.alignment = PP_ALIGN.RIGHT


def add_chart(slide, spec: dict) -> None:
    data = CategoryChartData()
    data.categories = spec["categories"]
    for s in spec["series"]:
        data.add_series(s["name"], s["values"])
    frame = slide.shapes.add_chart(CHARTS[spec["kind"]], Inches(0.7), Inches(1.7), Inches(11.9), Inches(5.2), data)
    chart = frame.chart
    chart.font.size = Pt(14)
    chart.has_title = False  # the slide title says it; left alone, a single series prints its name as a chart title
    chart.has_legend = len(spec["series"]) > 1 or spec["kind"] == "pie"
    if chart.has_legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
    if spec["kind"] != "pie":
        chart.value_axis.has_major_gridlines = True
        if spec["kind"] == "column":
            chart.value_axis.minimum_scale = spec.get("axis_min", 0)  # an auto axis starts near the data and exaggerates bars
        if spec.get("value_axis_title"):
            chart.value_axis.has_title = True
            chart.value_axis.axis_title.text_frame.text = spec["value_axis_title"]
    if len(spec["series"]) == 1:
        plot = chart.plots[0]
        plot.has_data_labels = True
        plot.data_labels.font.size = Pt(13)
        plot.data_labels.number_format, plot.data_labels.number_format_is_linked = spec.get("label_format", "General"), False


def build(deck: dict, template: Path) -> Presentation:
    problems = check(deck)
    if problems:
        raise DeckError(problems)
    prs = Presentation(template)
    layouts = {layout.name: layout for layout in prs.slide_layouts}
    need = ("Title Slide", "Title and Content", "Title Only")
    if missing := [n for n in need if n not in layouts]:
        raise DeckError([f"template: no layout named {n!r} (has {', '.join(layouts)})" for n in missing])
    s = prs.slides.add_slide(layouts["Title Slide"])
    set_title(s, deck["title"], 40)
    if deck.get("subtitle"):
        s.placeholders[1].text = deck["subtitle"]
    for spec in deck["slides"]:
        kind, title = spec["type"], spec["title"]
        if kind == "table":
            for n, rows in enumerate(paginate(spec["columns"], spec["rows"])):
                slide = prs.slides.add_slide(layouts["Title Only"])
                set_title(slide, title if n == 0 else f"{title} (cont.)", 30)
                add_table(slide, spec["columns"], rows)
                _notes(slide, spec)
            continue
        slide = prs.slides.add_slide(layouts["Title and Content" if kind == "bullets" else "Title Only"])
        set_title(slide, title, 30)
        if kind == "bullets":
            body = slide.placeholders[1].text_frame
            body.text = spec["bullets"][0]
            for b in spec["bullets"][1:]:
                body.add_paragraph().text = b
        else:
            add_chart(slide, spec["chart"])
        _notes(slide, spec)
    return prs


def _notes(slide, spec) -> None:
    if spec.get("notes"):
        slide.notes_slide.notes_text_frame.text = spec["notes"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("deck", type=Path)
    ap.add_argument("--template", type=Path, default=HERE / "templates" / "portfolio-deck.pptx")
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--pdf", action="store_true")
    a = ap.parse_args(argv)
    try:
        prs = build(json.loads(a.deck.read_text()), a.template)
    except json.JSONDecodeError as e:
        print(f"deck is not valid JSON: {e}", file=sys.stderr)
        return 2
    except DeckError as e:
        print(f"not written: {len(e.problems)} problem(s)", file=sys.stderr)
        for p in e.problems:
            print(f"  {p}", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f"{a.deck.stem}.pptx"
    prs.save(path)
    print(path)
    if a.pdf:
        pdf = to_pdf(path)
        print(pdf if pdf else "pdf skipped: no soffice on PATH and no converter image (docker)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
