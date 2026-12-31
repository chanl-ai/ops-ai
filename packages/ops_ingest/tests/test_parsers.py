# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
from __future__ import annotations

import re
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


RETURNS_STEPS = b"""<html><body><main><h1>Returning an item</h1>
<ol>
<li>Request a returns label from your account page.</li>
<li>Pack the item with:
  <ul><li>the original box</li><li>the printed returns label</li></ul>
</li>
<li>Hand the parcel to the courier within 14 days.</li>
</ol></main></body></html>"""

LIST_WITH_TABLE = b"""<html><body><main><h1>Delivery charges</h1>
<ul>
<li>Standard delivery is charged by zone:
  <table>
  <tr><th>Zone</th><th>Charge</th></tr>
  <tr><td>City</td><td>4 euros</td></tr>
  <tr><td>Islands</td><td>11 euros</td></tr>
  </table>
</li>
<li>Orders over 80 euros are delivered free.</li>
</ul></main></body></html>"""


def test_html_numbered_steps_keep_their_numbers_and_sub_items_stay_on_their_own_lines() -> None:
    """A numbered procedure came back as plain paragraphs: the step numbers were gone and a step's sub-items were
    joined into its sentence, so "step 2" could not be found and the list read as one run of words."""
    doc = parse(RETURNS_STEPS, filename="returns.html", clean=False)
    lines = [line.strip() for line in doc.plain_text().splitlines() if line.strip()]
    steps = [line for line in lines if re.match(r"\d+\.\s", line)]
    assert [line.split(".")[0] for line in steps] == ["1", "2", "3"], lines
    assert "Request a returns label" in steps[0] and "Hand the parcel to the courier" in steps[2], lines
    assert "Pack the item with" in steps[1] and "original box" not in steps[1], lines
    bullets = [re.sub(r"^[-*\u2022]\s+", "", line) for line in lines if re.match(r"[-*\u2022]\s", line)]
    assert bullets == ["the original box", "the printed returns label"], lines


def test_html_table_inside_a_list_item_is_read_as_a_table() -> None:
    """A table placed in a list item was flattened into the item's sentence, so its cells could not be looked up by
    column and the charges ran together."""
    doc = parse(LIST_WITH_TABLE, filename="charges.html", clean=False)
    assert [t.headers for t in doc.tables] == [["Zone", "Charge"]], doc.plain_text()
    assert doc.tables[0].rows == [["City", "4 euros"], ["Islands", "11 euros"]]
    text = doc.plain_text()
    assert "Standard delivery is charged by zone" in text and "Orders over 80 euros are delivered free." in text, text
    assert text.count("11 euros") == 1, text


RUNBOOK = b"""Refund policy
=============

Before refunding, check:

- the order number
- the payment method
- the date of delivery

Exceptions
----------

Gift cards are never refunded.

```
# restart the queue
make restart SVC=worker
make health
```
"""


def test_markdown_list_items_underlined_headings_and_code_blocks_keep_their_shape() -> None:
    """Three things a Markdown file lost: list items were joined into one line, a title underlined with `===` or `---`
    stayed paragraph text so nothing sat under it, and a `#` comment in a code block opened a section."""
    doc = parse(RUNBOOK, filename="runbook.md")
    paths = [s.heading_path for s in doc.sections]
    paragraphs = [b.text for s in doc.sections for b in s.blocks if isinstance(b, Paragraph)]

    lines = [line.strip().lstrip("-*\u2022").strip() for text in paragraphs for line in text.splitlines()]
    for item in ("the order number", "the payment method", "the date of delivery"):
        assert item in lines, (item, paragraphs)

    assert ["Refund policy"] in paths and ["Refund policy", "Exceptions"] in paths, paths

    assert not any("restart the queue" in title for path in paths for title in path), paths
    code = [text for text in paragraphs if "# restart the queue" in text]
    assert len(code) == 1, paragraphs
    code_lines = [line.strip() for line in code[0].splitlines()]
    assert {"# restart the queue", "make restart SVC=worker", "make health"} <= set(code_lines), code[0]


