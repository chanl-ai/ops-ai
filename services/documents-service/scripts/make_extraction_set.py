"""Draws the short-document extraction test set and the ground truth of every field in it, from one seed.

    uv run python services/documents-service/scripts/make_extraction_set.py [--out .logs/extraction-set]
    uv run python services/documents-service/scripts/make_extraction_set.py --check
    uv run python services/documents-service/scripts/make_extraction_set.py --write-truth

Five kinds (invoice, bank statement, pay slip, ID document, application form), four documents each. In every kind:

| n | Layout | File |
|---|---|---|
| 1 | lines (label: value down the page) | text PDF |
| 2 | cells (labels above values in a two-column grid) | text PDF with a fax header |
| 3 | lines | image-only scan of a faxed page: grayscale, turned a little, speckled, no text layer |
| 4 | cells | a phone photo as PNG (bank statement, pay slip, ID document) or a Word file (invoice, application form) |

A PDF is 2 to 5 pages. A photo is one page, and the reader keeps a Word file as one page, so their fields all sit on
page 1. ID documents are driver's licences (lines) and passports (cells).

Each field's page is recorded when the field is drawn (`make_loan_packet.Writer`), so the truth cannot disagree with
the document. `<id>.truth.json` per document and `set.json` (kinds, field definitions, the mix above) are committed
under tests/fixtures/extraction_set; the files themselves are rebuilt byte for byte at run time into
.logs/extraction-set. Every page carries the synthetic banner; people and companies come from the invented lists
below, ID numbers start with ZZ and phone numbers are 555-01xx."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import random
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pdfplumber
from docx import Document as WordDocument
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FIXTURES = HERE.parent / "tests" / "fixtures" / "extraction_set"
OUT = ROOT / ".logs" / "extraction-set"


def _module(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


packet = _module("make_loan_packet")
seeded = _module("seed_document_types")

SEED = 20261203
BANNER: str = packet.BANNER
PHOTO_DPI = 150
# Word stamps the save time in the zip entries and core properties; a fixed one keeps a rebuild the same.
FIXED_WORD = datetime(2026, 12, 3, 0, 0, 0)

# ── invented names: every person, company and authority in the set comes from these lists ──

FIRST = ["Ilse", "Tobiah", "Marguerite", "Kenji", "Oluwaseun", "Bramwell", "Saoirse", "Dariusz", "Anouk",
         "Florentyna", "Caspian", "Yevgenia", "Lucan", "Odalys", "Perpetua", "Thaddeus"]  # fmt: skip
LAST = ["Quillfeather", "Brannock", "Vantreight", "Oyelaran-Pike", "Haverlund", "Castellane", "Merriwick",
        "Tolvanen", "Ashgrove", "Dunmore-Reyes", "Kestrelby", "Pellerin"]  # fmt: skip
COMPANIES = ["Larkfield Office Supply Co", "Brindlewood Freight Ltd", "Coppervale Printing Works",
             "Fennimore Cleaning Services", "Quayline Catering Group", "Ostrander Facilities Ltd",
             "Highmoor Signage Co", "Thistlecombe Data Services"]  # fmt: skip
BANKS = ["Harborline Community Bank", "Fenwick Valley Credit Union", "Calder Savings and Loan"]
AUTHORITIES = {
    "licence": "Calder State Department of Licensing",
    "passport": "Passport Office of the Republic of Arventa",
}
STREETS = ["Larkspur Lane", "Quayside Avenue", "Thistledown Road", "Marrowbone Street", "Kittiwake Court",
           "Pennyroyal Drive"]  # fmt: skip
CITIES = [("Port Calder", "OR", "97399"), ("Fenwick Falls", "WA", "98999"), ("Ashbury Mills", "ID", "83899")]

#: Fields whose value is a person, company or authority: each must come from the lists above.
NAME_FIELDS = {"vendor", "bill_to", "account_holder", "employee_name", "employer", "full_name", "applicant_name",
               "issuing_authority"}  # fmt: skip
#: Fields whose value is an ID number: each starts with ZZ, which no real issuer uses.
ID_FIELDS = {"invoice_no", "employee_id", "document_number"}


def invented_names() -> set[str]:
    people = {f"{f} {last}" for f in FIRST for last in LAST}
    return people | set(COMPANIES) | set(BANKS) | set(AUTHORITIES.values())


def _person(rng: random.Random) -> str:
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


def _phone(rng: random.Random) -> str:
    return f"(503) 555-01{rng.randrange(100):02d}"


def _address(rng: random.Random) -> str:
    city, state, zip_code = rng.choice(CITIES)
    return f"{rng.randrange(10, 9900)} {rng.choice(STREETS)}, {city}, {state} {zip_code}"


money = packet.money
mdy = packet.mdy


def dmy(d: date) -> str:
    """A passport's date: 14 MAR 1988."""
    return d.strftime("%d %b %Y").upper()


