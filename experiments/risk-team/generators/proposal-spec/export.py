"""Export: every output the spec asks for, each with a PDF and page PNGs, for one brand, into out/<brand>/.

    html -> pdf (Chromium)      deck -> pdf + png (LibreOffice)      letter -> pdf + png      workbook -> recalculated copy + csv + pdf"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import lo
import pages
import render_deck
import render_html
import render_letter
import render_workbook
import xlsx_cache

HERE = Path(__file__).resolve().parent


def _say(msg: str) -> None:
    print(msg, flush=True)


def run(res, brand: str, out: Path, fonts_dir: Path | None, fallback_fonts: bool = False) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    outputs = set(res.spec["outputs"])
    made: dict[str, Path] = {}

    html = render_html.write(res, brand, out / "proposal.html", fonts_dir, fallback_fonts)
    subprocess.run(["node", str(HERE / "html_to_pdf.mjs"), str(html), str(out / "proposal.pdf"), str(out / "html-screens")], check=True, capture_output=True)
    pngs = pages.pdf_to_pngs(out / "proposal.pdf", out / "pdf-pages", dpi=110)
    pages.contact_sheet(pngs, out / "pdf-contact.png", cols=3, cell_w=520)
    made["html"], made["pdf"] = html, out / "proposal.pdf"
    _say(f"html + pdf      {html.name}, proposal.pdf ({len(pngs)} pages)")

    if "deck" in outputs:
        try:
            pptx, warns = render_deck.build(res, brand, out / "proposal-deck.pptx", fonts_dir, fallback_fonts)
        except ValueError as e:
            print(f"deck does not fit:\n{e}", file=sys.stderr)
            raise SystemExit(1) from None
        pdf = lo.convert(pptx, "pdf", out, fonts_dir)[0]
        pngs = pages.pdf_to_pngs(pdf, out / "deck-pages", dpi=96, prefix="slide")
        pages.contact_sheet(pngs, out / "deck-contact.png", cols=3, cell_w=620)
        made["deck"] = pptx
        _say(f"deck            {pptx.name}, {pdf.name} ({len(pngs)} slides){'; ' + '; '.join(warns) if warns else ''}")

    if "letter" in outputs:
        docx = render_letter.build(res, brand, out / "proposal-letter.docx", fallback_fonts)
        pdf = lo.convert(docx, "pdf", out, fonts_dir)[0]
        pngs = pages.pdf_to_pngs(pdf, out / "letter-pages", dpi=100)
        pages.contact_sheet(pngs, out / "letter-contact.png", cols=min(3, len(pngs)), cell_w=560)
        made["letter"] = docx
        _say(f"letter          {docx.name}, {pdf.name} ({len(pngs)} pages)")

    if "workbook" in outputs:
        xlsx = render_workbook.build(res, brand, out / "proposal-workbook.xlsx", fallback_fonts)
        chk = out / "workbook-check"
        chk.mkdir(exist_ok=True)
        recalc = lo.convert(xlsx, "xlsx:Calc MS Excel 2007 XML", chk / "recalculated", fonts_dir)[0]
        lo.convert(xlsx, lo.CSV_ALL_SHEETS, chk, fonts_dir)
        n = xlsx_cache.inject(xlsx, recalc)
        pdf = lo.convert(xlsx, "pdf", out, fonts_dir)[0]
        pngs = pages.pdf_to_pngs(pdf, out / "workbook-pages", dpi=80)
        pages.contact_sheet(pngs[:6], out / "workbook-contact.png", cols=3, cell_w=520)
        made["workbook"] = xlsx
        _say(f"workbook        {xlsx.name}, {pdf.name} ({len(pngs)} pages), {n} formula results cached from the LibreOffice recalculation")
    return made
