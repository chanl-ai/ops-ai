"""Draws a fictional faxed loan packet of about 200 pages and the ground truth of every field in it, from one source.

    uv run python services/documents-service/scripts/make_loan_packet.py --out .logs/loan-packet [--small]
    uv run python services/documents-service/scripts/make_loan_packet.py --check

The packet is one PDF holding a promissory note, a deed of trust, a guarantee with a handwritten date, a closing
disclosure, six monthly bank statements, two pay stubs, a W-2 and an appraisal summary, for one invented bank and two
invented borrowers. Each field's page is recorded when the field is drawn, so the ground truth cannot disagree with
the PDF. The clean PDF is then degraded to fax quality: drawn at 200 dpi in grayscale, turned a little, speckled, and
a few pages faded. Everything random comes from one seed, so a rebuild is byte for byte the same.

`truth.json` (tests/fixtures/loan_packet) is committed so a reader sees the answer key without running anything;
`--check` and the tests fail when it no longer matches what this script draws. The PDF is never committed: it is
tens of megabytes, and the measurement (`measure_loan_packet.py`, `make docs-accuracy`) makes it at run time.

Every name, number and address is invented. The note says $412,500 while the closing disclosure says $415,200, on
purpose: a later check across documents should flag it."""

from __future__ import annotations

import argparse
import io
import json
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pdfplumber
from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

SEED = 20261202
TRUTH = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "loan_packet" / "truth.json"
W, H = LETTER
MARGIN = 54.0
LINE = 13.0
FAX_DPI = 200
SPECKLES = 1500
# The reader refuses a file over 50 MB (ops_ingest MAX_FILE_BYTES); quality 25 keeps 201 dense pages near 48 MB.
JPEG_QUALITY = 25
READER_LIMIT = 50 * 1024 * 1024
# A fixed date: Pillow stamps the current time otherwise, and every rebuild would change the packet.
FIXED = time.gmtime(1796169600)  # 2026-12-02
BANNER = "SYNTHETIC TEST DOCUMENT - FICTIONAL BANK, PEOPLE AND ACCOUNTS"

BANK = "Harborline Community Bank"
# The line a fax machine prints across the top of each page; `{page}` is the page number.
FAX_HEADER = f"FROM: {BANK} LOAN OPS  FAX 503-555-0170   PAGE {{page:03d}}"
BANK_ADDRESS = "1200 Quayside Avenue, Port Calder, OR 97399"
BORROWER_1 = "Renata Vasquez"
BORROWER_2 = "Owen Achebe"
BORROWERS = f"{BORROWER_1} and {BORROWER_2}"
LOAN_NO = "HCB-2026-04417"
PROPERTY = "418 Larkspur Lane, Port Calder, OR 97399"
NOTE_AMOUNT = 412500.00
# The closing disclosure disagrees with the note on purpose (see the module docstring).
CD_AMOUNT = 415200.00
EMPLOYER = "Tidewater Marine Supply Co"


def money(v: float) -> str:
    return f"${v:,.2f}"


def mdy(d: date) -> str:
    return d.strftime("%m/%d/%Y")


# The lending document types this packet needs and the product does not ship. They live here, in the fixture, and are
# sent inline as an extraction's `fields`; product types for lending are a separate change. `fieldsFrom` names a
# seeded product type whose fields are used instead (bank statements). `many` reads one record per document of the kind.
def _f(key: str, label: str, kind: str = "text", description: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "type": kind, **({"description": description} if description else {})}