def _day(rng: random.Random, start: date, span: int) -> date:
    return start + timedelta(days=rng.randrange(span))


# ── field definitions, sent inline as an extraction's `fields` ──


def _f(key: str, label: str, kind: str = "text", description: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "type": kind, **({"description": description} if description else {})}


KINDS: dict[str, dict[str, Any]] = {
    "invoice": {"label": "Invoice", "fields": seeded.SUPPLIER_INVOICE["fields"], "word": True},
    "bank_statement": {"label": "Bank statement", "fields": seeded.BANK_STATEMENT["fields"], "word": False},
    "pay_slip": {
        "label": "Pay slip",
        "fields": [*packet.TYPES["pay_stub"]["fields"], _f("employee_id", "Employee ID")],
        "word": False,
    },
    "id_document": {
        "label": "ID document",
        "fields": [
            _f("full_name", "Full name", description="The holder's full name, given names first"),
            _f("document_number", "Document number", description="The licence or passport number"),
            _f("date_of_birth", "Date of birth", "date"),
            _f("issue_date", "Issue date", "date"),
            _f("expiry_date", "Expiry date", "date"),
            _f("issuing_authority", "Issuing authority"),
        ],
        "word": False,
    },
    "application_form": {
        "label": "Application form",
        "fields": [
            _f("applicant_name", "Applicant name"),
            _f("date_of_birth", "Date of birth", "date"),
            _f("address", "Home address"),
            _f("phone", "Phone number"),
            _f("requested_amount", "Amount requested", "money"),
            _f("employment_status", "Employment status"),
            _f("signed_date", "Date signed", "date", "The date the applicant wrote by hand beside the signature"),
        ],
        "word": True,
    },
}

MIX: list[dict[str, Any]] = [
    {"n": 1, "layout": "lines", "format": "pdf", "scan": False, "fax": False},
    {"n": 2, "layout": "cells", "format": "pdf", "scan": False, "fax": True},
    {"n": 3, "layout": "lines", "format": "pdf", "scan": True, "fax": True},
    {"n": 4, "layout": "cells", "format": "png or docx", "scan": False, "fax": False},
]

TERMS = [
    "This document is issued for the account named above. Please review it promptly and report any error in writing.",
    "Amounts are shown in U.S. dollars. Figures are rounded to the nearest cent and may differ from earlier notices.",
    "Records are kept for seven years. A copy is available on request from the issuing office at no charge.",
    "Questions about this document may be sent to the office named in the heading during normal business hours.",
    "Nothing in this document waives a right of either party. Any change must be agreed in writing by both parties.",
    "Information here is confidential and meant only for the person or organisation named. Do not forward it.",
]


# ── a document as content, drawn by any layout ──


@dataclass
class Entry:
    """One labelled value. `key` names the field it is the truth for, or None for context that is not measured."""

    label: str
    shown: str
    key: str | None = None
    expected: str | None = None
    handwritten: bool = False


@dataclass
class Section:
    heading: str
    entries: list[Entry] = field(default_factory=list[Entry])
    table: tuple[list[str], list[list[str]]] | None = None
    widths: list[float] = field(default_factory=list[float])
    prose: int = 0
    new_page: bool = False


