# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Writes the fixture files next to this script. Run with `uv run python tests/fixtures/build_fixtures.py`.

The files are checked in; this script records how they were made so they can be rebuilt.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.utils import ImageReader, simpleSplit  # pyright: ignore[reportUnknownVariableType]
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

HERE = Path(__file__).parent


def policy_pdf() -> None:
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(HERE / "policy.pdf"), pagesize=A4, title="Card Fees Policy")
    table = Table(
        [
            ["Card", "Annual fee", "Foreign transaction fee"],
            ["Classic", "$0", "3%"],
            ["Gold", "$95", "2%"],
            ["Platinum", "$450", "0%"],
        ]
    )
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    story: list[Flowable] = [
        Paragraph("Card Fees Policy", styles["Title"]),
        Paragraph("1 Annual fees", styles["Heading1"]),
        Paragraph(
            "Annual fees are charged on the account opening date and on each anniversary. "
            "A fee is refunded in full when the card is closed within 30 days of the charge.",
            styles["BodyText"],
        ),
        Spacer(1, 12),
        Paragraph("Table 1 Annual fees by card", styles["BodyText"]),
        table,
        PageBreak(),
        Paragraph("2 Late payment", styles["Heading1"]),
        Paragraph(
            "A late payment fee of $25 applies when the minimum payment is not received by the due date. "
            "The fee is waived once in any twelve-month period on request.",
            styles["BodyText"],
        ),
    ]
    doc.build(story)


def scanned_pdf() -> None:
    image = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=56)
    draw.text((100, 200), "LATE PAYMENT FEE", fill="black", font=font)
    draw.text((100, 300), "The fee is 25 dollars.", fill="black", font=font)
    image.save(HERE / "scanned.pdf", "PDF", resolution=150.0)


# A made-up enrolment form's labels and values, shared by the form, half-scan and image fixtures.
FORM = [
    ("form_id", "Form ID", "WX-4471-B"),
    ("full_name", "Full name", "Marisol Okonkwo-Reyes"),
    ("date_of_birth", "Date of birth", "1987-03-14"),
    ("policy_number", "Policy number", "PL-90385217"),
    ("phone", "Phone", "+1 415 555 0142"),
    ("email", "Email", "m.okonkwo@example.org"),
    ("received_date", "Received date", "2026-02-19"),
]


def _printed(lines: list[str], size: tuple[int, int], *, font_size: int, top: int = 40) -> Image.Image:
    """Lines drawn as a greyscale picture, standing in for a scanned page."""
    image = Image.new("L", size, 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=font_size)
    for i, line in enumerate(lines):
        draw.text((60, top + i * round(font_size * 1.8)), line, fill=0, font=font)
    return image


def half_scan_pdf() -> None:
    """Four values in the text layer and three more only as pixels: a picture covering a quarter of the page."""
    canvas = Canvas(str(HERE / "half_scan.pdf"), pagesize=LETTER)
    _, height = LETTER
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawString(50, height - 60, "Member enrolment form")
    canvas.setFont("Helvetica", 10)
    for i, (_, label, value) in enumerate(FORM[:4]):
        canvas.drawString(50, height - 110 - i * 24, f"{label}: {value}")
    strip = _printed([f"{label}: {value}" for _, label, value in FORM[4:]], (1275, 417), font_size=30)
    canvas.drawImage(ImageReader(strip), 0, height - 430, width=612, height=200)  # pyright: ignore[reportUnknownMemberType]
    canvas.showPage()
    canvas.save()


def small_picture_pdf() -> None:
    """A text page with a small picture (a logo-sized 10% of the page) that must not start OCR."""
    canvas = Canvas(str(HERE / "small_picture.pdf"), pagesize=LETTER)
    _, height = LETTER
    canvas.setFont("Helvetica", 10)
    canvas.drawString(50, height - 300, "Branch opening hours are nine to five on weekdays.")
    logo = _printed(["HARBOR"], (400, 300), font_size=60, top=100)
    canvas.drawImage(ImageReader(logo), 50, height - 260, width=220, height=220)  # pyright: ignore[reportUnknownMemberType]
    canvas.showPage()
    canvas.save()