TYPES: dict[str, dict[str, Any]] = {
    "promissory_note": {
        "label": "Promissory note",
        "many": False,
        "fields": [
            _f("loan_number", "Loan number"),
            _f("borrowers", "Borrowers", description="Every borrower's name, as the note lists them"),
            _f("lender", "Lender"),
            _f("principal_amount", "Principal amount", "money"),
            _f("interest_rate", "Interest rate", description="The yearly rate as printed, with the percent sign"),
            _f("note_date", "Note date", "date"),
            _f("maturity_date", "Maturity date", "date"),
            _f("monthly_payment", "Monthly payment", "money"),
            _f("property_address", "Property address"),
        ],
    },
    "deed_of_trust": {
        "label": "Deed of trust",
        "many": False,
        "fields": [
            _f("loan_number", "Loan number"),
            _f("trustor", "Trustor", description="The borrowers who grant the deed"),
            _f("beneficiary", "Beneficiary", description="The lender"),
            _f("trustee", "Trustee"),
            _f("parcel_number", "Assessor's parcel number"),
            _f("property_address", "Property address"),
            _f("secured_amount", "Secured amount", "money"),
            _f("deed_date", "Deed date", "date"),
        ],
    },
    "guarantee": {
        "label": "Guarantee",
        "many": False,
        "fields": [
            _f("loan_number", "Loan number"),
            _f("guarantor", "Guarantor"),
            _f("guaranteed_amount", "Guaranteed amount", "money"),
            _f("signed_date", "Date signed", "date", "The date the guarantor wrote by hand beside the signature"),
        ],
    },
    "closing_disclosure": {
        "label": "Closing disclosure",
        "many": False,
        "fields": [
            # The disclosure prints "Loan Number: ..." in a table cell, and the model copies the label with the value.
            {**_f("loan_number", "Loan number"), "clean": ["stripLabel"]},
            _f("loan_amount", "Loan amount", "money"),
            {**_f("interest_rate", "Interest rate"), "clean": ["stripLabel"]},
            _f("monthly_principal_interest", "Monthly principal and interest", "money"),
            _f("closing_date", "Closing date", "date"),
            _f("cash_to_close", "Cash to close", "money"),
        ],
    },
    # The seeded product type's own fields, read from its newest version at run time and sent with `many`: a read by
    # the type itself takes the type's `many: false` and could return one of the six statements at most.
    "bank_statement": {"label": "Bank statement", "many": True, "fieldsFrom": "bank_statement"},
    "pay_stub": {
        "label": "Pay stub",
        "many": True,
        "fields": [
            _f("employee_name", "Employee"),
            _f("employer", "Employer"),
            _f("pay_period_end", "Pay period end", "date"),
            _f("pay_date", "Pay date", "date"),
            _f("gross_pay", "Gross pay this period", "money"),
            _f("net_pay", "Net pay this period", "money"),
            _f("ytd_gross", "Year-to-date gross", "money"),
        ],
    },
    "w2": {
        "label": "W-2",
        "many": False,
        "fields": [
            _f("employee_name", "Employee"),
            _f("employer_name", "Employer"),
            _f("employer_ein", "Employer identification number"),
            _f("tax_year", "Tax year"),
            _f("wages", "Wages, tips, other compensation (box 1)", "money"),
            _f("federal_tax_withheld", "Federal income tax withheld (box 2)", "money"),
        ],
    },
    "appraisal": {
        "label": "Appraisal summary",
        "many": False,
        "fields": [
            _f("property_address", "Property address"),
            _f("borrower", "Borrower"),
            _f("appraised_value", "Appraised value", "money"),
            _f("effective_date", "Effective date", "date"),
            _f("appraiser", "Appraiser"),
        ],
    },
}

# Pages each document fills at full size; --small draws each at its least, for tests.
FULL_PAGES = {"note": 10, "deed": 50, "guarantee": 6, "cd": 5, "statement": 11, "appraisal": 56}

