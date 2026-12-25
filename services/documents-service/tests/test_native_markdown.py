# python-pptx ships partial stubs: placeholders, chart data and shape text are typed as their base classes, so the
# deck built below reads as unknown or wrong types though it runs as documented.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportArgumentType=false
"""Native files as the Markdown an extraction reads (ops_documents.markdown.native), by failure mode: a slide's table
or chart is left out of a deck's Markdown, its notes land under another slide, or a slide holding only a picture
vanishes so the slides after it are numbered wrongly."""

from __future__ import annotations

import io

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from ops_documents.markdown import native

DECK_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
VOLUMES = [["Quarter", "Outpatient visits"], ["Q1", "4,180"], ["Q2", "4,905"]]
NOTES = "Explain the March clinic closure before the totals"


def _deck() -> bytes:
    prs = Presentation()
    first = prs.slides.add_slide(prs.slide_layouts[1])
    first.shapes.title.text = "Outpatient services review"
    first.placeholders[1].text = "Waiting times fell in both quarters"

    second = prs.slides.add_slide(prs.slide_layouts[5])
    second.shapes.title.text = "Visits by quarter"
    table = second.shapes.add_table(3, 2, Inches(0.5), Inches(1.5), Inches(4), Inches(1.5)).table
    for r, row in enumerate(VOLUMES):
        for c, text in enumerate(row):
            table.cell(r, c).text = text
    data = CategoryChartData()
    data.categories = ["Q1", "Q2"]
    data.add_series("Booked", (4400, 5120))
    data.add_series("Attended", (4180, 4905))
    second.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5), Inches(1.5), Inches(4.5), Inches(4), data)
    second.notes_slide.notes_text_frame.text = NOTES

    picture = io.BytesIO()
    Image.new("RGB", (40, 40), "teal").save(picture, format="PNG")
    picture.seek(0)
    third = prs.slides.add_slide(prs.slide_layouts[6])
    third.shapes.add_picture(picture, Inches(1), Inches(1))

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def test_a_decks_table_chart_and_notes_reach_the_readers() -> None:
    units = native(_deck(), "deck.pptx", DECK_MIME, timeout_s=30)

    assert units is not None and list(units) == [1], units
    markdown = units[1]
    start, end = "<!-- region: slide 2 -->", "<!-- region: slide 3 -->"
    assert start in markdown and end in markdown, markdown
    second = markdown[markdown.index(start) : markdown.index(end)]
    wanted = [cell for row in VOLUMES for cell in row] + ["Booked", "Attended", "5120", NOTES]
    missing = [text for text in wanted if text not in second]
    assert not missing, (missing, second)
