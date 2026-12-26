"""The two files of the masking use case (uc-1320), drawn as text-layer PDFs so no OCR runs: a clinic letter with a
phone number, a social security number and a plain sentence, and a freight invoice with a carrier and an account number
in a table. The same lines always give the same bytes. Run as a script, it writes both into the folder it is given,
for a layer that is not Python."""

from __future__ import annotations

import io
import sys
from pathlib import Path

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

# What a masking team must not read: the end of a phone number, a social security number and an account number.
PHONE, SSN, ACCOUNT = "555-0148", "123-45-6789", "000123456789"
REAL = (PHONE, SSN, ACCOUNT)
# A sentence that is not personal data, so it reads the same masked or not.
SENTENCE = "Next visit in March"
CARRIER = "Bluewater Freight Lines"
LETTER_NAME, INVOICE_NAME = "clinic-letter.pdf", "freight-invoice.pdf"


def pdf(lines: list[str], rows: list[tuple[str, str]]) -> bytes:
    """A one-page text-layer PDF: its printed lines, then a ruled table of label and value rows, so the reader finds
    the table's cells. The same lines and rows always give the same bytes."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER, invariant=1)
    c.setFont("Helvetica", 12)
    y = 720.0
    for line in lines:
        c.drawString(72, y, line)
        y -= 24
    left, widths, height, top = 72, (150, 200), 22, y - 10
    if rows:
        for i in range(len(rows) + 1):
            c.line(left, top - i * height, left + sum(widths), top - i * height)
        for x in (left, left + widths[0], left + sum(widths)):
            c.line(x, top, x, top - len(rows) * height)
    for i, row in enumerate(rows):
        for x, cell in zip((left, left + widths[0]), row, strict=True):
            c.drawString(x + 6, top - i * height - 15, cell)
    c.showPage()
    c.save()
    return buf.getvalue()


CLINIC_LETTER = pdf(["Riverbend Clinic", f"Phone (212) {PHONE}", f"SSN {SSN}", f"{SENTENCE}."], [])
FREIGHT_INVOICE = pdf(
    ["Freight invoice FI-2207", f"Carrier {CARRIER}"],
    [("Account number", ACCOUNT), ("Pallets", "14"), ("Amount due", "1,250.00")],
)


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / LETTER_NAME).write_bytes(CLINIC_LETTER)
    (folder / INVOICE_NAME).write_bytes(FREIGHT_INVOICE)