LEGAL = [
    "Borrower shall pay when due the principal of, and interest on, the debt evidenced by the Note and any prepayment",
    "and late charges due under the Note. Payments shall be made in U.S. currency at the place the Lender designates",
    "in writing. Lender may return any payment or partial payment if it is insufficient to bring the Loan current.",
    "Borrower shall keep the improvements now existing or hereafter erected on the Property insured against loss by",
    "fire, hazards included within the term extended coverage, and any other hazards for which Lender requires",
    "insurance. Borrower shall occupy, establish and use the Property as Borrower's principal residence within sixty",
    "days after the execution of this Security Instrument. Borrower shall not destroy, damage or impair the Property.",
    "If Borrower fails to perform the covenants and agreements contained in this Security Instrument, Lender may do",
    "and pay for whatever is reasonable or appropriate to protect Lender's interest in the Property and rights under",
    "this Security Instrument, including protecting or assessing the value of the Property and securing the Property.",
    "All notices given by Borrower or Lender in connection with this Security Instrument must be in writing. Any",
    "notice to Borrower shall be deemed to have been given when mailed by first class mail or actually delivered.",
    "This Security Instrument shall be governed by federal law and the law of the jurisdiction in which the Property",
    "is located. Each provision is severable; if any provision conflicts with applicable law, the rest remain valid.",
]
APPRAISAL = [
    "The subject neighborhood is a stable residential area of single family homes built between 1968 and 1994.",
    "Marketing time for comparable homes ranges from 21 to 60 days; no concessions above two percent were found.",
    "The site is a level interior lot with public water, sewer and electricity, and typical easements for utilities.",
    "Improvements are in average condition with an updated kitchen; no functional or external obsolescence noted.",
    "The sales comparison approach is given most weight; the cost approach supports the indicated value range.",
    "Adjustments reflect differences in living area, garage stalls, lot size and condition at the date of sale.",
]
MERCHANTS = [
    "Pacific Grocers #212",
    "Port Calder Utilities",
    "Calder Fuel Stop",
    "Bayside Pharmacy",
    "Northwind Telecom",
    "Larkspur Hardware",
    "Quayside Cafe",
    "Seaward Insurance",
    "Driftwood Books",
    "Tidewater Marine Supply Payroll",
    "Harborline ATM Withdrawal",
    "Online Transfer to Savings",
]


@dataclass
class Doc:
    type: str
    id: str
    first: int = 0
    last: int = 0
    fields: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])


class Writer:
    """A canvas with a line cursor that records, as it draws, the page each field lands on. `header` is the line
    printed across the top of each page (`{page}` is its number), or None for none."""

    def __init__(self, header: str | None = FAX_HEADER) -> None:
        self.header = header
        self.buf = io.BytesIO()
        self.c = Canvas(self.buf, pagesize=LETTER, pageCompression=1, invariant=1)
        self.page = 0
        self.y = 0.0
        self.docs: list[Doc] = []
        self.doc: Doc | None = None

    def start(self, kind: str, ident: str) -> None:
        if self.page:
            self.c.showPage()
        self.doc = Doc(kind, ident)
        self.docs.append(self.doc)
        self._open_page()
        self.doc.first = self.page

    def _open_page(self) -> None:
        self.page += 1
        self.y = H - MARGIN
        self.c.setFont("Helvetica", 7)
        if self.header:
            self.c.drawString(MARGIN, H - 30, self.header.format(page=self.page))
        self.c.drawString(MARGIN, 24, BANNER)
        self.c.setFont("Helvetica", 10)
        assert self.doc is not None
        self.doc.last = self.page

    def new_page(self) -> None:
        self.c.showPage()
        self._open_page()

    def room(self, lines: int = 1) -> None:
        if self.y - lines * LINE < MARGIN + 20:
            self.new_page()

    def text(self, s: str, *, size: float = 10, bold: bool = False, x: float = MARGIN) -> None:
        self.room()
        self.c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        self.c.drawString(x, self.y, s)
        self.y -= LINE + (size - 10)

    def gap(self, n: float = 1) -> None:
        self.y -= LINE * n

    def value(self, key: str, label: str, shown: str, *, expected: str | None = None) -> None:
        """Draws `label: shown` and records the field with the page it was drawn on."""
        self.text(f"{label}: {shown}")
        self.record(key, expected if expected is not None else shown)

    def record(self, key: str, value: str) -> None:
        assert self.doc is not None
        self.doc.fields.append({"field": key, "value": value, "page": self.page})

    def handwritten(self, key: str, label: str, shown: str, rng: random.Random) -> None:
        """A printed label and a value drawn letter by letter, each tilted and shifted a little, like a pen."""
        self.room(2)
        self.c.setFont("Helvetica", 10)
        self.c.drawString(MARGIN, self.y, f"{label}:")
        x = MARGIN + 70
        for ch in shown:
            self.c.saveState()
            self.c.translate(x, self.y + rng.uniform(-2.5, 2.5))
            self.c.rotate(rng.uniform(-9, 9))
            self.c.setFont("Times-Italic", rng.uniform(13, 16))
            self.c.drawString(0, 0, ch)
            self.c.restoreState()
            x += rng.uniform(8.5, 10.5)
        self.y -= LINE * 2
        self.record(key, shown)

    def row(self, cells: list[str], widths: list[float], *, bold: bool = False) -> None:
        self.room()
        self.c.setFont("Helvetica-Bold" if bold else "Helvetica", 9)
        x = MARGIN
        for cell, w in zip(cells, widths, strict=True):
            self.c.drawString(x, self.y, cell)
            x += w
        self.y -= LINE - 1

    def fill_to(self, pages: int, paragraphs: list[str], rng: random.Random) -> None:
        """Boilerplate until the document holds `pages` pages, ending on a fresh page for what follows."""
        assert self.doc is not None
        while self.page - self.doc.first + 1 < pages:
            for _ in range(4):
                self.text(rng.choice(paragraphs), size=9)
            self.gap(0.5)
        self.new_page()

    def pdf(self) -> bytes:
        self.c.showPage()
        self.c.save()
        return self.buf.getvalue()


