"""A printed guide added as a PDF keeps its prose. Its body lines are short and wrap across pages, a smaller footnote
sits on every page and a table holds figures; the reader must measure the body size over every line, or it takes the
footnote's size for the body, reads each body line as a heading, and the split keeps only the cover and the tables.
The PDF is read by the one reader in this process (readings_fake.LocalReadings), as documents-service reads it."""

from __future__ import annotations

import io

import httpx
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

from .conftest import sync_run
from .test_bases_and_sources import data
from .test_readings import base_with

COVER = ParagraphStyle("cover", fontName="Helvetica-Bold", fontSize=30, leading=35)
SECTION = ParagraphStyle("section", fontName="Helvetica-Bold", fontSize=16, leading=20, spaceAfter=12)
BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=10.5, leading=13, spaceAfter=9)
NOTE = ParagraphStyle("note", fontName="Helvetica", fontSize=9, leading=11, spaceBefore=12)
FOOTNOTE = "Fictional demo content for a wealth advisory firm. Not advice; for staff use only, reviewed each quarter."

#: Printed lines end at each `<br/>`, so a numbered item's last line is one or two words, as in the printed guide.
CHECKLIST = [
    "1. Check the risk profile is less than 12 months old. If it is older, refreshing it comes first on the"
    "<br/>agenda.",
    "2. Review holdings against the target mix and note any drift over 5 points.",
    "3. Read the last meeting notes and any open service cases, so nothing the client raised is<br/>forgotten.",
    "4. Prepare a one-page brief: the client in one line, holdings and drift, open items, and two or"
    "<br/>three talking points.",
]
SAVINGS = "For a goal 5 to 15 years away, use a dedicated education savings account with an<br/>age mix."


def guide_pdf() -> bytes:
    """A cover title over two lines, then one numbered section a page: short wrapped body lines, a footnote, a table."""
    story: list[Flowable] = [
        Paragraph("House View and<br/>Advisory Guide", COVER),
        Paragraph(FOOTNOTE, NOTE),
        PageBreak(),
        Paragraph("1. Target mix by risk profile", SECTION),
        Paragraph("Targets apply to the whole household portfolio unless the client<br/>says otherwise.", BODY),
        Table(
            [["Profile", "Cash", "Equity", "Bonds"], ["Balanced", "5%", "50%", "45%"], ["Growth", "3%", "75%", "22%"]],
            style=TableStyle([("GRID", (0, 0), (-1, -1), 0.5, "black")]),
        ),
        Paragraph(FOOTNOTE, NOTE),
        PageBreak(),
        Paragraph("2. Before every client meeting", SECTION),
        *(Paragraph(line, BODY) for line in CHECKLIST),
        Paragraph(FOOTNOTE, NOTE),
        PageBreak(),
        Paragraph("3. Education savings", SECTION),
        Paragraph(SAVINGS, BODY),
        Paragraph(FOOTNOTE, NOTE),
    ]
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, title="House View").build(story)
    return out.getvalue()


@pytest.mark.usefixtures("sections_apart")
async def test_a_pdf_guides_prose_is_kept_under_its_numbered_sections(client: httpx.AsyncClient) -> None:
    src, _ = await base_with(client, ("house-view.pdf", guide_pdf()))
    await sync_run(client, src["id"])
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    chunks = data(await client.get(f"/v1/items/{item['id']}"))["detail"]["chunks"]
    kept = {c["location"]: c["text"] for c in chunks}
    meeting = next((text for loc, text in kept.items() if "Before every client meeting" in loc), "")
    assert "Review holdings against the target mix" in meeting and "three talking points" in meeting, kept
    assert any("education savings account" in text for text in kept.values()), kept
    assert any("House View and Advisory Guide" in loc for loc in kept), kept
