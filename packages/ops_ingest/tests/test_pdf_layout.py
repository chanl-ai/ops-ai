# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A PDF's layout across and within pages: a table that runs on to the next page, prose set in columns, and a line
printed at the top of every page. The fixture files are made by `tests/fixtures/build_fixtures.py`."""

from __future__ import annotations

import io

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_ingest.reading import ReadingSettings, read, to_parsed_document
from tests.conftest import fixture_bytes

OFF = ReadingSettings(ocr="off")

TARIFF_HEADINGS = ["Lane", "Weight band", "Fee"]
TARIFF_PAGE_ONE = [
    ["Leeds to Rotterdam", "Up to 100 kg", "EUR 84"],
    ["Leeds to Rotterdam", "101 to 500 kg", "EUR 212"],
    ["Leeds to Antwerp", "Up to 100 kg", "EUR 91"],
    ["Leeds to Antwerp", "101 to 500 kg", "EUR 230"],
]
TARIFF_PAGE_TWO = [
    ["Hull to Hamburg", "Up to 100 kg", "EUR 118"],
    ["Hull to Hamburg", "101 to 500 kg", "EUR 305"],
    ["Hull to Gdansk", "Up to 100 kg", "EUR 142"],
]


def test_a_pdf_table_continued_on_the_next_page_keeps_its_headings() -> None:
    reading = read(fixture_bytes("tariff_continued.pdf"), filename="tariff_continued.pdf", settings=OFF)
    tables = to_parsed_document(reading).tables
    first = [t for t in tables if t.page == 1]
    continued = [t for t in tables if t.page == 2]
    assert [row for t in first for row in t.rows] == TARIFF_PAGE_ONE
    # Page two starts with a fee row, not the heading row: read on its own, "Hull to Hamburg" names the lane column.
    assert continued and all(t.headers == TARIFF_HEADINGS for t in continued)
    assert [row for t in continued for row in t.rows] == TARIFF_PAGE_TWO


# Columns of prose and running headers.

# The fixture's two columns as drawn: the left one ends with LEFT_ENDS, the right one starts with RIGHT_STARTS, and
# their first lines sit side by side on one baseline.
LEFT_FIRST_LINE = "Review every adult with asthma at least once a year,"
RIGHT_FIRST_LINE = "Step treatment down only after three months of"
LEFT_ENDS = "Step treatment up when a reliever is needed on three or more days a week."
RIGHT_STARTS = "Step treatment down only after three months of stable control, one change at a time."
RUNNING_HEADER = "Northgate Freight tariff 2026"


def test_a_two_column_pdf_page_reads_down_each_column() -> None:
    reading = read(fixture_bytes("two_column.pdf"), filename="two_column.pdf", settings=OFF)
    lines = reading.pages[0].text.splitlines()
    # Guards the fixture: the first lines of both columns were read, whichever order they come in.
    assert LEFT_FIRST_LINE in lines and RIGHT_FIRST_LINE in lines
    assert lines[lines.index(LEFT_FIRST_LINE) + 1] != RIGHT_FIRST_LINE
    assert f"{LEFT_ENDS} {RIGHT_STARTS}" in " ".join(lines)


def test_a_line_repeated_at_the_top_of_every_pdf_page_is_marked_furniture() -> None:
    reading = read(fixture_bytes("running_header.pdf"), filename="running_header.pdf", settings=OFF)
    assert len(reading.pages) == 4
    for page in reading.pages:
        headers = [b for b in page.blocks if b.text == RUNNING_HEADER]
        assert headers and all(b.furniture for b in headers), f"page {page.number}"
        body = [b for b in page.blocks if b.kind == "paragraph" and not b.furniture]
        assert not any(RUNNING_HEADER in b.text for b in body), f"page {page.number}"


def _sectioned_policy() -> bytes:
    """Four pages of a lease handbook, each opening with its numbered section heading and the same standing sentence
    in the body, well below the top margin; only "Page n" at the foot is printed in the margin."""
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=LETTER)
    _, height = LETTER
    rules = [
        "Rent is due on the first.",
        "Deposits are held in trust.",
        "Repairs are logged online.",
        "Notice is 60 days.",
    ]
    for number, rule in enumerate(rules, start=1):
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawString(72, height - 100, f"Section {number}. Tenant handbook")
        canvas.setFont("Helvetica", 10)
        canvas.drawString(72, height - 130, "Keep this handbook with your lease and read each section before you sign.")
        canvas.drawString(72, height - 160, rule)
        canvas.drawString(72, 30, f"Page {number}")
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def test_a_heading_and_a_sentence_that_open_every_pdf_page_stay_body_text() -> None:
    reading = read(_sectioned_policy(), filename="tenant-handbook.pdf", settings=OFF)
    for page in reading.pages:
        marked = [b.text for b in page.blocks if b.furniture]
        # Only the line in the bottom margin is furniture: a heading or a sentence repeated in the body is content.
        assert marked == [f"Page {page.number}"], f"page {page.number}: {marked}"
    sections = [s.heading_path[-1] for s in to_parsed_document(reading).sections if s.heading_path]
    assert sections == [f"Section {n}. Tenant handbook" for n in range(1, 5)], sections