def form_pdf() -> None:
    """A fillable form: labels in the text layer, typed values only in the form's fields."""
    canvas = Canvas(str(HERE / "form.pdf"), pagesize=LETTER)
    _, height = LETTER
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawString(50, height - 60, "Member enrolment form")
    canvas.setFont("Helvetica", 10)
    y = round(height) - 110
    for name, label, value in FORM:
        canvas.drawString(50, y + 4, f"{label}:")
        canvas.acroForm.textfield(name=name, value=value, x=160, y=y, width=240, height=16, fontSize=10)  # pyright: ignore[reportUnknownMemberType]
        y -= 24
    canvas.drawString(50, y + 4, "Consent:")
    canvas.acroForm.checkbox(name="consent", checked=True, x=160, y=y, size=14)  # pyright: ignore[reportUnknownMemberType]
    canvas.showPage()
    canvas.save()


def scan_images() -> None:
    """A photographed page as PNG, and a two-page TIFF scan."""
    lines = [f"{label}: {value}" for _, label, value in FORM]
    _printed(lines, (1275, 700), font_size=30).save(HERE / "scan.png")
    first = _printed(lines[:4], (1275, 500), font_size=30)
    second = _printed(["Second page", *lines[4:]], (1275, 500), font_size=30)
    first.save(HERE / "scan.tiff", save_all=True, append_images=[second], compression="tiff_deflate")


def procedures_docx() -> None:
    doc = Document()
    doc.core_properties.title = "Complaint Handling Procedure"
    doc.add_heading("Complaint Handling Procedure", level=0)
    doc.add_heading("1 Receiving a complaint", level=1)
    doc.add_paragraph("Log every complaint in the case system on the day it arrives.")
    doc.add_heading("1.1 Acknowledgement", level=2)
    doc.add_paragraph("Send an acknowledgement within two business days.")
    table = doc.add_table(rows=3, cols=2)
    for r, (a, b) in enumerate(
        [("Channel", "Acknowledge within"), ("Email", "2 business days"), ("Letter", "5 business days")]
    ):
        table.cell(r, 0).text = a
        table.cell(r, 1).text = b
    doc.add_heading("2 Escalation", level=1)
    doc.add_paragraph("Escalate to the complaints team when the customer asks for it.")
    doc.save(str(HERE / "procedures.docx"))


def fees_xlsx() -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Fees"
    ws.append(["Product", "Balance band", "Monthly fee", "Internal note"])
    ws.append(["Everyday Account", "<= $250,000", 5.0, "legacy pricing"])
    ws.append(["Everyday Account", "$250,001 - $1,000,000", 0.0, "waived"])
    ws.append(["Premier Account", "over $1,000,000", 0.0, "relationship"])
    ws.append(["Saver Account", "any balance", 2.5, "review 2027"])
    wb.properties.title = "Account fee schedule"
    wb.save(HERE / "fees.xlsx")


# A made-up freight tariff list: one ruled table that runs over two pages, its heading row drawn on page one only.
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
TARIFF_COLUMNS = [72, 252, 402, 522]
TARIFF_ROW_HEIGHT = 22


def _ruled_rows(canvas: Canvas, rows: list[list[str]], top: float) -> None:
    """Rows drawn as a ruled grid at the tariff's column positions, the first row's top edge at `top`."""
    edges = [top - i * TARIFF_ROW_HEIGHT for i in range(len(rows) + 1)]
    canvas.grid(TARIFF_COLUMNS, edges)  # pyright: ignore[reportUnknownMemberType]
    canvas.setFont("Helvetica", 10)
    for row, edge in zip(rows, edges, strict=False):
        for text, x in zip(row, TARIFF_COLUMNS, strict=False):
            canvas.drawString(x + 6, edge - 15, text)


# The bottom margin of a page, in points: a table that fills its page stops here.
PAGE_FOOT = 72


def tariff_continued_pdf() -> None:
    """A table continued on page two without its heading row: it starts under the tariff's conditions, runs down to
    the foot of page one, and goes on at the top of page two with the same columns and nothing else on that page."""
    canvas = Canvas(str(HERE / "tariff_continued.pdf"), pagesize=LETTER)
    _, height = LETTER
    canvas.setFont("Helvetica", 10)
    canvas.drawString(72, height - 80, "Fees per consignment from 1 January 2026, by lane and weight band.")
    y = height - 110
    for condition in TARIFF_CONDITIONS:
        for line in cast(list[str], simpleSplit(condition, "Helvetica", 10, 450)):
            canvas.drawString(72, y, line)
            y -= 14
        y -= 10
    rows = [TARIFF_HEADINGS, *TARIFF_PAGE_ONE]
    _ruled_rows(canvas, rows, PAGE_FOOT + len(rows) * TARIFF_ROW_HEIGHT)
    canvas.showPage()
    _ruled_rows(canvas, TARIFF_PAGE_TWO, height - 72)
    canvas.showPage()
    canvas.save()


