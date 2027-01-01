# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A chart of a written item as PowerPoint's own, with its numbers beside it to edit."""

from __future__ import annotations

import math
from collections.abc import Sequence
from copy import deepcopy
from typing import Any, cast

from lxml import etree
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_MARK
from pptx.oxml.ns import qn
from pptx.util import Pt

from ops_contracts import pieces as p
from ops_office.numbers import number_format

_KINDS = {"bar": XL_CHART_TYPE.COLUMN_CLUSTERED, "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}
_SPACES = (
    'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
)


def rgb(color: str) -> Any:
    """A colour of six hex digits as the file's own."""
    return cast(Any, RGBColor).from_string(color)


def ends(values: Sequence[float], room: float = 1.0) -> tuple[float, float, float] | None:
    """The axis' bottom, top and step: even numbers about four steps apart over the values and zero. `room` above one
    leaves that much more at the top, for what is written over the highest value."""
    low, high = min([0, *values]), max([0, *values]) * room
    if high == low:
        return None
    rough = (high - low) / 4
    ten = 10 ** math.floor(math.log10(rough))
    step = next(m * ten for m in (1, 2, 2.5, 5, 10) if m * ten >= rough)
    return math.floor(low / step) * step, math.ceil(high / step) * step, step


def _target_name(target: p.ChartTarget) -> str:
    places = len(number_format([target.value]).partition(".")[2])
    value = f"{target.value:,.{places}f}"
    return f"{target.label}: {value}" if target.label else value


def _axes(chart: Any, part: p.Chart, look: p.ThemeLook, labelled: bool) -> None:
    values = [v for s in part.series for v in s.values] + ([part.target.value] if part.target else [])
    up, across = chart.value_axis, chart.category_axis
    if found := ends(values, 1.06 if labelled else 1.0):
        up.minimum_scale, up.maximum_scale, up.major_unit = found
        up.tick_labels.number_format = number_format(found)
        up.tick_labels.number_format_is_linked = False
    grid = up.major_gridlines.format.line
    grid.color.rgb, grid.width = rgb(look.colors.line), Pt(0.5)
    up.format.line.fill.background()
    up.major_tick_mark = across.major_tick_mark = XL_TICK_MARK.NONE
    across.format.line.color.rgb = rgb(look.colors.muted)


def _dashed(chart: Any, ink: str, alone: bool) -> None:
    """The last series, which is the target, as a dashed line over the others."""
    plots = (chart._chartSpace.find(f".//{qn(tag)}") for tag in ("c:barChart", "c:lineChart"))
    plot = next(x for x in plots if x is not None)
    series = plot.findall(qn("c:ser"))[-1]
    for tag in ("c:invertIfNegative", "c:spPr", "c:dLbls", "c:marker"):
        for old in series.findall(qn(tag)):
            series.remove(old)
    fill = f"<a:solidFill><a:srgbClr val='{ink}'/></a:solidFill>"
    # One category has no line to draw, so a dash marks it.
    mark = (
        f"<c:symbol val='dash'/><c:size val='20'/><c:spPr>{fill}<a:ln>{fill}</a:ln></c:spPr>"
        if alone
        else "<c:symbol val='none'/>"
    )
    drawn = etree.fromstring(
        f"<x {_SPACES}><c:spPr><a:ln w='22225'>{fill}<a:prstDash val='dash'/></a:ln></c:spPr>"
        f"<c:marker>{mark}</c:marker></x>"
    )
    after = series.find(qn("c:tx"))
    for element in reversed(list(drawn)):
        after.addnext(element)
    if plot.tag == qn("c:lineChart"):
        return
    plot.remove(series)
    etree.SubElement(series, qn("c:smooth"), val="0")
    lines = etree.fromstring(
        f"<c:lineChart {_SPACES}><c:grouping val='standard'/><c:varyColors val='0'/></c:lineChart>"
    )
    lines.append(series)
    etree.SubElement(lines, qn("c:marker"), val="1")
    for axis in plot.findall(qn("c:axId")):
        lines.append(deepcopy(axis))
    plot.addnext(lines)


def _legend(chart: Any, part: p.Chart) -> None:
    """A title already names a lone series; a pie's legend names its slices."""
    alone = part.type != "pie" and len(part.series) == 1 and bool(part.title or part.unit)
    chart.has_legend = part.target is not None if alone else True
    if not chart.has_legend:
        return
    chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.BOTTOM, False
    if alone:
        hidden = etree.fromstring(f"<c:legendEntry {_SPACES}><c:idx val='0'/><c:delete val='1'/></c:legendEntry>")
        chart.legend._element.find(qn("c:legendPos")).addnext(hidden)


def add_chart(slide: Any, part: p.Chart, place: tuple[int, int, int, int], look: p.ThemeLook) -> None:
    """Draws the chart in `place`: left, top, width and height. It has at least one category."""
    every = [v for s in part.series for v in s.values]
    data: Any = CategoryChartData(number_format=number_format(every))
    data.categories = part.categories
    for one in part.series:
        data.add_series(one.name, one.values)
    target = part.target if part.type != "pie" else None
    if target:
        data.add_series(_target_name(target), [target.value] * len(part.categories))
    chart: Any = slide.shapes.add_chart(_KINDS[part.type], *place, data).chart
    chart.has_title = False
    chart.font.size, chart.font.name = Pt(14), look.text_font
    chart.font.color.rgb = rgb(look.colors.muted)
    asked = part.attrs.labels if part.attrs else None
    if part.type != "pie":
        _axes(chart, part, look, bool(asked))
    if part.type == "bar":
        chart.plots[0].gap_width = 90
    last = len(part.categories) - 1
    for n, series in enumerate(list(chart.plots[0].series)[: len(part.series)]):
        _series(series, part, look, n)
        for at in sorted({0, last}) if asked == "ends" else range(last + 1) if asked else ():
            label = series.points[at].data_label
            if part.type != "pie":
                label.position = XL_LABEL_POSITION.ABOVE if part.type == "line" else XL_LABEL_POSITION.OUTSIDE_END
            label.font.size, label.font.bold = Pt(15), True
            label.font.color.rgb = rgb(look.colors.text)
    if target:
        _dashed(chart, look.colors.text, last == 0)
    _legend(chart, part.model_copy(update={"target": target}))


def _series(series: Any, part: p.Chart, look: p.ThemeLook, n: int) -> None:
    def color(at: int) -> Any:
        return rgb(look.chart[at % len(look.chart)])

    if part.type == "pie":
        for at in range(len(part.categories)):
            fill = series.points[at].format.fill
            fill.solid()
            fill.fore_color.rgb = color(at)
    elif part.type == "bar":
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = color(n)
    else:
        series.smooth = False
        series.format.line.color.rgb, series.format.line.width = color(n), Pt(3)
        series.marker.style, series.marker.size = XL_MARKER_STYLE.CIRCLE, 8
        series.marker.format.fill.solid()
        series.marker.format.fill.fore_color.rgb = color(n)
        series.marker.format.line.color.rgb = rgb("FFFFFF")