def _note(w: Writer, rng: random.Random, pages: int) -> None:
    w.start("promissory_note", "note")
    w.text("PROMISSORY NOTE", size=14, bold=True)
    w.gap()
    w.value("loan_number", "Loan Number", LOAN_NO)
    w.value("note_date", "Note Date", mdy(date(2026, 11, 20)))
    w.value("property_address", "Property Address", PROPERTY)
    w.gap()
    w.text("1. BORROWER'S PROMISE TO PAY")
    w.value("principal_amount", "Principal amount", money(NOTE_AMOUNT))
    w.value("lender", "Payable to the order of the Lender", BANK)
    w.value("interest_rate", "2. INTEREST. Yearly rate", "6.375%")
    w.value("monthly_payment", "3. PAYMENTS. Monthly payment", money(2573.42))
    w.value("maturity_date", "Maturity Date", mdy(date(2056, 12, 1)))
    w.fill_to(pages, LEGAL, rng)
    w.text("SIGNATURES OF BORROWERS", bold=True)
    w.value("borrowers", "Borrowers", BORROWERS)
    w.text("______________________________   ______________________________")


def _deed(w: Writer, rng: random.Random, pages: int) -> None:
    w.start("deed_of_trust", "deed")
    w.text("DEED OF TRUST", size=14, bold=True)
    w.text("Recording requested by and when recorded return to Harborline Community Bank, Loan Operations")
    w.gap()
    w.value("deed_date", "This Deed of Trust is made on", mdy(date(2026, 11, 20)))
    w.value("trustor", "Trustor", BORROWERS)
    w.value("beneficiary", "Beneficiary", BANK)
    w.value("trustee", "Trustee", "Calder County Title & Escrow Co")
    w.value("loan_number", "Loan Number", LOAN_NO)
    w.new_page()
    w.text("TRANSFER OF RIGHTS IN THE PROPERTY", bold=True)
    w.value("secured_amount", "This Security Instrument secures repayment of", money(NOTE_AMOUNT))
    w.value("property_address", "Property Address", PROPERTY)
    w.value("parcel_number", "Assessor's Parcel Number", "R-0418-2271-09")
    w.fill_to(pages, LEGAL, rng)
    w.text("ACKNOWLEDGMENT", bold=True)
    w.text("State of Oregon, County of Calder. Signed before me by the Trustors named above.")


