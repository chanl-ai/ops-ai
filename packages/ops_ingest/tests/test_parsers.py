# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
from __future__ import annotations

import sys

import pytest

from ops_ingest.models import Paragraph, ParsingSettings
from ops_ingest.parsers import MAX_FILE_BYTES, OcrUnavailableError, TooLargeError, parse
from tests.conftest import fixture_bytes


def test_ocr_requested_but_missing_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pytesseract", None)
    with pytest.raises(OcrUnavailableError):
        parse(fixture_bytes("scanned.pdf"), filename="scanned.pdf", parsing=ParsingSettings(ocr=True))


def test_pdf_table_keeps_headers_and_caption() -> None:
    doc = parse(fixture_bytes("policy.pdf"), filename="policy.pdf")
    [table] = doc.tables
    assert table.headers == ["Card", "Annual fee", "Foreign transaction fee"]
    assert table.rows[1] == ["Gold", "$95", "2%"]
    assert table.caption == "Table 1 Annual fees by card"


def test_pdf_table_cells_not_repeated_as_prose() -> None:
    doc = parse(fixture_bytes("policy.pdf"), filename="policy.pdf")
    prose = " ".join(b.text for s in doc.sections for b in s.blocks if isinstance(b, Paragraph))
    assert "Platinum" not in prose
    assert "Foreign transaction fee" not in prose


def test_pdf_sections_carry_page_numbers() -> None:
    doc = parse(fixture_bytes("policy.pdf"), filename="policy.pdf")
    pages = {s.heading_path[-1]: s.page for s in doc.sections if s.blocks}
    assert pages == {"1 Annual fees": 1, "2 Late payment": 2}
    assert doc.source.page_count == 2


def test_docx_heading_path_and_table_placement() -> None:
    doc = parse(fixture_bytes("procedures.docx"), filename="procedures.docx")
    by_path = {tuple(s.heading_path): s for s in doc.sections}
    ack = by_path[("1 Receiving a complaint", "1.1 Acknowledgement")]
    assert [t.headers for t in ack.tables] == [["Channel", "Acknowledge within"]]
    assert ("2 Escalation",) in by_path
    assert doc.title == "Complaint Handling Procedure"


def test_xlsx_headers_and_cell_values() -> None:
    doc = parse(fixture_bytes("fees.xlsx"), filename="fees.xlsx")
    [table] = doc.tables
    assert table.headers == ["Product", "Balance band", "Monthly fee", "Internal note"]
    assert table.rows[0] == ["Everyday Account", "<= $250,000", "5", "legacy pricing"]
    assert table.rows[3][2] == "2.5"
    assert table.sheet == "Fees"


def test_html_clean_removes_page_furniture() -> None:
    doc = parse(fixture_bytes("help.html"), filename="help.html", clean=True)
    text = doc.plain_text()
    for furniture in ("Accounts", "cookies", "Travel insurance", "All rights reserved", "analytics", "Share on"):
        assert furniture not in text
    assert "freeze the card in the app" in text
    assert doc.removed_chars > 0


def test_html_clean_keeps_content_with_lookalike_classes() -> None:
    doc = parse(fixture_bytes("help.html"), filename="help.html", clean=True)
    assert "Report a lost card straight away" in doc.plain_text()


def test_oversized_file_is_refused() -> None:
    with pytest.raises(TooLargeError) as err:
        parse(b"x" * (MAX_FILE_BYTES + 1), filename="big.txt")
    assert err.value.code == "too_large"


MERGED_CELLS = b"""<html><body><main><h1>Membership fees</h1><table>
<tr><th>Region</th><th>Plan</th><th>Monthly fee</th></tr>
<tr><td rowspan="2">North</td><td>Basic</td><td>12 dollars</td></tr>
<tr><td>Plus</td><td>19 dollars</td></tr>
<tr><td colspan="2">Students, any region</td><td>5 dollars</td></tr>
</table></main></body></html>"""


def test_html_merged_cells_leave_every_value_under_its_own_column() -> None:
    """A cell merged down or across is one cell in the page's markup, so the row after it has fewer: read as they
    come, its values moved left and a fee was indexed as a plan."""
    [table] = parse(MERGED_CELLS, filename="fees.html", clean=False).tables
    assert table.headers == ["Region", "Plan", "Monthly fee"]
    assert [len(r) for r in table.rows] == [3, 3, 3], table.rows
    assert [r[2] for r in table.rows] == ["12 dollars", "19 dollars", "5 dollars"], table.rows
    assert table.rows[1][1] == "Plus" and table.rows[1][0] in ("North", ""), table.rows


# Append to packages/ops_ingest/tests/test_parsers.py. No new imports.


LAYOUT_TABLE = b"""<html><body><main><h1>Delivery</h1>
<table width="100%"><tr>
<td><p>Orders placed before 2 pm leave the warehouse the same day.</p>
<table>
<tr><th>Zone</th><th>Delivery time</th></tr>
<tr><td>City</td><td>1 working day</td></tr>
<tr><td>Mainland</td><td>3 working days</td></tr>
<tr><td>Islands</td><td>6 working days</td></tr>
</table></td>
<td><p>Returns are collected free of charge within 30 days.</p></td>
</tr></table>
</main></body></html>"""


def test_html_table_inside_a_layout_table_is_read_once_with_only_its_own_rows() -> None:
    """A page laid out with a table holds its real tables in that table's cells: the inner rows were read as rows of
    the outer table, so the delivery times were indexed under a header made of the whole page's text."""
    doc = parse(LAYOUT_TABLE, filename="delivery.html", clean=False)
    assert [t.headers for t in doc.tables] == [["Zone", "Delivery time"]], doc.tables
    [table] = doc.tables
    assert table.rows == [["City", "1 working day"], ["Mainland", "3 working days"], ["Islands", "6 working days"]]
    text = doc.plain_text()
    for once in ("leave the warehouse the same day", "free of charge within 30 days", "3 working days"):
        assert text.count(once) == 1, (once, text)