@dataclass
class Content:
    title: str
    issuer: str
    sections: list[Section]


def _invoice(rng: random.Random, n: int) -> Content:
    vendor = rng.choice(COMPANIES)
    issued = _day(rng, date(2026, 9, 1), 60)
    items = [
        [rng.choice(["Paper stock", "Toner", "Courier run", "Site cleaning", "Signage", "Catering", "Data entry"]),
         str(q := rng.randrange(1, 12)), money(p := round(rng.uniform(8, 240), 2)), money(round(q * p, 2))]
        for _ in range(rng.randrange(8, 40))
    ]  # fmt: skip
    subtotal = round(sum(float(i[3].strip("$").replace(",", "")) for i in items), 2)
    tax = round(subtotal * 0.0825, 2)
    return Content(
        "INVOICE",
        vendor,
        [
            Section(
                "Invoice details",
                [
                    Entry("Invoice number", f"ZZ-INV-{rng.randrange(10000, 99999)}", "invoice_no"),
                    Entry("Vendor", vendor, "vendor"),
                    Entry("Invoice date", mdy(issued), "invoice_date"),
                    Entry("Due date", mdy(issued + timedelta(days=30)), "due_date"),
                    Entry("Bill to", rng.choice([c for c in COMPANIES if c != vendor]), "bill_to"),
                ],
            ),
            Section(
                "Items",
                table=(["Description", "Qty", "Unit price", "Amount"], items),
                widths=[230.0, 60.0, 100.0, 100.0],
            ),
            Section(
                "Totals",
                [
                    Entry("Subtotal", money(subtotal)),
                    Entry("Sales tax", money(tax), "tax"),
                    Entry("Total due", money(round(subtotal + tax, 2)), "total"),
                ],
                prose=2,
                new_page=True,
            ),
        ],
    )


