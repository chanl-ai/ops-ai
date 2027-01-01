# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A chart of a written document as a Word chart: the values it draws are held twice, in the chart itself and in a
workbook embedded beside it, which is what some readers draw from and what Word edits."""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from typing import Any
from xml.sax.saxutils import escape

from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from ops_contracts import pieces as p
from ops_documents.word_theme import chosen
from ops_office.numbers import number_format

_CHART_MIME = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
_BOOK_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_SHEET = "Sheet1"
_NO_LINE = "<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>"

# A chart's height as a percent of its width where none is set; a pie keeps its own.
_HEIGHT = 34


def _words(*, bold: bool = False, color: str | None = None) -> str:
    """The document's face, a little under its size, on whatever text the element holding this draws."""
    face, size = chosen().text_font, int((chosen().text_size - 2) * 100)
    ink = f'<a:solidFill><a:srgbClr val="{color or chosen().text}"/></a:solidFill>'
    return (
        f'<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="{size}" b="{int(bold)}">{ink}'
        f'<a:latin typeface="{face}"/><a:cs typeface="{face}"/></a:defRPr></a:pPr>'
        '<a:endParaRPr lang="en-US"/></a:p></c:txPr>'
    )


def _numbers(values: Sequence[float]) -> str:
    return f'<c:numFmt formatCode="{number_format(values)}" sourceLinked="0"/>'


def _shows(*, value: bool, name: bool = False) -> str:
    """What a label says, in the order the elements are given in."""
    flags = {"LegendKey": False, "Val": value, "CatName": False, "SerName": name, "Percent": False, "BubbleSize": False}
    return "".join(f'<c:show{flag} val="{int(on)}"/>' for flag, on in flags.items())


def _line(color: str) -> str:
    return f'<c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></a:ln></c:spPr>'


