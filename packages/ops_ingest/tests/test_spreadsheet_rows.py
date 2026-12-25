"""A spreadsheet as a header and rows, for batches: a CSV's dialect or quoted commas splitting a value; an
Excel file read differently from the same table as CSV; blank trailing rows counted as rows."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

from openpyxl import Workbook

from ops_ingest.parsers import parse
from ops_ingest.parsers.spreadsheet import spreadsheet_rows

HEADER = ["claim_ref", "Policy number", "note"]
ROWS = [["HM-22918", "P-77120", "Called, no answer"], ["HM-22921", "P-60419", ""]]


def test_a_csv_keeps_quoted_commas_and_reads_its_own_delimiter() -> None:
    comma = b'claim_ref,Policy number,note\nHM-22918,P-77120,"Called, no answer"\nHM-22921,P-60419,\n\n'
    semicolon = b"claim_ref;Policy number;note\nHM-22918;P-77120;Called, no answer\nHM-22921;P-60419;\n"
    for data in (comma, semicolon):
        header, rows = spreadsheet_rows(data, filename="claims.csv")
        assert header == HEADER and rows == [dict(zip(HEADER, r, strict=True)) for r in ROWS], (header, rows)


def test_an_excel_file_reads_as_the_same_table() -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    for r in [HEADER, *ROWS]:
        sheet.append(r)
    buf = io.BytesIO()
    book.save(buf)
    header, rows = spreadsheet_rows(buf.getvalue(), filename="claims.xlsx")
    assert header == HEADER and rows == [dict(zip(HEADER, r, strict=True)) for r in ROWS], (header, rows)


def _with_cached_value(workbook: bytes, formula: str, value: str) -> bytes:
    """The saved workbook with the formula's computed value stored beside it, as a spreadsheet program saves it;
    openpyxl writes the formula alone."""
    source = zipfile.ZipFile(io.BytesIO(workbook))
    out = io.BytesIO()
    empty, cached = f"<f>{formula}</f><v></v>", f"<f>{formula}</f><v>{value}</v>"
    patched = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/") and empty.encode() in content:
                content = content.replace(empty.encode(), cached.encode())
                patched += 1
            target.writestr(item, content)
    assert patched == 1, "the formula cell was not found in the saved workbook"
    return out.getvalue()


def test_a_workbook_reads_cells_as_shown_and_leaves_hidden_sheets_out() -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Lane rates"
    sheet.append(["Lane", "Fuel surcharge", "Base rate", "Effective", "Total"])
    sheet.append(["Rotterdam to Lyon", 0.05, 1250, dt.date(2026, 3, 1), "=C2*(1+B2)"])
    sheet["B2"].number_format = "0.0%"
    sheet["C2"].number_format = '"$"#,##0.00'
    sheet["D2"].number_format = "yyyy-mm-dd"
    hidden = book.create_sheet("Workings")
    hidden.append(["Carrier margin", 0.3175])
    hidden.sheet_state = "hidden"
    buf = io.BytesIO()
    book.save(buf)
    data = _with_cached_value(buf.getvalue(), "C2*(1+B2)", "1312.5")

    parsed = parse(data, filename="rates.xlsx")

    rates = next(t for t in parsed.tables if t.sheet == "Lane rates")
    assert rates.rows == [["Rotterdam to Lyon", "5.0%", "$1,250.00", "2026-03-01", "1312.5"]], rates.rows
    assert [t.sheet for t in parsed.tables] == ["Lane rates"], [t.sheet for t in parsed.tables]
    text = parsed.plain_text()
    assert not any(hidden_word in text for hidden_word in ("Workings", "Carrier margin", "0.3175")), text


def test_a_batch_reads_stored_values_and_a_non_text_csv_as_before() -> None:
    # The other caller of `spreadsheet_rows` is a workflow batch (agents-service, api/routers/batches.py), which maps
    # each column to a workflow input and coerces it by the input's type: "5.0%" or "$1,250.00" is not a number, so a
    # batch must get what the cell stores, whatever a knowledge base indexes for the same workbook.
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["invoice", "tax_rate", "amount", "due"])
    sheet.append(["INV-2041", 0.05, 1250, dt.date(2026, 3, 1)])
    sheet["B2"].number_format = "0.0%"
    sheet["C2"].number_format = '"$"#,##0.00'
    buf = io.BytesIO()
    book.save(buf)

    header, rows = spreadsheet_rows(buf.getvalue(), filename="invoices.xlsx")

    assert header == ["invoice", "tax_rate", "amount", "due"]
    assert rows == [{"invoice": "INV-2041", "tax_rate": "0.05", "amount": "1250", "due": "2026-03-01"}], rows
    # A CSV that is not text is still read as rows, never refused here: the batch route answers for it in its own
    # words (no column matches a workflow input), and this function raises nothing new under it.
    header, rows = spreadsheet_rows(b"\x00\x01\x02\xff\xfe not text \x00", filename="export.csv")
    assert len(header) == 1 and rows == [], (header, rows)


def _shown(value: float, number_format: str) -> str:
    """What a reader of the workbook sees in a cell holding `value` under `number_format`."""
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Item", "Amount"])
    sheet.append(["Freight", value])
    sheet["B2"].number_format = number_format
    buf = io.BytesIO()
    book.save(buf)
    [table] = parse(buf.getvalue(), filename="amounts.xlsx").tables
    return table.rows[0][1]


def test_a_currency_format_shows_the_sign_its_tag_names() -> None:
    # `[$€-407]` is the euro sign with a locale; the `$` only opens the tag.
    euro = _shown(1234.5, "[$€-407] #,##0.00")
    assert "€" in euro and "$" not in euro and "1,234.50" in euro, euro


def test_a_locale_tag_with_no_sign_adds_no_currency() -> None:
    plain = _shown(1200, "[$-409]#,##0")
    assert plain == "1,200", plain


def test_a_currency_sign_written_in_the_format_itself_still_shows() -> None:
    assert _shown(1234.5, "$#,##0.00") == "$1,234.50"
    assert _shown(1200, '"£"#,##0') == "£1,200"


def test_a_fraction_format_shows_the_fraction_and_never_a_rounded_whole_number() -> None:
    shown = _shown(1.5, "# ?/?")
    assert shown == "1 1/2", shown
