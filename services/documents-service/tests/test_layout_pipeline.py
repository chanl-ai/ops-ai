"""The layout-first extraction pipeline, one test per failure mode, on hand-built pages with a fake vision model and a
fake language model (no Docling, no network). Every word has an id and a page position; a value is only ever built from
word ids, so each failure below is a value that names no word, the wrong word, or a word it may not use."""

from __future__ import annotations

from typing import Any

from ops_documents.layout import checks, mapping, pipeline, regions, tables
from ops_documents.layout.words import Box, Page, Region, Table, Word

FLOOR = 0.6


def word(wid: str, text: str, *, x: float = 0, y: float = 0, page: int = 1, **kw: Any) -> Word:
    return Word(id=wid, page=page, text=text, box=Box(x, y, x + 10, y + 5), **kw)


def statement(rows: list[tuple[str, str, str]], total: tuple[str, str], header: tuple[str, str] = ("2026", "2025")):
    """A two-column table with a Total row; each cell is one word."""
    words = [word("h0", header[0]), word("h1", header[1])]
    grid: list[list[list[str]]] = [[[], ["h0"], ["h1"]]]
    for i, (label, a, b) in enumerate([*rows, ("Total", *total)]):
        ids = [f"l{i}", f"a{i}", f"b{i}"]
        words += [word(ids[0], label), word(ids[1], a), word(ids[2], b)]
        grid.append([[ids[0]], [ids[1]] if a else [], [ids[2]] if b else []])
    return Page(number=1, words=words, tables=[Table(id="t1", page=1, grid=grid)], regions=[])


class FakeLanguage:
    """Maps each field to the word ids it was told to; records what it was offered."""

    def __init__(self, answers: dict[str, list[str]]) -> None:
        self.answers, self.offered = answers, list[list[str]]()

    def map(self, definitions: list[dict[str, Any]], words: list[dict[str, Any]]) -> dict[str, list[str]]:
        self.offered.append([w["id"] for w in words])
        return {d["field"]: self.answers.get(d["field"], []) for d in definitions}


class FakeVision:
    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.answers, self.asked = answers, list[str]()

    def look(self, region: Region, page: Page) -> dict[str, Any]:
        self.asked.append(region.id)
        return self.answers[region.id]


def field(name: str, typ: str = "text", **kw: Any) -> dict[str, Any]:
    return {"field": name, "type": typ, **kw}


# 1. A dropped row: its column no longer sums to the total, so every cell of that column goes to review.
def test_a_dropped_row_fails_its_column_sum() -> None:
    page = statement([("Fruit", "100", "90"), ("Tours", "", "10")], ("150", "100"))
    problems = checks.column_sums(page)
    assert [p["check"] for p in problems] == ["sum:t1:2026"], problems
    assert "Tours" in problems[0]["why"]


# 1b. Two statements read as one table are split at their section titles, but a row that lost all its values is
#     still a row: it stays in its statement and fails the column sum, never cut out as a title.
def test_a_row_that_lost_its_values_fails_its_sum_and_is_not_a_section_title() -> None:
    rows = [["Revenue by segment"], ["Line", "2026", "2025"], ["Rooms", "100", "90"], ["Tours", "", ""],
            ["Total", "150", "140"], ["Operating expenses"], ["Line", "2026", "2025"], ["Staff", "30", "20"],
            ["Total", "30", "20"]]  # fmt: skip
    words, grid = list[Word](), list[list[list[str]]]()
    for r, row in enumerate(rows):
        grid.append([])
        for c in range(3):
            text = row[c] if c < len(row) else ""
            if text:
                words.append(word(f"r{r}c{c}", text))
            grid[-1].append([f"r{r}c{c}"] if text else [])
    page = Page(number=1, words=words, tables=[Table(id="t1", page=1, grid=grid)], regions=[])
    read = pipeline.run([page], [], FakeVision({}), FakeLanguage({}), floor=FLOOR)
    found = {p["check"]: p["why"] for p in read.problems}
    assert len(page.tables) == 2, [t.id for t in page.tables]
    assert {"sum:t1.0:2026", "sum:t1.0:2025"} <= set(found), found
    assert "Tours" in found["sum:t1.0:2026"]
    assert not any(k.startswith("sum:t1.1") for k in found), found


# 2. A dropped column: a cell under no header is never given a column, and the table says so.
def test_a_cell_with_no_header_is_flagged_not_guessed() -> None:
    page = statement([("Fruit", "100", "90")], ("100", "90"), header=("2026", ""))
    page.words[:] = [w for w in page.words if w.id != "h1"]
    page.tables[0].grid[0][2] = []
    found = tables.cells(page.tables[0], page)
    assert {c.column for c in found if c.text == "90"} == {None}
    assert any(p["check"] == "header:t1" for p in checks.column_sums(page))


# 3. A cell is tied to the header of its own column, never to the next one over.
def test_cells_tie_to_their_row_label_and_column_header() -> None:
    page = statement([("Fruit", "100", "90"), ("Tours", "50", "10")], ("150", "100"))
    found = {(c.row_label, c.column): c.text for c in tables.cells(page.tables[0], page)}
    assert found[("Tours", "2026")] == "50" and found[("Tours", "2025")] == "10"
    assert found[("Total", "2025")] == "100"