FOLDED_HELP = b"""<html><body><main><h1>Claims</h1>
<details><summary>How to make a claim</summary>
<h2>Before you start</h2>
<p>Have your policy number ready.</p>
</details>
<fieldset><legend>Steps to send your documents</legend>
<ol><li>Scan the receipt.</li><li>Upload it in the app.</li></ol>
</fieldset>
<help-panel>
<table>
<tr><th>Claim type</th><th>Answer within</th></tr>
<tr><td>Theft</td><td>5 working days</td></tr>
<tr><td>Water damage</td><td>10 working days</td></tr>
</table>
</help-panel>
</main></body></html>"""


def test_html_headings_lists_and_tables_inside_folding_grouping_and_custom_elements_keep_their_shape() -> None:
    """A folding section, a group with a caption and a site's own element were each read as one run of words: the
    heading inside opened no section, the numbered steps lost their lines and the table was not a table."""
    doc = parse(FOLDED_HELP, filename="claims.html", clean=False)
    paths = [s.heading_path for s in doc.sections]
    assert ["Claims", "Before you start"] in paths, paths

    text = doc.plain_text()
    lines = [line.strip() for line in text.splitlines()]
    assert "1. Scan the receipt." in lines and "2. Upload it in the app." in lines, lines

    assert [t.headers for t in doc.tables] == [["Claim type", "Answer within"]], text
    assert doc.tables[0].rows == [["Theft", "5 working days"], ["Water damage", "10 working days"]]

    assert "How to make a claim" in text and "Steps to send your documents" in text, text
    assert text.count("Have your policy number ready.") == 1, text


REFUND_SENTENCE = "Zwrot pieni\u0119dzy nast\u0119puje w ci\u0105gu czternastu dni od z\u0142o\u017cenia wniosku."
DECLARED_CHARSETS = [
    ('<meta charset="iso-8859-2">', "iso-8859-2"),
    ('<meta http-equiv="Content-Type" content="text/html; charset=windows-1250">', "windows-1250"),
]


@pytest.mark.parametrize(("declaration", "charset"), DECLARED_CHARSETS, ids=["meta-charset", "http-equiv"])
def test_html_in_the_character_set_the_page_declares_keeps_its_words(declaration: str, charset: str) -> None:
    """A page saved in a character set other than UTF-8 says which one in its head. It was read as Latin-1 whatever
    it said, so every accented letter became another character and the page could not be found by its own words."""
    page = f"<html><head>{declaration}<title>Zwroty</title></head><body><p>{REFUND_SENTENCE}</p></body></html>"
    doc = parse(page.encode(charset), filename="zwroty.html", clean=False)
    assert REFUND_SENTENCE in doc.plain_text(), doc.plain_text()


def test_text_file_saved_by_a_windows_editor_keeps_its_quotes_and_currency_sign() -> None:
    """A text file that is not UTF-8 and names no character set was read as Latin-1, where the curly quotes and the
    euro sign a Windows editor writes are control characters, so they vanished from what was indexed."""
    sentence = "Reply \u201cyes\u201d to confirm the \u20ac20 refund."
    doc = parse(sentence.encode("cp1252"), filename="refund-reply.txt")
    assert sentence in doc.plain_text(), repr(doc.plain_text())


NOT_TEXT = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 8
UNDECODABLE = [
    ("scan.txt", NOT_TEXT),
    ("scan.html", b'<html><head><meta charset="utf-8"></head><body><p>' + NOT_TEXT + b"</p></body></html>"),
]


@pytest.mark.parametrize(("filename", "data"), UNDECODABLE, ids=["text", "html"])
def test_file_whose_bytes_are_not_text_in_any_character_set_is_refused_with_the_reason(
    filename: str, data: bytes
) -> None:
    """Bytes that are not text, under a text file's name, were read as Latin-1, which accepts any byte: the file was
    indexed as noise and nobody was told. It is refused as an unreadable file, naming the file and why."""
    with pytest.raises(ValueError, match=r"(?i)character set|decod") as err:
        parse(data, filename=filename, clean=False)
    assert getattr(err.value, "code", None) == "unreadable_file", err.value
    assert filename in str(err.value), err.value


