"""The documents uc-984 asks about, made in memory so no customer file is committed: a 36-page travel policy with a
rate table on page 4 and one rule on page 30, a scanned notice with no text layer, a 200-question support FAQ, a
password-protected PDF and a blank scan. `policy(cap)` changes only the page-30 figure, for the new-version step."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors, pdfencrypt
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

FILLER = (
    "Employees keep itemised receipts for every claim. Claims are submitted within thirty days of the trip. "
    "Finance reviews claims weekly and may ask for further detail. "
) * 4


def policy(cap: int = 265) -> bytes:
    """reportlab writes "(anonymous)" as the PDF's title, as many exported PDFs carry a meaningless one."""
    ss = getSampleStyleSheet()
    story: list[object] = []
    for page in range(1, 37):
        story.append(Paragraph(f"Section {page}. Harbor Credit Union travel and expense policy", ss["Heading2"]))
        if page == 4:
            story.append(Paragraph("Table 4.1 Daily meal allowance by city tier", ss["Heading3"]))
            rows = [
                ["City tier", "Example cities", "Breakfast", "Lunch", "Dinner", "Daily cap"],
                ["Tier 1", "New York, London, Zurich", "$28", "$34", "$71", "$133"],
                ["Tier 2", "Chicago, Toronto, Lisbon", "$21", "$27", "$52", "$100"],
                ["Tier 3", "Omaha, Porto, Tulsa", "$15", "$19", "$38", "$72"],
            ]
            table = Table(rows)
            table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
            story.append(table)
        if page == 30:
            story.append(
                Paragraph(
                    "30.3 Conference lodging. For an approved industry conference outside the United States the nightly "
                    f"lodging cap is {cap} euros, including taxes, and a stay longer than five nights needs written "
                    "approval from the Chief Financial Officer.",
                    ss["Normal"],
                )
            )
        story.append(Paragraph(FILLER, ss["Normal"]))
        story.append(PageBreak())
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=letter).build(story)
    return out.getvalue()


def scanned_notice() -> bytes:
    img = Image.new("L", (1700, 2200), 255)
    draw = ImageDraw.Draw(img)
    try:
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont = ImageFont.truetype("DejaVuSans.ttf", 44)
    except OSError:
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 44)
        except OSError:
            font = ImageFont.load_default(size=44)
    lines = [
        "HARBOR CREDIT UNION - BRANCH NOTICE",
        "",
        "Effective March 3, the Elm Street branch",
        "closes at 4:30 PM on weekdays.",
        "Saturday hours are 9:00 AM to 12:00 PM.",
    ]
    for i, line in enumerate(lines):
        draw.text((140, 200 + i * 80), line, fill=0, font=font)
    out = io.BytesIO()
    img.rotate(0.8, fillcolor=255).save(out, "PDF", resolution=200)
    return out.getvalue()


def blank_scan() -> bytes:
    out = io.BytesIO()
    Image.new("L", (1700, 2200), 255).save(out, "PDF")
    return out.getvalue()


def locked_pdf() -> bytes:
    out = io.BytesIO()
    pdf = canvas.Canvas(out, encrypt=pdfencrypt.StandardEncryption("open-sesame", canPrint=0))
    pdf.drawString(72, 720, "Salary band B4 runs from 72,000 to 88,000.")
    pdf.save()
    return out.getvalue()


def faq() -> bytes:
    parts = ["Harbor Credit Union member support FAQ\n\n"]
    for i in range(1, 201):
        if i == 173:
            parts.append(
                "Q173. How do I dispute a card charge from a foreign merchant?\nA. Call the card team at 1-800-555-0173 "
                "within 60 days of the statement date and quote the code FX-DISPUTE.\n\n"
            )
        else:
            parts.append(
                f"Q{i}. How do I update setting number {i} in online banking?\nA. Open Settings, choose item {i}, and "
                "press Save. Changes apply on the next business day.\n\n"
            )
    return "".join(parts).encode()