# 4. A chart: only its flagged region goes to the vision model; a series whose name is not printed on the page
#    (unnamed, or made up) is rejected, and a series whose legend colour does not match the colour its values were
#    read from (two printed names swapped) is flagged, never kept as data.
def test_a_chart_needs_named_unswapped_series_and_only_its_region_is_seen() -> None:
    legend = [word("g1", "Car", colour="#1f77b4"), word("g2", "Transit", colour="#ff7f0e")]
    page = Page(number=1, words=legend, tables=[],
                regions=[Region(id="r1", page=1, kind="chart", box=Box(0, 0, 100, 100))])  # fmt: skip
    vision = FakeVision({"r1": {"columns": ["2025", "2026"], "series": [
        {"name": "Car", "colour": "#1f77b4", "values": [50, 52]},
        {"name": "Transit", "colour": "#1f77b4", "values": [30, 28]},
        {"name": "", "colour": "#2ca02c", "values": [9, 9]},
        {"name": "Bicycle", "colour": "#d62728", "values": [20, 20]},
    ]}})  # fmt: skip
    problems = regions.read(page, vision)
    assert vision.asked == ["r1"]
    chart = page.tables[-1]
    assert [c.row_label for c in tables.cells(chart, page) if c.column == "2025"] == ["Car"]
    assert sorted(p["check"] for p in problems) == ["series_swapped:r1", "series_unnamed:r1", "series_unnamed:r1"]


# 5. Struck text is never a current value.
def test_struck_words_are_never_read_as_current() -> None:
    page = Page(number=1, words=[word("w1", "DENYING"), word("w2", "GRANTING")], tables=[],
                regions=[Region(id="r1", page=1, kind="struck", box=Box(0, 0, 10, 5))])  # fmt: skip
    regions.read(page, FakeVision({"r1": {"struck": ["w1"]}}))
    lm = FakeLanguage({"ruling": ["w1"], "ruling_now": ["w2"], "struck_out": ["w1"]})
    defs = [field("ruling"), field("ruling_now"), field("struck_out", readsStruck=True)]
    got = mapping.extract([page], defs, lm, floor=FLOOR)
    assert got["ruling"]["rejected"] == "struck" and got["ruling"]["value"] is None
    assert got["ruling_now"]["value"] == "GRANTING" and got["ruling_now"]["sources"] == ["w2"]
    assert got["struck_out"]["value"] == "DENYING", "a field that names struck text may cite it"


# 6. A handwritten value is always marked for review, however sure the model is.
def test_a_handwritten_value_goes_to_review() -> None:
    page = Page(number=1, words=[word("w1", "ZZ-CV-1")], tables=[],
                regions=[Region(id="r1", page=1, kind="handwriting", box=Box(0, 0, 10, 5))])  # fmt: skip
    regions.read(page, FakeVision({"r1": {"text": "ZZ-CV-2", "confidence": 0.99}}))
    hand = next(w for w in page.words if w.handwritten)
    got = mapping.extract([page], [field("case_number")], FakeLanguage({"case_number": [hand.id]}), floor=FLOOR)
    assert got["case_number"]["value"] == "ZZ-CV-2" and got["case_number"]["needsReview"] is True


# 7. A value must cite words on the page: none, or an id the page does not hold, is rejected, never invented.
def test_a_value_without_a_source_word_is_rejected() -> None:
    page = Page(number=1, words=[word("w1", "Acme")], tables=[], regions=[])
    lm = FakeLanguage({"vendor": ["w9"], "total": []})
    got = mapping.extract([page], [field("vendor"), field("total", "number")], lm, floor=FLOOR)
    assert got["vendor"]["rejected"] == "no_source" and got["vendor"]["value"] is None
    assert got["total"]["value"] is None and "rejected" not in got["total"]
    assert got["total"]["sources"] == []


# 8. A datasheet value keeps its row's unit: a value read without it, or with another, is flagged.
def test_a_value_that_loses_its_row_unit_is_flagged() -> None:
    words = [word("w1", "27"), word("w2", "µA"), word("w3", "mA"), word("w4", "uA")]
    page = Page(number=1, words=words, tables=[], regions=[])
    defs = [field("iq", unit="µA"), field("ishdn", unit="µA"), field("ilim", unit="µA")]
    lm = FakeLanguage({"iq": ["w1"], "ishdn": ["w1", "w3"], "ilim": ["w1", "w4"]})
    got = mapping.extract([page], defs, lm, floor=FLOOR)
    flagged = checks.units(got, defs)
    assert flagged == ["iq", "ishdn"] and got["iq"]["needsReview"] and got["ishdn"]["needsReview"]
    assert not got["ilim"].get("needsReview"), "OCR's u for µ is the same unit"


# 9. A date that is not a real date is rejected.
def test_an_impossible_date_is_rejected() -> None:
    page = Page(number=1, words=[word("w1", "41/18/2026"), word("w2", "01/31/2026")], tables=[], regions=[])
    defs = [field("period_end", "date"), field("period_start", "date")]
    got = mapping.extract([page], defs, FakeLanguage({"period_end": ["w1"], "period_start": ["w2"]}), floor=FLOOR)
    checks.dates(got, defs)
    assert got["period_end"]["rejected"] == "date" and got["period_start"].get("rejected") is None


# 10. A page that could not be read offers no words, so nothing on it is invented; every field is unread.
def test_an_unreadable_page_is_unread_not_invented() -> None:
    page = Page(number=1, words=[], tables=[], regions=[], readable=False)
    lm = FakeLanguage({"vendor": ["w1"]})
    got = mapping.extract([page], [field("vendor")], lm, floor=FLOOR)
    assert lm.offered == [] and got["vendor"] == {"value": None, "sources": [], "unread": True}