# A made-up clinical guideline set in two columns: each string is one column, wrapped to the column's width.
GUIDELINE_LEFT = (
    "Review every adult with asthma at least once a year, and within two working days of any emergency attendance. "
    "At each review check inhaler technique by asking the patient to demonstrate it, record peak flow against their "
    "personal best, and ask how many reliever doses they used in the past week. "
    "Step treatment up when a reliever is needed on three or more days a week."
)
GUIDELINE_RIGHT = (
    "Step treatment down only after three months of stable control, one change at a time. "
    "Give every patient a written action plan that states when to increase treatment and when to call for help. "
    "Refer to a specialist clinic when control stays poor after two step changes or after any admission to "
    "intensive care."
)


def two_column_pdf() -> None:
    """One page of prose in two columns with a 36 point gutter, the lines of both columns on the same baselines."""
    canvas = Canvas(str(HERE / "two_column.pdf"), pagesize=LETTER)
    _, height = LETTER
    canvas.setFont("Helvetica", 10)
    for x, text in ((54, GUIDELINE_LEFT), (324, GUIDELINE_RIGHT)):
        lines = cast(list[str], simpleSplit(text, "Helvetica", 10, 234))
        for i, line in enumerate(lines):
            canvas.drawString(x, height - 90 - i * 12, line)
    canvas.showPage()
    canvas.save()


RUNNING_HEADER = "Northgate Freight tariff 2026"
# A made-up carrier's tariff conditions, one page each, under the same line at the top of every page.
TARIFF_CONDITIONS = [
    "Fees are charged per consignment on the greater of the actual weight and the volumetric weight. "
    "Volumetric weight is the consignment's volume in cubic metres multiplied by 333 kilograms.",
    "A fuel surcharge is set on the first working day of each month from the published diesel index. "
    "The surcharge applies to the lane fee only, never to customs or handling charges.",
    "Collections booked after 14:00 move on the next working day. "
    "A failed collection caused by the sender is charged at half the lane fee.",
    "Claims for loss or damage are made in writing within seven days of delivery. "
    "Liability is limited to the declared value unless extra cover was bought at booking.",
]


def running_header_pdf() -> None:
    """Four pages of different body text, each with the same running header drawn at its top."""
    styles = getSampleStyleSheet()

    def header(canvas: Canvas, doc: object) -> None:
        del doc
        canvas.setFont("Helvetica", 9)
        canvas.drawString(72, LETTER[1] - 40, RUNNING_HEADER)

    story: list[Flowable] = []
    for text in TARIFF_CONDITIONS:
        story.extend([Paragraph(text, styles["BodyText"]), PageBreak()])
    doc = SimpleDocTemplate(str(HERE / "running_header.pdf"), pagesize=LETTER)
    doc.build(story[:-1], onFirstPage=header, onLaterPages=header)


HTML = """<!doctype html>
<html><head><title>Replace a lost card | Help centre</title>
<script>window.analytics = {track: function(){}};</script>
<style>.nav{color:red}</style></head>
<body>
<header class="site-header"><a href="/">Home</a> <a href="/help">Help</a></header>
<nav class="main-nav"><ul><li>Accounts</li><li>Cards</li><li>Loans</li></ul></nav>
<div id="cookie-banner">We use cookies to improve your experience. Accept all cookies</div>
<main>
<article>
<h1>Replace a lost card</h1>
<p class="lead">Report a lost card straight away so nobody else can use it.</p>
<h2>Report it</h2>
<p>Call the card line or freeze the card in the app. A replacement arrives in five business days.</p>
<h2>Fees</h2>
<table><caption>Replacement fees</caption>
<tr><th>Card</th><th>Fee</th></tr>
<tr><td>Classic</td><td>$0</td></tr>
<tr><td>Gold</td><td>$10</td></tr>
</table>
<div class="share-buttons">Share on social media</div>
</article>
</main>
<aside class="sidebar">Related: Travel insurance</aside>
<footer class="site-footer">Copyright 2026 Harbor & Pine Bank. All rights reserved.</footer>
</body></html>
"""


def help_html() -> None:
    (HERE / "help.html").write_text(HTML, encoding="utf-8")


if __name__ == "__main__":
    policy_pdf()
    scanned_pdf()
    half_scan_pdf()
    small_picture_pdf()
    form_pdf()
    scan_images()
    procedures_docx()
    fees_xlsx()
    help_html()
    tariff_continued_pdf()
    two_column_pdf()
    running_header_pdf()