def _book(piece: p.Chart) -> bytes:
    """Categories down the first column, one column per series under its name."""
    book = Workbook()
    sheet: Any = book.active
    sheet.title = _SHEET

    def put(row: int, column: int, value: str | float) -> None:
        cell = sheet.cell(row, column, value)
        # Text stays text: a category that begins with "=" is not a formula.
        if isinstance(value, str):
            cell.data_type = "s"

    for row, category in enumerate(piece.categories, 2):
        put(row, 1, category)
    columns = [(series.name, series.values) for series in piece.series]
    if piece.target:
        columns.append((_target_name(piece.target), [piece.target.value] * len(piece.categories)))
    for column, (name, values) in enumerate(columns, 2):
        put(1, column, name)
        for row, value in enumerate(values, 2):
            put(row, column, value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _cached(values: Sequence[object], kind: str, cells: str) -> str:
    """A reference into the workbook with the values it holds; `kind` is str or num."""
    points = "".join(f'<c:pt idx="{n}"><c:v>{escape(str(v))}</c:v></c:pt>' for n, v in enumerate(values))
    head = "<c:formatCode>General</c:formatCode>" if kind == "num" else ""
    return (
        f"<c:{kind}Ref><c:f>{_SHEET}!{cells}</c:f>"
        f'<c:{kind}Cache>{head}<c:ptCount val="{len(values)}"/>{points}</c:{kind}Cache></c:{kind}Ref>'
    )


def _fill(n: int, kind: str) -> str:
    """The colour of series (or slice) `n`; a line chart's colour is its line's."""
    fill = f'<a:solidFill><a:srgbClr val="{chosen().chart[n % len(chosen().chart)]}"/></a:solidFill>'
    line = f'<c:spPr><a:ln w="28575" cap="rnd">{fill}<a:round/></a:ln></c:spPr>'
    return line if kind == "line" else f"<c:spPr>{fill}</c:spPr>"


def _dot(n: int) -> str:
    """A dot on each point of line `n`, with a ring that parts it from the line."""
    fill = f'<a:solidFill><a:srgbClr val="{chosen().chart[n % len(chosen().chart)]}"/></a:solidFill>'
    ring = '<a:ln w="12700"><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill></a:ln>'
    return f'<c:marker><c:symbol val="circle"/><c:size val="7"/><c:spPr>{fill}{ring}</c:spPr></c:marker>'


def _axis(piece: p.Chart) -> tuple[str, str, str]:
    """The value axis' ends and step, even numbers about four steps apart over the values and zero, as two elements:
    one for the axis' scaling and one for the axis. A reader that ignores the step alone follows the ends. Third, how
    its numbers are written."""
    values = [v for s in piece.series for v in s.values]
    values += [piece.target.value] if piece.target else []
    # Room for the number written over the highest value.
    room = 1.06 if piece.attrs and piece.attrs.labels else 1.0
    low, high = min([0, *values]), max([0, *values]) * room
    if high == low:
        return "", "", _numbers(values)
    rough = (high - low) / 4
    ten = 10 ** math.floor(math.log10(rough))
    step = next(m * ten for m in (1, 2, 2.5, 5, 10) if m * ten >= rough)
    top, bottom = math.ceil(high / step) * step, math.floor(low / step) * step
    ends = f'<c:max val="{top:.12g}"/><c:min val="{bottom:.12g}"/>'
    return ends, f'<c:majorUnit val="{step:.12g}"/>', _numbers([step, top, bottom])


def _labels(piece: p.Chart) -> str:
    """The values written on a series, as `attrs.labels` asks; above a line, so none sits on it."""
    asked = piece.attrs.labels if piece.attrs else None
    if not asked or not piece.categories:
        return ""
    look = _numbers([v for s in piece.series for v in s.values]) + _words(bold=True)
    look += '<c:dLblPos val="t"/>' if piece.type == "line" else ""
    if asked != "ends":
        return f"<c:dLbls>{look}{_shows(value=True)}</c:dLbls>"
    ends = sorted({0, len(piece.categories) - 1})
    some = "".join(f'<c:dLbl><c:idx val="{n}"/>{look}{_shows(value=True)}</c:dLbl>' for n in ends)
    return f"<c:dLbls>{some}{_shows(value=False)}</c:dLbls>"


def _target_value(target: p.ChartTarget) -> str:
    places = number_format([target.value]).partition(".")[2]
    return f"{target.value:,.{len(places)}f}"


def _target_name(target: p.ChartTarget) -> str:
    """The target's name and value for the workbook, the value alone when it has no name."""
    return f"{target.label}: {_target_value(target)}" if target.label else _target_value(target)


def target_said(piece: p.Chart) -> str | None:
    """What the dashed line stands for, for the line under the chart; the screen says it in the same words."""
    if piece.target is None or piece.type == "pie":
        return None
    return f"Dashed line: {piece.target.label or 'target'}, {_target_value(piece.target)}"


def _target(piece: p.Chart) -> str:
    """The target as a dashed line across the categories, a series of its own (`target_said` names it). A trend line
    would reach further out, but readers list those differently."""
    if piece.target is None:
        return ""
    n, last = len(piece.series), len(piece.categories) + 1
    column = get_column_letter(n + 2)
    values = [piece.target.value] * len(piece.categories)
    ink = f'<a:solidFill><a:srgbClr val="{chosen().text}"/></a:solidFill>'
    # One category has no line to draw, so a dash marks it.
    mark = (
        f'<c:symbol val="dash"/><c:size val="20"/><c:spPr>{ink}<a:ln>{ink}</a:ln></c:spPr>'
        if len(piece.categories) == 1
        else '<c:symbol val="none"/>'
    )
    return (
        '<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>'
        f'<c:ser><c:idx val="{n}"/><c:order val="{n}"/>'
        f"<c:tx>{_cached([_target_name(piece.target)], 'str', f'${column}$1')}</c:tx>"
        f'<c:spPr><a:ln w="19050">{ink}<a:prstDash val="dash"/></a:ln></c:spPr><c:marker>{mark}</c:marker>'
        f"<c:cat>{_cached(piece.categories, 'str', f'$A$2:$A${last}')}</c:cat>"
        f"<c:val>{_cached(values, 'num', f'${column}$2:${column}${last}')}</c:val>"
        '<c:smooth val="0"/></c:ser><c:marker val="1"/><c:axId val="1"/><c:axId val="2"/></c:lineChart>'
    )


def _xml(piece: p.Chart) -> bytes:
    last = len(piece.categories) + 1
    series = ""
    for n, s in enumerate(piece.series):
        column = get_column_letter(n + 2)
        if piece.type == "pie":
            marks = "".join(
                f'<c:dPt><c:idx val="{i}"/><c:bubble3D val="0"/>{_fill(i, "pie")}</c:dPt>'
                for i in range(len(piece.categories))
            )
        else:
            marks = ""
        series += (
            f'<c:ser><c:idx val="{n}"/><c:order val="{n}"/>'
            f"<c:tx>{_cached([s.name], 'str', f'${column}$1')}</c:tx>"
            f"{'' if piece.type == 'pie' else _fill(n, piece.type)}{marks}"
            f"{_dot(n) if piece.type == 'line' else ''}"
            f"{_labels(piece)}"
            f"<c:cat>{_cached(piece.categories, 'str', f'$A$2:$A${last}')}</c:cat>"
            f"<c:val>{_cached(s.values, 'num', f'${column}$2:${column}${last}')}</c:val></c:ser>"
        )
    hidden = ""
    if piece.type == "pie":
        plot = f'<c:pieChart><c:varyColors val="1"/>{series}</c:pieChart>'
    else:
        kind = '<c:barDir val="col"/><c:grouping val="clustered"/>'
        kind = kind if piece.type == "bar" else '<c:grouping val="standard"/>'
        ends, unit, numbers = _axis(piece)
        flat = '<c:majorTickMark val="none"/><c:minorTickMark val="none"/>'
        grid = f"<c:majorGridlines>{_line(chosen().line)}</c:majorGridlines>"
        bare = "<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>"
        quiet = _words(color=chosen().muted)
        apart = '<c:gapWidth val="110"/>' if piece.type == "bar" else ""
        sides = (
            ("catAx", 1, "b", 2, "", f"{flat}{_line(chosen().line)}{quiet}", ""),
            ("valAx", 2, "l", 1, ends, f"{grid}{numbers}{flat}{bare}{quiet}", unit),
        )
        axes = "".join(
            f'<c:{axis}><c:axId val="{own}"/><c:scaling><c:orientation val="minMax"/>{held}</c:scaling>'
            f'<c:delete val="0"/><c:axPos val="{side}"/>{look}<c:crossAx val="{other}"/>{extra}</c:{axis}>'
            for axis, own, side, other, held, look, extra in sides
        )
        plot = (
            f'<c:{piece.type}Chart>{kind}<c:varyColors val="0"/>{series}{apart}'
            f'<c:axId val="1"/><c:axId val="2"/></c:{piece.type}Chart>{_target(piece)}{axes}'
        )
        # The line under the chart names the target, so the legend does not.
        if piece.target:
            hidden = f'<c:legendEntry><c:idx val="{len(piece.series)}"/><c:delete val="1"/></c:legendEntry>'
    # A title already names a lone series; a pie's legend names its slices.
    legend = f'<c:legend><c:legendPos val="b"/>{hidden}<c:overlay val="0"/>{_words()}</c:legend>'
    if piece.type != "pie" and len(piece.series) == 1 and piece.title:
        legend = ""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<c:roundedCorners val="0"/>'
        f'<c:chart><c:autoTitleDeleted val="1"/><c:plotArea><c:layout/>{plot}{_NO_LINE}</c:plotArea>'
        f'{legend}<c:plotVisOnly val="1"/></c:chart>'
        f"{_NO_LINE}{_words()}"
        # The workbook is the chart part's first relationship.
        '<c:externalData r:id="rId1"><c:autoUpdate val="0"/></c:externalData>'
        "</c:chartSpace>"
    ).encode()


