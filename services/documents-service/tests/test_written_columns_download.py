# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The Word file of a document with columns. By failure mode: a part in a column is left out, lands outside its
column, or a chart or picture keeps the whole page's width; a table after the columns joins them."""

from __future__ import annotations

import base64
import io
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Emu, Pt

from ops_contracts import pieces as p
from ops_documents import word
from tests.test_written_cover_download import _made  # pyright: ignore[reportPrivateUsage]

# One white pixel.
DOT = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")
CHART: dict[str, Any] = {
    "id": "pc_c",
    "kind": "chart",
    "type": "bar",
    "categories": ["Q1", "Q2"],
    "series": [{"name": "Sales", "values": [1, 2]}],
    "title": "Sales",
}
TABLE: dict[str, Any] = {"id": "pc_t", "kind": "table", "columns": ["A"], "rows": [["1"]]}


def _columns(*cols: list[dict[str, Any]], widths: list[int]) -> list[dict[str, Any]]:
    block: dict[str, Any] = {"id": "pc_k", "kind": "columns", "attrs": {"widths": widths}}
    held = [{**part, "parent": "pc_k", "column": n} for n, col in enumerate(cols) for part in col]
    return [block, *held]


def _text(words: str) -> dict[str, Any]:
    return {"id": f"pc_{words}", "kind": "text", "text": words}


def _cells(document: Any) -> list[Any]:
    (row,) = document.tables[0].rows
    return list(row.cells)


def test_each_part_is_drawn_in_its_column_at_the_columns_width() -> None:
    left = [{"id": "pc_h", "kind": "heading", "level": 2, "text": "Left"}, CHART]
    right = [_text("one"), {"id": "pc_l", "kind": "list", "ordered": False, "items": ["two"]}]
    made = _made(_columns(left, right, widths=[60, 40]))

    first, between, second = _cells(made)
    assert [p.text for p in first.paragraphs if p.text] == ["Left", "Sales"]
    assert [p.text for p in second.paragraphs if p.text] == ["one", "two"]
    assert not between.text
    # The columns start level: a heading at the top of one takes no room of its own above it.
    assert first.paragraphs[0].paragraph_format.space_before == 0
    assert second.paragraphs[0].paragraph_format.space_before == 0
    assert [p.style.name for p in second.paragraphs if p.text] == ["Normal", "List Bullet"]
    assert made.tables[0].rows[0]._tr.find(f"{qn('w:trPr')}/{qn('w:cantSplit')}") is not None

    (chart,) = list(first._tc.iter(qn("wp:extent")))
    wide, high = Emu(int(chart.get("cx"))), Emu(int(chart.get("cy")))
    assert wide <= first.width
    assert abs(high / wide - 0.66) < 0.01


def test_a_table_after_columns_stays_a_table_of_its_own() -> None:
    made = _made([*_columns([_text("a")], [_text("b")], [], widths=[34, 33, 33]), TABLE])
    assert len(made.tables) == 2
    body = made.element.body
    tags = [child.tag for child in body]
    at = tags.index(qn("w:tbl"))
    assert tags[at + 1 : at + 3] == [qn("w:p"), qn("w:tbl")]
    assert len(_cells(made)) == 5


def test_only_a_row_taller_than_the_page_may_split() -> None:
    long = [_text(f"{n} " + "word " * 70) for n in range(10)]
    for parts, kept in ((long, False), (long[:2], True)):
        row = _made(_columns(parts, [_text("b")], widths=[50, 50])).tables[0].rows[0]
        assert (row._tr.find(f"{qn('w:trPr')}/{qn('w:cantSplit')}") is not None) is kept


def test_columns_under_a_heading_get_the_air_a_heading_would() -> None:
    above = {"id": "pc_above", "kind": "heading", "level": 1, "text": "Above"}
    inner = {"id": "pc_h", "kind": "heading", "level": 2, "text": "Left"}
    cases = (
        ([above], [inner], Pt(10)),
        ([above], [CHART], Pt(10)),
        ([above], [_text("plain")], 0),
        ([_text("before")], [inner], 0),
    )
    for before, left, air in cases:
        made = _made([*before, *_columns(left, [_text("b")], widths=[50, 50])])
        first, _, second = _cells(made)
        tops = [cell.paragraphs[0].paragraph_format.space_before for cell in (first, second)]
        assert tops == [air, air], (before, left)


def test_small_pictures_do_not_count_as_wide_as_their_column() -> None:
    images = [{"id": f"pc_{n}", "kind": "image", "fileId": "fil_dot", "alt": "dot"} for n in range(10)]
    pieces = p.PIECES.validate_python(_columns(images, [_text("b")], widths=[50, 50]))
    drawn = word.Drawn("Offer", 1, pieces, p.PageSettings(), {"fil_dot": DOT})
    row = Document(io.BytesIO(word.build(drawn))).tables[0].rows[0]
    assert row._tr.find(f"{qn('w:trPr')}/{qn('w:cantSplit')}") is not None  # pyright: ignore[reportPrivateUsage]
