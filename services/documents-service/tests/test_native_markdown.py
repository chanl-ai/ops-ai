# python-pptx ships partial stubs: placeholders, chart data and shape text are typed as their base classes, so the
# deck built below reads as unknown or wrong types though it runs as documented.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportArgumentType=false
"""Native files as the Markdown an extraction reads (ops_documents.markdown.native), by failure mode: a slide's table
or chart is left out of a deck's Markdown, its notes land under another slide, or a slide holding only a picture
vanishes so the slides after it are numbered wrongly; an email loses its headers, its body or an attachment's rows, or
an attached RTF or OpenDocument file, which the converter reads on its own, is left unread inside an email; an
OpenDocument table loses its header row, or has it under an empty one."""

from __future__ import annotations

import io
from email.message import EmailMessage
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from ops_documents.markdown import mail, native

from .test_readings import pandoc_file
from .test_vision_reader import need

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


SLOTS_CSV = b"Dock,Window,Carrier\nD4,06:00-08:00,Harbour Line\nD7,09:30-11:00,Ridgeway Haulage\n"
COVER_RTF = rb"{\rtf1\ansi Hello rate 4.5}"


def _email() -> EmailMessage:
    message = EmailMessage()
    message["From"] = "Dispatch <dispatch@northgate-freight.example>"
    message["To"] = "receiving@alder-foods.example"
    message["Date"] = "Mon, 03 Aug 2026 07:45:00 +0000"
    message["Subject"] = "Delivery slots for week 32"
    message.set_content("Trailers arriving outside their window wait at gate 2.\n")
    return message


def test_an_emails_headers_body_and_attachment_rows_reach_the_readers() -> None:
    message = _email()
    message.add_attachment(SLOTS_CSV, maintype="text", subtype="csv", filename="slots.csv")

    markdown = mail(message.as_bytes())

    start = "<!-- region: attachment slots.csv -->"
    assert start in markdown, markdown
    letter, attached = markdown[: markdown.index(start)], markdown[markdown.index(start) :]
    wanted = [
        "From: Dispatch <dispatch@northgate-freight.example>",
        "Date: Mon, 03 Aug 2026 07:45:00 +0000",
        "Subject: Delivery slots for week 32",
        "Trailers arriving outside their window wait at gate 2.",
    ]
    assert not [line for line in wanted if line not in letter.splitlines()], letter
    assert "| Dock | Window | Carrier |" in attached and "| D7 | 09:30-11:00 | Ridgeway Haulage |" in attached, attached


def test_an_rtf_file_attached_to_an_email_is_read_and_not_left_out() -> None:
    need("pandoc")
    message = _email()
    message.add_attachment(COVER_RTF, maintype="application", subtype="rtf", filename="cover.rtf")

    markdown = mail(message.as_bytes())

    assert "cover.rtf" in markdown, markdown
    assert "Hello rate 4.5" in markdown and "not read" not in markdown, markdown


def test_an_email_without_a_subject_is_given_no_subject_line() -> None:
    message = EmailMessage()
    message["From"] = "Yard office <yard@northgate-freight.example>"
    message.set_content("Gate 2 reopens on Monday.\n")

    markdown = mail(message.as_bytes())

    assert "Gate 2 reopens on Monday." in markdown
    assert not [line for line in markdown.splitlines() if line.startswith("Subject:")], markdown


def test_an_opendocument_table_keeps_its_header_row(tmp_path: Path) -> None:
    rows = "<tr><td>Session</td><td>1</td></tr><tr><td></td><td>30</td></tr>"
    page = f"<p>Kept for:</p><table><tr><th>Kind</th><th>Days</th></tr>{rows}</table>"
    data = pandoc_file(tmp_path, "odt", page)
    units = native(data, "policy.odt", "application/vnd.oasis.opendocument.text", timeout_s=30)
    assert units is not None
    table = [line.replace(" ", "") for line in units[1].splitlines() if line.startswith("|")]
    assert [table[0], *table[2:]] == ["|Kind|Days|", "|Session|1|", "||30|"], units[1]
    assert set(table[1]) == {"|", "-"}, units[1]
