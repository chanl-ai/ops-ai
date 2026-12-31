# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Writes the fixture files next to this script. Run with `uv run python tests/fixtures/build_fixtures.py`.

The files are checked in; this script records how they were made so they can be rebuilt.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
from pathlib import Path
from typing import Any, cast

from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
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


# Words a Word form keeps outside plain paragraphs: content controls (a block, an inline one, one in a table cell) and
# a text box, which Word writes twice, once for old readers in mc:Fallback.
_FORM = (
    "<w:sdt><w:sdtPr/><w:sdtContent><w:p><w:r><w:t>Risk owner: Treasury operations</w:t></w:r></w:p>"
    '</w:sdtContent></w:sdt><w:p><w:r><w:t xml:space="preserve">Approved by </w:t></w:r><w:sdt><w:sdtPr/>'
    "<w:sdtContent><w:r><w:t>J. Okafor</w:t></w:r></w:sdtContent></w:sdt></w:p><w:tbl><w:tr><w:tc><w:p><w:r>"
    "<w:t>Control</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Status</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc>"
    "<w:p><w:r><w:t>Dual approval</w:t></w:r></w:p></w:tc><w:tc><w:sdt><w:sdtPr/><w:sdtContent><w:p><w:r>"
    "<w:t>Effective</w:t></w:r></w:p></w:sdtContent></w:sdt></w:tc></w:tr></w:tbl>"
    '<w:p><w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
    '<mc:Choice Requires="wps"><w:drawing><wps:txbx xmlns:wps="http://schemas.microsoft.com/office/word/2010/'
    'wordprocessingShape"><w:txbxContent><w:p><w:r><w:t>Residual risk rating: Medium</w:t></w:r></w:p>'
    "</w:txbxContent></wps:txbx></w:drawing></mc:Choice><mc:Fallback><w:pict><v:textbox "
    'xmlns:v="urn:schemas-microsoft-com:vml"><w:txbxContent><w:p><w:r><w:t>Residual risk rating: Medium</w:t>'
    "</w:r></w:p></w:txbxContent></v:textbox></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"
)
_MACRO_TYPES = {
    "wordprocessingml.document": b"application/vnd.ms-word.document.macroEnabled.main+xml",
    "spreadsheetml.sheet": b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    "presentationml.presentation": b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
}


# Text only the macro holds, so a test can tell whether any of it reached what a reader returns.
MACRO_MARKER = "MACRO-SOURCE-MUST-NOT-BE-READ"
_END, _FAT, _NONE = 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF


def compound(streams: dict[str, bytes]) -> bytes:
    """An OLE compound file ([MS-CFB], 512-byte sectors) holding `streams`; "A/b" is stream b in storage A. Every
    stream is padded to 4096 bytes, so none needs the mini stream."""
    entries: list[dict[str, Any]] = [{"name": "Root Entry", "kind": 5, "kids": [], "data": b""}]
    storages: dict[str, int] = {"": 0}
    for path, data in streams.items():
        parent, _, name = path.rpartition("/")
        if parent not in storages:
            storages[parent] = len(entries)
            entries[0]["kids"].append(len(entries))
            entries.append({"name": parent, "kind": 1, "kids": [], "data": b""})
        entries[storages[parent]]["kids"].append(len(entries))
        entries.append({"name": name, "kind": 2, "kids": [], "data": data.ljust(4096, b"\0")})

    def tree(ids: list[int]) -> int:
        """The sibling tree of a storage's children, ordered as the format compares names: length, then upper case."""
        if not ids:
            return _NONE
        mid = len(ids) // 2
        entry = entries[ids[mid]]
        entry["left"], entry["right"] = tree(ids[:mid]), tree(ids[mid + 1 :])
        return ids[mid]

    for entry in entries:
        entry["child"] = tree(
            sorted(entry["kids"], key=lambda i: (len(entries[i]["name"]), entries[i]["name"].upper()))
        )

    dir_sectors = (len(entries) + 3) // 4
    fat = [_FAT]  # sector 0 is the FAT itself, then the directory, then each stream
    body = b""

    def chain(count: int) -> int:
        first = len(fat)
        fat.extend([*range(first + 1, first + count), _END])
        return first

    directory_at = chain(dir_sectors)
    for entry in entries:
        data = entry["data"]
        entry["start"] = chain((len(data) + 511) // 512) if data else (_END if entry["kind"] == 5 else 0)
        body += data.ljust((len(data) + 511) // 512 * 512, b"\0")
    assert len(fat) <= 128, "one FAT sector"
    directory = b""
    for entry in entries:
        name = entry["name"].encode("utf-16-le")
        directory += struct.pack(
            "<64sHBBIII16sIQQIQ", name, len(name) + 2, entry["kind"], 1, entry.get("left", _NONE),
            entry.get("right", _NONE), entry["child"], b"", 0, 0, 0, entry["start"], len(entry["data"]),
        )  # fmt: skip
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", b"", 0x3E, 3, 0xFFFE, 9, 6, b"", 0, 1,
        directory_at, 0, 4096, _END, 0, _END, 0,
    )  # fmt: skip
    difat = struct.pack("<109I", 0, *[_NONE] * 108)
    table = struct.pack("<128I", *fat, *[_NONE] * (128 - len(fat)))
    return header + difat + table + directory.ljust(dir_sectors * 512, b"\0") + body


def _vba_project() -> bytes:
    """A vbaProject.bin in the layout Office uses ([MS-OVBA]), written here because no library writes one: it holds
    one module's source, in an uncompressed chunk so the marker is in the part's bytes, and no compiled code."""
    source = f'Attribute VB_Name = "Module1"\r\nSub AutoOpen()\r\n    \' {MACRO_MARKER}\r\nEnd Sub\r\n'.encode()
    module = b"\x01" + struct.pack("<H", 0x3FFF) + source.ljust(4096, b" ")
    return compound(
        {
            "PROJECT": b'ID="{00000000-0000-0000-0000-000000000000}"\r\nModule=Module1\r\nName="VBAProject"\r\n',
            "VBA/_VBA_PROJECT": b"\xcc\x61\xff\xff\x00\x00\x00",
            "VBA/dir": b"\x01",
            "VBA/Module1": module,
        }
    )


# Where each macro-enabled kind keeps its macro part, and the part whose relationships name it.
_MACRO_HOMES = {
    "wordprocessingml.document": ("word", "document.xml"),
    "spreadsheetml.sheet": ("xl", "workbook.xml"),
    "presentationml.presentation": ("ppt", "presentation.xml"),
}


def _repack(data: bytes, *, body: str | None = None, macro: str | None = None) -> bytes:
    """An Office file with its Word body swapped for `body`, or made the macro-enabled kind: its main part typed as
    one and a vbaProject.bin part added."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for item in src.infolist():
            part = src.read(item.filename)
            if body is not None and item.filename == "word/document.xml":
                part = re.sub(rb"<w:body>.*<w:sectPr", f"<w:body>{body}<w:sectPr".encode(), part, flags=re.S)
            if macro is not None and item.filename == "[Content_Types].xml":
                plain = f"application/vnd.openxmlformats-officedocument.{macro}.main+xml".encode()
                part = part.replace(plain, _MACRO_TYPES[macro])
                folder = _MACRO_HOMES[macro][0]
                part = part.replace(
                    b"</Types>",
                    f'<Override PartName="/{folder}/vbaProject.bin" '
                    'ContentType="application/vnd.ms-office.vbaProject"/></Types>'.encode(),
                )
            if macro is not None:
                folder, main = _MACRO_HOMES[macro]
                if item.filename == f"{folder}/_rels/{main}.rels":
                    part = part.replace(
                        b"</Relationships>",
                        b'<Relationship Id="rIdVba" Target="vbaProject.bin" '
                        b'Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject"/></Relationships>',
                    )
            z.writestr(item.filename, part)
        if macro is not None:
            z.writestr(f"{_MACRO_HOMES[macro][0]}/vbaProject.bin", _vba_project())
    return out.getvalue()


def _saved(thing: Any) -> bytes:
    buf = io.BytesIO()
    thing.save(buf)
    return buf.getvalue()


def word_form() -> None:
    """A Word form. No Python library writes the old binary .doc, so risk_form_legacy.doc is the form saved by macOS:
    textutil -convert doc -output risk_form_legacy.doc risk_form.docx"""
    (HERE / "risk_form.docx").write_bytes(_repack(_saved(Document()), body=_FORM))


def macro_samples() -> None:
    """Macro-enabled Word, Excel and PowerPoint files (.docm, .xlsm, .pptm): the plain formats typed as macro-enabled,
    each with a macro part. locked_office.bin is what Office writes for any of them saved with a password: a compound
    file holding the encrypted package, here filled with stand-in bytes."""
    (HERE / "locked_office.bin").write_bytes(
        compound({"EncryptionInfo": b"\x04\x00\x04\x00\x40", "EncryptedPackage": bytes(range(256)) * 16})
    )
    memo = "<w:p><w:r><w:t>Escrow review: every release over $50,000 needs a second approver.</w:t></w:r></w:p>"
    (HERE / "escrow_memo.docm").write_bytes(_repack(_saved(Document()), body=memo, macro="wordprocessingml.document"))
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Rates"
    ws.append(["Product", "Rate"])
    ws.append(["Everyday chequing", "0.01%"])
    ws.append(["High-interest savings", "3.10%"])
    (HERE / "rates.xlsm").write_bytes(_repack(_saved(wb), macro="spreadsheetml.sheet"))
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    # python-pptx types placeholders as BaseShape, which has no text frame in its stubs.
    title: Any = slide.shapes.title
    body: Any = slide.placeholders[1]
    title.text_frame.text = "Branch pilot"
    body.text_frame.text = "Go-live in the second quarter"
    (HERE / "pilot_deck.pptm").write_bytes(_repack(_saved(deck), macro="presentationml.presentation"))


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
    word_form()
    macro_samples()
    tariff_continued_pdf()
    two_column_pdf()
    running_header_pdf()