def test_a_csv_that_is_not_text_is_still_read_as_it_was() -> None:
    """The stricter decoding is for text and HTML files only: a CSV's reader has its own callers, one of which
    answers a bad upload itself and would fail on an error it does not expect."""
    noise = bytes([1, 2, 3, 4, 5, 6, 7, 8, 0xFF]) * 20
    doc = parse(b"name,fee\n" + noise + b",5\n", filename="fees.csv")
    assert doc.tables and doc.tables[0].headers == ["name", "fee"], doc.plain_text()[:80]


GYM_PLANS = b"""<html><body><main><h1>Membership</h1>
<div class="space-y-14">
<div class="grid"><div></div><div class="grid grid-cols-3">
  <div><svg class="icon icon-star"></svg><h4>Day pass</h4></div>
  <div><h4>Monthly</h4></div><div><h4>Family</h4></div></div></div>
<div><div class="flex"><div><svg class="icon icon-bike"></svg></div>
  <h2>Training</h2><span>Classes and coaching</span></div>
  <div class="grid"><span>Group classes</span>
    <div class="grid"><div><span>1</span></div><div>8</div><div>20</div></div></div>
  <div class="grid"><span>Personal coach</span><div class="grid">
    <div><svg class="lucide lucide-minus"></svg></div><div><i class="bi bi-x-lg"></i></div>
    <div><svg class="lucide lucide-check"></svg></div></div></div>
  <div class="grid"><span>Towels</span><div class="grid">
    <div><svg class="translate-x-1 arrow"></svg></div><div><svg aria-label="On request"></svg></div>
    <div>Free</div></div></div></div>
<div><h2>Facilities</h2>
  <div class="grid"><span>Guest visits</span><div class="grid"><div>0</div><div>2</div><div>5</div></div></div>
  <div class="grid"><span>Locker</span>
    <div class="grid"><div>Shared</div><div>Shared</div><div>Own</div></div></div></div>
</div>
<div class="flex"><div>Opening hours</div>
  <div><a>Weekdays 6 to 22</a><a>Weekends 8 to 20</a><a>Holidays closed</a></div></div>
</main></body></html>"""


def test_html_comparison_drawn_with_boxes_keeps_each_value_under_its_column() -> None:
    """A comparison drawn with nested boxes has no table markup, so a plan's value was read as a number alone and
    "how many classes on Monthly" had no answer. The names stand once, above every part of the comparison."""
    doc = parse(GYM_PLANS, filename="plans.html", clean=False)
    assert [t.headers for t in doc.tables] == [["", "Day pass", "Monthly", "Family"]] * 2, doc.plain_text()
    assert [t.rows for t in doc.tables] == [
        [
            ["Group classes", "1", "8", "20"],
            ["Personal coach", "No", "No", "Yes"],
            ["Towels", "", "On request", "Free"],
        ],
        [["Guest visits", "0", "2", "5"], ["Locker", "Shared", "Shared", "Own"]],
    ]
    assert [s.heading_path[-1] for s in doc.sections if any(b.kind == "table" for b in s.blocks)] == [
        "Training",
        "Facilities",
    ]
    assert "Weekdays 6 to 22" in doc.plain_text(), "boxes under no column names stay text"


ROOMS = b"""<html><body><main><h1>Rooms</h1><div role="table">
<div role="rowgroup">
<div role="row"><span role="columnheader">Room</span><span role="columnheader">Beds</span></div></div>
<div role="row"><span role="cell">Garden</span><span role="cell">2</span></div>
<div role="row"><span role="cell">Sea view</span><span role="cell">1</span></div></div></main></body></html>"""


def test_html_table_made_with_roles_is_read_as_a_table() -> None:
    doc = parse(ROOMS, filename="rooms.html", clean=False)
    assert [(t.headers, t.rows) for t in doc.tables] == [(["Room", "Beds"], [["Garden", "2"], ["Sea view", "1"]])]