def add_chart(document: Any, piece: p.Chart, number: int, width: int) -> Any:
    """The drawing of the chart, `width` EMU wide, for a run to hold. Both parts are built before anything is attached,
    so one that cannot be built leaves nothing behind."""
    xml, book = _xml(piece), _book(piece)
    package = document.part.package
    chart = Part(PackURI(f"/word/charts/chart{number}.xml"), _CHART_MIME, xml, package)
    workbook = Part(PackURI(f"/word/embeddings/Microsoft_Excel_Worksheet{number}.xlsx"), _BOOK_MIME, book, package)
    chart.relate_to(workbook, RT.PACKAGE)
    rid = document.part.relate_to(chart, RT.CHART)
    # A pie is round, so a narrower frame keeps it in the middle.
    across = width * 2 // 3 if piece.type == "pie" else width
    percent = piece.attrs.height if piece.attrs else None
    tall = across * (percent or _HEIGHT) // 100
    if piece.type == "pie" and not percent:
        tall = width * 9 // 16
    drawing = parse_xml(
        '<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{across}" cy="{tall}"/>'
        f'<wp:docPr id="{1000 + number}" name="Chart {number}"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        f'<c:chart r:id="{rid}"/></a:graphicData></a:graphic></wp:inline></w:drawing>'
    )
    return drawing