def _guarantee(w: Writer, rng: random.Random, pages: int) -> None:
    w.start("guarantee", "guarantee")
    w.text("CONTINUING GUARANTY", size=14, bold=True)
    w.gap()
    w.value("loan_number", "Loan Number", LOAN_NO)
    w.value("guarantor", "Guarantor", "Marisol Vasquez-Lund")
    w.value("guaranteed_amount", "Amount guaranteed, not to exceed", money(150000.00))
    w.fill_to(pages, LEGAL, rng)
    w.text("GUARANTOR'S SIGNATURE", bold=True)
    w.text("______________________________")
    w.handwritten("signed_date", "Date", "11/19/2026", rng)


def _cd(w: Writer, rng: random.Random, pages: int) -> None:
    w.start("closing_disclosure", "cd")
    w.text("CLOSING DISCLOSURE", size=14, bold=True)
    w.value("closing_date", "Closing Date", mdy(date(2026, 11, 20)))
    w.value("loan_number", "Loan ID #", LOAN_NO)
    w.gap()
    w.text("Loan Terms", bold=True)
    w.value("loan_amount", "Loan Amount", money(CD_AMOUNT))
    w.value("interest_rate", "Interest Rate", "6.375%")
    w.value("monthly_principal_interest", "Monthly Principal & Interest", money(2590.26))
    w.new_page()
    w.text("Costs at Closing", bold=True)
    w.value("cash_to_close", "Cash to Close", money(91482.17))
    w.fill_to(pages, LEGAL, rng)
    w.text("Confirm Receipt", bold=True)