NOT_COMPARISONS = b"""<html><body><main><h1>Your order</h1>
<div><div class="note"><span></span><div>Your change did not save</div><div>Check your connection</div></div>
<div class="card"><div>1</div><div>Parcel</div><div>Sent on Monday</div></div>
<div class="line"><div>Total</div><div>Paid by card</div><div>40 euros</div></div>
<div class="card"><div>2</div><div>Letter</div><div>Sent on Friday</div></div></div>
<div><div class="head"><span></span><div>Morning</div><div>Evening</div></div>
<div class="slot"><span>Mon</span> from March <div>9 to 12</div><div>17 to 20</div></div>
<div class="slot"><span>Tue</span> from March <div>9 to 12</div><div>17 to 20</div></div>
<div class="slot"><span>Wed</span> from April <div>9 to 12</div><div>17 to 20</div></div></div>
</main></body></html>"""


def test_html_boxes_that_only_line_up_stay_text_and_lose_no_word() -> None:
    """A notice above unlike cards has the outline of a comparison, and words between boxes have no cell to go to."""
    doc = parse(NOT_COMPARISONS, filename="order.html", clean=False)
    assert not doc.tables, doc.tables
    assert doc.plain_text().count("from March") == 2 and "from April" in doc.plain_text(), doc.plain_text()


HOTEL_QUESTIONS = b"""<html><head><script type="application/ld+json">{"@context": "https://schema.org", "@graph": [
{"@type": "Hotel", "name": "Harbour Inn"},
{"@type": "FAQPage", "mainEntity": [
{"@type": "Question", "name": "Can I check in late?",
 "acceptedAnswer": {"@type": "Answer", "text": "Yes, until 2 am."}},
{"@type": "Question", "name": "Are dogs allowed?",
 "acceptedAnswer": {"@type": "Answer", "text": "<p>Yes, for 15 euros a night.</p>"}},
{"@type": "Question", "name": "Is there parking?",
 "acceptedAnswer": {"@type": "Answer", "text": "Free, behind the hotel."}}]}]}
</script><script type="application/ld+json">{ not json </script></head>
<body><main><h1>Your stay</h1><h2>Questions</h2>
<div><h3><button>Can I check in late?</button></h3><div>Yes, until 2 am.</div></div>
<div><h3><button>Are dogs allowed?</button></h3></div>
</main></body></html>"""


@pytest.mark.parametrize("clean", [True, False])
def test_html_answers_a_page_shows_only_when_opened_are_read_with_their_question(clean: bool) -> None:
    """A folded question's answer is not in the page's body until it is opened, only in the data the page publishes for
    search engines, so the page was read without it."""
    doc = parse(HOTEL_QUESTIONS, filename="stay.html", clean=clean)
    text = " ".join(doc.plain_text().split())
    for said in (
        "Can I check in late? Yes, until 2 am.",
        "Are dogs allowed? Yes, for 15 euros a night.",
        "Is there parking? Free, behind the hotel.",
    ):
        assert text.count(said) == 1, text
    assert [s.heading_path[-1] for s in doc.sections if "15 euros" in str(s.blocks)] == ["Are dogs allowed?"]


PHONE_COPY = b"""<html><body><main><h1>Rates</h1>
<div class="md:hidden"><p>Studio 90 euros</p><p>Suite 140 euros</p></div>
<div class="hidden md:block"><p>Studio 90 euros</p><p>Suite 140 euros</p><p>Breakfast included.</p></div>
<div class="md:hidden"><p>Call the desk from your phone.</p></div>
</main></body></html>"""


@pytest.mark.parametrize("kit", ["utility", "bootstrap"])
def test_html_copy_shown_on_a_phone_only_is_read_once_and_its_own_words_are_kept(kit: str) -> None:
    page = PHONE_COPY.replace(b"hidden md:block", b"d-none d-md-block").replace(b"md:hidden", b"d-md-none")
    text = parse(page if kit == "bootstrap" else PHONE_COPY, filename="rates.html", clean=False).plain_text()
    assert text.count("Studio 90 euros") == 1 and text.count("Suite 140 euros") == 1, text
    assert "Breakfast included." in text and "Call the desk from your phone." in text, text
