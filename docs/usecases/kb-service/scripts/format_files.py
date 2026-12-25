"""The files uc-1260 to uc-1263 ask about, made in memory so no real file is committed, and the three calls each of
those scripts repeats: wait for a base's documents, search it, read a document's pieces. Each file is from another
trade: a freight tariff, a hotel's rate sheet, a motor claim form and a builders' merchant's emailed price list."""

from __future__ import annotations

import io
import time
from email.message import EmailMessage
from typing import Any

import httpx
from openpyxl import Workbook
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas
from usecase_harness import data

# A freight tariff: one ruled table that fills two pages, its heading row drawn on page one only. Each page holds 24
# rows, so page two's rows are a piece of their own and a passage from them is cited as page 2.
TARIFF_HEADINGS = ["Lane", "Weight band", "Fee"]
_BANDS = ["Up to 100 kg", "101 to 500 kg"]


def _lanes(origins: list[str], ports: list[str], known: list[int], start: int, step: int) -> list[list[str]]:
    """Two weight bands per lane; the first fees are the ones the questions ask about, the rest count up from `start`."""
    pairs = [(f"{o} to {d}", band) for o in origins for d in ports for band in _BANDS]
    fees = known + [start + step * i for i in range(len(pairs) - len(known))]
    return [[lane, band, f"EUR {fee}"] for (lane, band), fee in zip(pairs, fees, strict=True)]


TARIFF_PAGE_ONE = _lanes(["Leeds", "Manchester", "Bristol"], ["Rotterdam", "Antwerp", "Bremen", "Le Havre"], [84, 212, 91, 230], 400, 13)
TARIFF_PAGE_TWO = _lanes(["Hull", "Dover", "Newcastle"], ["Hamburg", "Gdansk", "Oslo", "Bilbao"], [118, 305, 142], 700, 11)
_COLUMNS = [72, 252, 402, 522]
_ROW = 22


def _ruled_rows(canvas: Canvas, rows: list[list[str]], top: float) -> None:
    edges = [top - i * _ROW for i in range(len(rows) + 1)]
    canvas.grid(_COLUMNS, edges)
    canvas.setFont("Helvetica", 10)
    for row, edge in zip(rows, edges, strict=False):
        for text, x in zip(row, _COLUMNS, strict=False):
            canvas.drawString(x + 6, edge - 15, text)


def tariff_pdf() -> bytes:
    """Page two holds only the table's later rows, at the same column positions, with no heading row."""
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=LETTER)
    _, height = LETTER
    canvas.setFont("Helvetica", 10)
    canvas.drawString(72, height - 80, "Fees per consignment from 1 January 2026, by lane and weight band.")
    _ruled_rows(canvas, [TARIFF_HEADINGS, *TARIFF_PAGE_ONE], height - 110)
    canvas.showPage()
    _ruled_rows(canvas, TARIFF_PAGE_TWO, height - 72)
    canvas.showPage()
    canvas.save()
    return out.getvalue()


# A hotel's rate sheet. The cell holds 0.05 and shows 5.0%; the hidden sheet holds a reference nobody is shown, of
# the same shape as one on the sheet people see, so a search that finds one would find the other.
SHOWN_REFERENCE = "QZ-3308-TARIFF"
HIDDEN_FIGURE = "QZ-7741-MARGIN"


def rates_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Rates"
    ws.append(["Charge", "Amount"])
    ws.append(["Occupancy tax rate", 0.05])
    ws.append(["Harbour view room nightly rate", 189])
    ws.append(["Rate sheet reference", SHOWN_REFERENCE])
    ws["B2"].number_format = "0.0%"
    ws["B3"].number_format = '"$"#,##0.00'
    hidden = wb.create_sheet("Workings")
    hidden.append(["Internal reference", HIDDEN_FIGURE])
    hidden.sheet_state = "hidden"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# A motor claim form with its policy number typed into a fillable field.
POLICY = "MC-55820713"


def claim_form_pdf() -> bytes:
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=LETTER)
    canvas.drawString(50, 700, "Motor claim form")
    canvas.drawString(50, 660, "Policy number:")
    canvas.acroForm.textfield(name="PolicyNumber", value=POLICY, x=160, y=656, width=200, height=16)
    canvas.drawString(50, 630, "Vehicle:")
    canvas.acroForm.textfield(name="Vehicle", value="Delivery van", x=160, y=626, width=200, height=16)
    canvas.showPage()
    canvas.save()
    return out.getvalue()


# A builders' merchant mails its trade price list as a CSV attachment.
SUBJECT = "Trade price list for March"
PRICES = [("Treated timber joist 47x150", "18.40"), ("Plasterboard sheet 12.5mm", "9.75"), ("Ridge tile clay", "6.20")]


def price_list_eml() -> bytes:
    msg = EmailMessage()
    msg["From"] = "trade.desk@kestrelyard.example"
    msg["To"] = "buying@fernhillhomes.example"
    msg["Subject"] = SUBJECT
    msg["Date"] = "Mon, 02 Mar 2026 09:14:00 +0000"
    msg.set_content("Good morning,\n\nThe trade price list for March is attached. Orders placed before noon leave the yard the same day.\n")
    rows = "".join(f"{item},{price}\n" for item, price in PRICES)
    msg.add_attachment(("Item,Unit price\n" + rows).encode(), maintype="text", subtype="csv", filename="prices.csv")
    return msg.as_bytes()


def settled(k: httpx.Client, kb: str, names: set[str]) -> dict[str, dict[str, Any]]:
    """Waits until every named file is indexed or failed, as the Documents tab would show it; rows by file name."""
    rows: dict[str, dict[str, Any]] = {}
    for _ in range(40):
        rows = {d["path"]: d for d in data(k.get(f"/v1/knowledge-bases/{kb}/documents"))["data"]}
        if all(rows.get(n, {}).get("status") in ("indexed", "failed") for n in names):
            break
        time.sleep(5)
    return rows


def search(k: httpx.Client, kb: str, question: str, **more: Any) -> list[dict[str, Any]]:
    """The passages a question reaches in one base, each with its text, page and document title."""
    return data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": question, **more})).get("passages") or []


def pieces(k: httpx.Client, item_id: str) -> list[dict[str, Any]]:
    """A document's pieces as its Pieces tab lists them, in reading order."""
    return data(k.get(f"/v1/items/{item_id}/chunks", params={"pageSize": 50}))["data"]


def shown(passages: list[dict[str, Any]]) -> list[tuple[Any, Any, str]]:
    """What a failing check prints: each passage's document title, page and first words."""
    return [(p.get("title"), p.get("page"), str(p.get("text", ""))[:160]) for p in passages]


def track_sources(k: httpx.Client, run: Any) -> None:
    """Adding files makes a source the base keeps after it is deleted, and a file a source still reads refuses
    deletion (409); the run's own sources are tracked so they go first."""
    for source in (data(k.get("/v1/sources", params={"limit": 200})) or {}).get("data", []):
        if source.get("name", "").startswith(run.prefix):
            run.track(k, f"/v1/sources/{source['id']}")