def _statement(w: Writer, rng: random.Random, n: int, start: date, *, opening: float, pages: int) -> float:
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    w.start("bank_statement", f"statement-{n}")
    w.text(BANK.upper(), size=13, bold=True)
    w.text(BANK_ADDRESS, size=8)
    w.gap()
    w.value("account_holder", "Account holder", BORROWER_1)
    w.value("account_last4", "Account number", "XXXX-XXXX-2281", expected="2281")
    w.value("period_start", "Statement period from", mdy(start))
    w.value("period_end", "Statement period to", mdy(end))
    w.value("opening_balance", "Opening balance", money(opening))
    w.gap()
    widths = [70.0, 250.0, 90.0, 90.0]
    w.row(["Date", "Description", "Amount", "Balance"], widths, bold=True)
    balance = opening
    rows_per_page = int((H - 2 * MARGIN - 40) / (LINE - 1))
    count = max(12, rows_per_page * pages - 30)
    days = (end - start).days
    for i in range(count):
        day = start + timedelta(days=min(days, i * days // count))
        merchant = rng.choice(MERCHANTS)
        amount = round(rng.uniform(1800, 3200), 2) if "Payroll" in merchant else -round(rng.uniform(3, 240), 2)
        balance = round(balance + amount, 2)
        w.row([mdy(day), merchant, f"{amount:,.2f}", f"{balance:,.2f}"], widths)
    w.gap()
    w.value("closing_balance", "Closing balance", money(balance))
    return balance


def _stub(w: Writer, n: int, end: date, ytd: float) -> None:
    w.start("pay_stub", f"stub-{n}")
    w.text(f"{EMPLOYER.upper()} - EARNINGS STATEMENT", size=12, bold=True)
    w.value("employer", "Employer", EMPLOYER)
    w.value("employee_name", "Employee", BORROWER_1)
    w.value("pay_period_end", "Pay period ending", mdy(end))
    w.value("pay_date", "Pay date", mdy(end + timedelta(days=5)))
    w.gap()
    w.value("gross_pay", "Gross pay this period", money(4615.38))
    w.text(f"Federal tax withheld: {money(612.40)}   Social security: {money(286.15)}   Medicare: {money(66.92)}")
    w.value("net_pay", "Net pay", money(3649.91))
    w.value("ytd_gross", "Year to date gross", money(ytd))


def _w2(w: Writer) -> None:
    w.start("w2", "w2")
    w.text("Form W-2 Wage and Tax Statement", size=13, bold=True)
    w.value("tax_year", "Tax year", "2025")
    w.value("employer_ein", "b Employer identification number (EIN)", "93-4417206")
    w.value("employer_name", "c Employer's name", EMPLOYER)
    w.value("employee_name", "e Employee's name", BORROWER_1)
    w.value("wages", "1 Wages, tips, other compensation", money(118400.00))
    w.value("federal_tax_withheld", "2 Federal income tax withheld", money(15921.60))
    w.text(f"3 Social security wages {money(118400.00)}    5 Medicare wages {money(118400.00)}")


def _appraisal(w: Writer, rng: random.Random, pages: int) -> None:
    w.start("appraisal", "appraisal")
    w.text("UNIFORM RESIDENTIAL APPRAISAL REPORT - SUMMARY", size=13, bold=True)
    w.value("property_address", "Property Address", PROPERTY)
    w.value("borrower", "Borrower", BORROWER_1)
    w.text(f"Lender/Client: {BANK}")
    w.gap()
    w.value("appraised_value", "Indicated value by sales comparison approach", money(530000.00))
    w.fill_to(pages, APPRAISAL, rng)
    w.text("APPRAISER'S CERTIFICATION", bold=True)
    w.value("effective_date", "Effective date of appraisal", mdy(date(2026, 10, 30)))
    w.value(
        "appraiser", "Appraiser", "Desmond Okoro-Hale, Certified Residential Appraiser", expected="Desmond Okoro-Hale"
    )


@dataclass
class Packet:
    pdf: bytes
    truth: dict[str, Any]


def _routing_sheet(w: Writer) -> None:
    """A last page that names no loan document, which a split answers as of no known type."""
    w.start("unknown", "routing_sheet")
    w.text("ROUTING SHEET - DOCUMENT TYPE NOT STATED", size=13, bold=True)
    w.text("Hold for the loan officer. This sheet does not name a loan document.")


def build(seed: int = SEED, *, small: bool = False, cover: bool = False) -> Packet:
    """The clean PDF and its ground truth: every field with its value and the page it was drawn on. `cover` ends the
    packet with a routing sheet of no known type, which only the workflow use case that holds a notice for a person
    reads; the committed truth and the rules for the loan packet are those of the packet without it."""
    rng = random.Random(seed)
    pages = {k: (1 if small else v) for k, v in FULL_PAGES.items()}
    w = Writer()
    _note(w, rng, pages["note"])
    _deed(w, rng, pages["deed"])
    _guarantee(w, rng, pages["guarantee"])
    _cd(w, rng, pages["cd"])
    balance = 8214.55
    for n, month in enumerate(range(5, 11), start=1):
        balance = _statement(w, rng, n, date(2026, month, 1), opening=balance, pages=pages["statement"])
    _stub(w, 1, date(2026, 10, 15), 87692.22)
    _stub(w, 2, date(2026, 10, 31), 92307.60)
    _w2(w)
    _appraisal(w, rng, pages["appraisal"])
    if cover:
        _routing_sheet(w)
    pdf = w.pdf()
    total = w.page
    fax = degradation(seed, total)
    docs = [{"id": d.id, "type": d.type, "pages": [d.first, d.last], "fields": d.fields} for d in w.docs]
    truth = {"seed": seed, "small": small, "pages": total, "fax": fax, "types": TYPES, "documents": docs}
    return Packet(pdf, truth)


def degradation(seed: int, pages: int) -> dict[str, Any]:
    """Which pages are faded and how far each page is turned: part of the truth, so a report can name them."""
    rng = random.Random(seed + 1)
    faint = sorted(rng.sample(range(1, pages + 1), k=min(pages, max(1, pages // 40))))
    skew = {str(n): round(rng.uniform(-1.6, 1.6), 2) for n in range(1, pages + 1)}
    return {"dpi": FAX_DPI, "faint": faint, "skewDegrees": skew}


def _speckle(img: Image.Image, rng: random.Random) -> None:
    """Sparse dark dots and a few streaks, placed by the seeded generator (Pillow's own noise is not seeded). Few
    enough that the JPEG pages stay small: noise on every pixel makes a packet of 90 MB."""
    draw = ImageDraw.Draw(img)
    width, height = img.size
    for _ in range(SPECKLES):
        x, y = rng.randrange(width), rng.randrange(height)
        r = rng.choice((0, 0, 1, 1, 2))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=rng.randrange(40, 140))
    for _ in range(rng.randrange(0, 3)):
        y = rng.randrange(height)
        draw.line((0, y, width, y), fill=rng.randrange(150, 210), width=1)


def _fade(img: Image.Image) -> Image.Image:
    """A faded page: every gray moved toward white, so the darkest ink prints at about 60 percent."""
    return Image.blend(img, Image.new("L", img.size, 255), 0.59)


def fax(pdf: bytes, truth: dict[str, Any]) -> bytes:
    """The clean PDF as a fax arrives: each page a grayscale picture at 200 dpi, turned, speckled, some faded; no
    text layer, so only OCR can read it."""
    rng = random.Random(truth["seed"] + 2)
    fx = truth["fax"]
    pages: list[Image.Image] = []
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        for n, page in enumerate(doc.pages, start=1):
            img: Image.Image = page.to_image(resolution=fx["dpi"]).original.convert("L")
            img = img.rotate(fx["skewDegrees"][str(n)], resample=Image.Resampling.BILINEAR, fillcolor=255)
            _speckle(img, rng)
            img = img.filter(ImageFilter.GaussianBlur(0.5))
            if n in fx["faint"]:
                img = _fade(img)
            pages.append(img)
    out = io.BytesIO()
    # Pillow writes each grayscale page as a JPEG; the fixed dates keep a rebuild byte for byte the same.
    pages[0].save(
        out,
        "PDF",
        save_all=True,
        append_images=pages[1:],
        resolution=float(fx["dpi"]),
        quality=JPEG_QUALITY,
        creationDate=FIXED,
        modDate=FIXED,
    )
    data = out.getvalue()
    if len(data) > READER_LIMIT:
        raise SystemExit(f"packet is {len(data)} bytes; the reader refuses files over {READER_LIMIT}")
    return data


def truth_text(truth: dict[str, Any]) -> str:
    return json.dumps(truth, indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, help="folder for packet.pdf, packet-clean.pdf and truth.json")
    p.add_argument("--small", action="store_true", help="one page per document, for tests")
    p.add_argument("--seed", type=int, default=SEED)
    p.add_argument("--write-truth", action="store_true", help="rewrite the committed truth.json")
    p.add_argument("--check", action="store_true", help="fail when the committed truth.json is out of date")
    a = p.parse_args(argv)
    packet = build(a.seed, small=a.small)
    text = truth_text(packet.truth)
    if a.check:
        if not TRUTH.is_file() or TRUTH.read_text() != text:
            print(f"loan packet: {TRUTH} is out of date; run {Path(__file__).name} --write-truth and commit it")
            return 1
        print(f"loan packet: truth.json matches the generator ({packet.truth['pages']} pages)")
        return 0
    if a.write_truth:
        TRUTH.parent.mkdir(parents=True, exist_ok=True)
        TRUTH.write_text(text)
        print(f"loan packet: wrote {TRUTH}")
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "packet-clean.pdf").write_bytes(packet.pdf)
        (a.out / "packet.pdf").write_bytes(fax(packet.pdf, packet.truth))
        (a.out / "truth.json").write_text(text)
        size = (a.out / "packet.pdf").stat().st_size
        print(f"loan packet: {packet.truth['pages']} pages, {size / 1e6:.1f} MB fax copy in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