def _statement(rng: random.Random, n: int) -> Content:
    bank = rng.choice(BANKS)
    start = date(2026, rng.randrange(1, 11), 1)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    last4 = f"{rng.randrange(10000):04d}"
    opening = round(rng.uniform(400, 12000), 2)
    balance, rows = opening, list[list[str]]()
    # n = 4 is a one-page photo, so its list is short.
    count = rng.randrange(6, 12) if n == 4 else rng.randrange(15, 80)
    for i in range(count):
        payroll = rng.random() < 0.08
        amount = round(rng.uniform(1500, 3200), 2) if payroll else -round(rng.uniform(3, 240), 2)
        balance = round(balance + amount, 2)
        day = start + timedelta(days=i * (end - start).days // count)
        what = "Payroll deposit" if payroll else rng.choice(["Card purchase", "Utility payment", "ATM withdrawal",
                                                             "Transfer to savings", "Pharmacy", "Grocery"])  # fmt: skip
        rows.append([mdy(day), what, f"{amount:,.2f}", f"{balance:,.2f}"])
    return Content(
        bank.upper(),
        bank,
        [
            Section(
                "Account summary",
                [
                    Entry("Account holder", _person(rng), "account_holder"),
                    Entry("Account number", f"ZZ-XXXX-{last4}", "account_last4", last4),
                    Entry("Statement period from", mdy(start), "period_start"),
                    Entry("Statement period to", mdy(end), "period_end"),
                    Entry("Opening balance", money(opening), "opening_balance"),
                ],
            ),
            Section(
                "Transactions",
                table=(["Date", "Description", "Amount", "Balance"], rows),
                widths=[80.0, 230.0, 90.0, 90.0],
            ),
            Section("Closing", [Entry("Closing balance", money(balance), "closing_balance")], prose=2),
        ],
    )


def _pay_slip(rng: random.Random, n: int) -> Content:
    employer = rng.choice(COMPANIES)
    end = _day(rng, date(2026, 6, 1), 150)
    gross = round(rng.uniform(1800, 6400), 2)
    deductions = [("Federal tax", 0.12), ("State tax", 0.04), ("Social security", 0.062), ("Medicare", 0.0145)]
    taken = [(name, round(gross * rate, 2)) for name, rate in deductions]
    lines = [["Regular hours", f"{rng.randrange(70, 88)}.00", money(gross)]]
    lines += [[name, "", f"-{money(v)}"] for name, v in taken]
    return Content(
        f"{employer.upper()} - EARNINGS STATEMENT",
        employer,
        [
            Section(
                "Employee",
                [
                    Entry("Employer", employer, "employer"),
                    Entry("Employee", _person(rng), "employee_name"),
                    Entry("Employee ID", f"ZZ-E-{rng.randrange(1000, 9999)}", "employee_id"),
                    Entry("Pay period ending", mdy(end), "pay_period_end"),
                    Entry("Pay date", mdy(end + timedelta(days=5)), "pay_date"),
                ],
            ),
            Section("Earnings and deductions", table=(["Item", "Hours", "Amount"], lines), widths=[220, 100, 120]),
            Section(
                "Pay",
                [
                    Entry("Gross pay this period", money(gross), "gross_pay"),
                    Entry("Net pay", money(round(gross - sum(v for _, v in taken), 2)), "net_pay"),
                    Entry("Year to date gross", money(round(gross * rng.randrange(10, 22), 2)), "ytd_gross"),
                ],
                prose=3,
                new_page=True,
            ),
        ],
    )


def _id_document(rng: random.Random, n: int) -> Content:
    born = _day(rng, date(1950, 1, 1), 18000)
    issued = _day(rng, date(2020, 1, 1), 2000)
    name = _person(rng)
    if n % 2:  # licences use the lines layout (n = 1, 3), passports the cells layout (n = 2, 4)
        authority = AUTHORITIES["licence"]
        return Content(
            "DRIVER LICENSE",
            authority,
            [
                Section(
                    "Front of card",
                    [
                        Entry("Issued by", authority, "issuing_authority"),
                        Entry("DL number", f"ZZ{rng.randrange(1000000, 9999999)}", "document_number"),
                        Entry("Name", name, "full_name"),
                        Entry("Address", _address(rng)),
                        Entry("DOB", mdy(born), "date_of_birth"),
                        Entry("Issued", mdy(issued), "issue_date"),
                        Entry("Expires", mdy(issued.replace(year=issued.year + 8)), "expiry_date"),
                        Entry("Class", "C"),
                    ],
                ),
                Section(
                    "Back of card",
                    [Entry("Restrictions", "Corrective lenses"), Entry("Endorsements", "None")],
                    prose=3,
                    new_page=True,
                ),
            ],
        )
    authority = AUTHORITIES["passport"]
    return Content(
        "PASSPORT",
        authority,
        [
            Section(
                "Holder",
                [
                    Entry("Type", "P"),
                    Entry("Passport No.", f"ZZ{rng.randrange(10000000, 99999999)}", "document_number"),
                    Entry("Name", name.upper(), "full_name", name),
                    Entry("Nationality", "ARVENTAN"),
                    Entry("Date of birth", dmy(born), "date_of_birth"),
                    Entry("Date of issue", dmy(issued), "issue_date"),
                    Entry("Date of expiry", dmy(issued.replace(year=issued.year + 10)), "expiry_date"),
                    Entry("Authority", authority, "issuing_authority"),
                ],
            ),
            Section("Observations", prose=3, new_page=True),
        ],
    )


def _application(rng: random.Random, n: int) -> Content:
    lender = rng.choice(BANKS)
    signed = _day(rng, date(2026, 8, 1), 100)
    return Content(
        "PERSONAL LOAN APPLICATION",
        lender,
        [
            Section(
                "Applicant",
                [
                    Entry("Applicant name", _person(rng), "applicant_name"),
                    Entry("Date of birth", mdy(_day(rng, date(1950, 1, 1), 18000)), "date_of_birth"),
                    Entry("Home address", _address(rng), "address"),
                    Entry("Phone", _phone(rng), "phone"),
                ],
            ),
            Section(
                "Loan and employment",
                [
                    Entry("Amount requested", money(rng.randrange(20, 400) * 250.0), "requested_amount"),
                    Entry("Purpose", rng.choice(["Home repairs", "Vehicle", "Debt consolidation", "Education"])),
                    Entry(
                        "Employment status",
                        rng.choice(["Employed full time", "Self-employed", "Employed part time", "Retired"]),
                        "employment_status",
                    ),
                    Entry("Employer", rng.choice(COMPANIES)),
                ],
                new_page=True,
            ),
            Section(
                "Declaration",
                [Entry("Date", mdy(signed), "signed_date", handwritten=True)],
                prose=2,
                new_page=True,
            ),
        ],
    )


CONTENT = {
    "invoice": _invoice,
    "bank_statement": _statement,
    "pay_slip": _pay_slip,
    "id_document": _id_document,
    "application_form": _application,
}


# ── layouts ──


def _cell(w: Any, entry: Entry, x: float) -> None:
    """A label in small bold type with its value under it, at column `x` of the current row."""
    w.c.setFont("Helvetica-Bold", 7)
    w.c.drawString(x, w.y, entry.label.upper())
    w.c.setFont("Helvetica", 10)
    w.c.drawString(x, w.y - 11, entry.shown)
    if entry.key:
        w.record(entry.key, entry.expected if entry.expected is not None else entry.shown)


def _entries(w: Any, entries: list[Entry], layout: str, rng: random.Random) -> None:
    pending = [e for e in entries if not e.handwritten]
    if layout == "lines":
        for e in pending:
            if e.key:
                w.value(e.key, e.label, e.shown, expected=e.expected)
            else:
                w.text(f"{e.label}: {e.shown}")
    else:
        half = (packet.W - 2 * packet.MARGIN) / 2
        for i in range(0, len(pending), 2):
            w.room(3)
            for j, e in enumerate(pending[i : i + 2]):
                _cell(w, e, packet.MARGIN + j * half)
            w.y -= packet.LINE * 2.4
    for e in entries:
        if e.handwritten:
            w.text("Signature: ______________________________")
            w.handwritten(e.key, e.label, e.shown, rng)
            w.doc.fields[-1]["handwritten"] = True


def _pdf(content: Content, kind: str, ident: str, *, layout: str, pages: int, fax: bool, rng: random.Random) -> Any:
    """The document drawn as a PDF of at least `pages` pages; returns the Writer holding it and its truth."""
    sender = f"FROM: {content.issuer}  FAX 503-555-01{rng.randrange(100):02d}   PAGE {{page:03d}}"
    w = packet.Writer(sender if fax else None)
    w.start(kind, ident)
    if layout == "cells":
        w.c.setFont("Helvetica-Bold", 15)
        w.c.drawCentredString(packet.W / 2, w.y, content.title)
        w.y -= packet.LINE * 1.6
        w.c.setFont("Helvetica", 9)
        w.c.drawCentredString(packet.W / 2, w.y, content.issuer)
        w.y -= packet.LINE * 2
    else:
        w.text(content.title, size=14, bold=True)
        w.text(content.issuer, size=9)
        w.gap()
    *body, last = content.sections
    for section in body:
        if section.new_page and pages > 1:
            w.new_page()
        _section(w, section, layout, rng)
    if pages > 1:
        # fill_to ends on a fresh page, so the last section starts page `pages` at the earliest.
        w.fill_to(pages - 1, TERMS, rng)
    _section(w, last, layout, rng)
    return w


def _section(w: Any, section: Section, layout: str, rng: random.Random) -> None:
    w.text(section.heading, bold=True)
    _entries(w, section.entries, layout, rng)
    if section.table:
        head, rows = section.table
        w.row(head, section.widths, bold=True)
        for r in rows:
            w.row(r, section.widths)
    w.gap(0.5)
    for _ in range(section.prose):
        w.text(rng.choice(TERMS), size=8)
    w.gap()


def _word(content: Content) -> tuple[bytes, list[dict[str, Any]]]:
    """The document as a Word file in the cells layout (a two-column table per section), and its fields, all on page
    1: the reader keeps a Word file as one page. A handwritten value is typed here."""
    doc = WordDocument()
    doc.core_properties.author = "Synthetic test set"
    doc.core_properties.created = doc.core_properties.modified = FIXED_WORD
    doc.core_properties.last_modified_by = "Synthetic test set"
    doc.sections[0].header.paragraphs[0].text = BANNER
    doc.add_paragraph(BANNER)
    doc.add_heading(content.title, level=1)
    doc.add_paragraph(content.issuer)
    fields: list[dict[str, Any]] = []
    for section in content.sections:
        doc.add_heading(section.heading, level=2)
        if section.entries:
            table = doc.add_table(rows=0, cols=2)
            for e in section.entries:
                row = table.add_row().cells
                row[0].text, row[1].text = e.label, e.shown
                if e.key:
                    fields.append({"field": e.key, "value": e.expected if e.expected is not None else e.shown,
                                   "page": 1})  # fmt: skip
        if section.table:
            head, rows = section.table
            table = doc.add_table(rows=1, cols=len(head))
            for cell, text in zip(table.rows[0].cells, head, strict=True):
                cell.text = text
            for r in rows:
                for cell, text in zip(table.add_row().cells, r, strict=True):
                    cell.text = text
        for line in TERMS[: section.prose]:
            doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return _fixed_zip(buf.getvalue()), fields


def _fixed_zip(data: bytes) -> bytes:
    """The zip with every entry stamped at one fixed time, in its original order."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            fixed = zipfile.ZipInfo(info.filename, date_time=FIXED_WORD.timetuple()[:6])
            fixed.compress_type = zipfile.ZIP_DEFLATED
            dst.writestr(fixed, src.read(info.filename))
    return out.getvalue()


def _scan(pdf: bytes, pages: int, seed: int) -> bytes:
    """An image-only copy as a fax arrives (make_loan_packet.fax): no faded page, a light turn on each."""
    rng = random.Random(seed + 1)
    skew = {str(n): round(rng.uniform(-1.2, 1.2), 2) for n in range(1, pages + 1)}
    return packet.fax(pdf, {"seed": seed, "fax": {"dpi": packet.FAX_DPI, "faint": [], "skewDegrees": skew}})


def _photo(pdf: bytes, seed: int) -> bytes:
    """Page 1 as a phone photo: warm paper on a darker desk, turned a few degrees, lit from one side, a little soft."""
    rng = random.Random(seed + 2)
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        page = doc.pages[0].to_image(resolution=PHOTO_DPI).original.convert("RGB")
    paper = Image.blend(page, Image.new("RGB", page.size, (246, 238, 222)), 0.18)
    pad = int(page.width * 0.06)
    desk = Image.new("RGB", (page.width + 2 * pad, page.height + 2 * pad), (92, 84, 76))
    desk.paste(paper, (pad, pad))
    desk = desk.rotate(rng.uniform(-3.5, 3.5), resample=Image.Resampling.BICUBIC, fillcolor=(92, 84, 76))
    gradient: Image.Image = Image.linear_gradient("L")
    shade = gradient.rotate(rng.choice((90, -90)), expand=True).resize(desk.size)  # pyright: ignore[reportUnknownMemberType]
    light = shade.point([200 + v // 5 for v in range(256)])  # pyright: ignore[reportUnknownMemberType]
    desk = Image.composite(desk, Image.new("RGB", desk.size, (40, 36, 32)), light)
    draw = ImageDraw.Draw(desk)
    for _ in range(400):
        x, y = rng.randrange(desk.width), rng.randrange(desk.height)
        draw.point((x, y), fill=(rng.randrange(60, 120),) * 3)
    out = io.BytesIO()
    desk.filter(ImageFilter.GaussianBlur(0.6)).save(out, "PNG")
    return out.getvalue()


# ── the set ──


@dataclass
class Built:
    truth: dict[str, Any]
    data: bytes  # the file as uploaded
    source: bytes  # the clean text PDF it was drawn from (the Word file itself for docx)


@dataclass
class TestSet:
    seed: int
    documents: list[Built]


def doc_seed(seed: int, kind: str, n: int) -> int:
    """Each document's own seed, from the set's seed and its place: arithmetic, so it is the same in every process."""
    return seed * 100 + list(KINDS).index(kind) * 10 + n


def build_document(kind: str, n: int, seed: int) -> Built:
    mix = MIX[n - 1]
    rng = random.Random(seed)
    content = CONTENT[kind](rng, n)
    ident = f"{kind}-{n}"
    fmt = mix["format"] if n < 4 else ("docx" if KINDS[kind]["word"] else "png")
    base = {"id": ident, "type": kind, "seed": seed, "layout": mix["layout"], "format": fmt}
    if fmt == "docx":
        data, fields = _word(content)
        truth = {**base, "scan": False, "fax": False, "pages": 1, "fields": fields}
        return Built(truth, data, data)
    pages = 1 if fmt == "png" else rng.randrange(2, 6)
    w = _pdf(content, kind, ident, layout=mix["layout"], pages=pages, fax=mix["fax"], rng=rng)
    pdf = w.pdf()
    fields = w.docs[0].fields
    if fmt == "png":
        truth = {**base, "scan": False, "fax": False, "pages": 1, "fields": [{**f, "page": 1} for f in fields]}
        if w.page != 1:
            raise SystemExit(f"{ident}: a photo holds one page, the layout drew {w.page}")
        return Built(truth, _photo(pdf, seed), pdf)
    truth = {**base, "scan": mix["scan"], "fax": mix["fax"], "pages": w.page, "fields": fields}
    return Built(truth, _scan(pdf, w.page, seed) if mix["scan"] else pdf, pdf)


def build_set(seed: int = SEED, *, kinds: list[str] | None = None) -> TestSet:
    docs = [build_document(k, n, doc_seed(seed, k, n)) for k in (kinds or list(KINDS)) for n in range(1, 5)]
    return TestSet(seed, docs)


def set_json(built: TestSet) -> dict[str, Any]:
    kinds = {
        k: {
            "label": spec["label"],
            "fields": spec["fields"],
            "documents": [d.truth["id"] for d in built.documents if d.truth["type"] == k],
        }
        for k, spec in KINDS.items()
    }
    return {"seed": built.seed, "banner": BANNER, "mix": MIX, "kinds": kinds}


def _text(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def files(built: TestSet) -> dict[str, str]:
    """The committed fixtures as path (relative to the fixtures folder) to text."""
    out = {"set.json": _text(set_json(built))}
    for d in built.documents:
        out[f"{d.truth['type']}/{d.truth['id']}.truth.json"] = _text(d.truth)
    return out


def committed() -> dict[str, str]:
    return {str(p.relative_to(FIXTURES)): p.read_text() for p in sorted(FIXTURES.rglob("*.json"))}


def extension(truth: dict[str, Any]) -> str:
    return {"pdf": ".pdf", "png": ".png", "docx": ".docx"}[truth["format"]]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=OUT, help="folder for the documents (default .logs/extraction-set)")
    p.add_argument("--seed", type=int, default=SEED)
    p.add_argument("--write-truth", action="store_true", help="rewrite the committed truth files and set.json")
    p.add_argument("--check", action="store_true", help="fail when the committed truth files are out of date")
    a = p.parse_args(argv)
    built = build_set(a.seed)
    want = files(built)
    if a.check:
        if committed() != want:
            print(f"extraction set: {FIXTURES} is out of date; run {Path(__file__).name} --write-truth and commit it")
            return 1
        print(f"extraction set: {len(want) - 1} truth files match the generator")
        return 0
    if a.write_truth:
        for path in FIXTURES.rglob("*.json"):
            path.unlink()
        for rel, text in want.items():
            (FIXTURES / rel).parent.mkdir(parents=True, exist_ok=True)
            (FIXTURES / rel).write_text(text)
        print(f"extraction set: wrote {len(want)} files under {FIXTURES}")
    for d in built.documents:
        target = a.out / d.truth["type"] / f"{d.truth['id']}{extension(d.truth)}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(d.data)
    print(f"extraction set: {len(built.documents)} documents in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
