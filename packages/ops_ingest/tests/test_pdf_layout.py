# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A PDF's layout across and within pages: a table that runs on to the next page, prose set in columns, and a line
printed at the top of every page. The fixture files are made by `tests/fixtures/build_fixtures.py`."""

from __future__ import annotations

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
