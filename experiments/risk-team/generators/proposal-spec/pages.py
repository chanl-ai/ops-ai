"""PDF to page PNGs, contact sheets for looking at many pages at once, and checks that read the PDF back."""

from __future__ import annotations

from pathlib import Path

import pdfplumber
from PIL import Image


def pdf_to_pngs(pdf: Path, out_dir: Path, dpi: int = 110, prefix: str = "page") -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"{prefix}-*.png"):
        old.unlink()
    paths = []
    with pdfplumber.open(pdf) as f:
        for i, page in enumerate(f.pages, 1):
            p = out_dir / f"{prefix}-{i:02d}.png"
            page.to_image(resolution=dpi).save(p)
            paths.append(p)
    return paths


def contact_sheet(pngs: list[Path], out: Path, cols: int = 3, cell_w: int = 640, gap: int = 14, bg: str = "#8a8a8a") -> Path:
    ims = [Image.open(p).convert("RGB") for p in pngs]
    ims = [im.resize((cell_w, round(im.height * cell_w / im.width)), Image.LANCZOS) for im in ims]
    rows = [ims[i : i + cols] for i in range(0, len(ims), cols)]
    heights = [max(im.height for im in r) for r in rows]
    sheet = Image.new("RGB", (cols * cell_w + (cols + 1) * gap, sum(heights) + (len(rows) + 1) * gap), bg)
    y = gap
    for r, h in zip(rows, heights):
        for c, im in enumerate(r):
            sheet.paste(im, (gap + c * (cell_w + gap), y))
        y += h + gap
    sheet.save(out)
    return out


def page_text(pdf: Path) -> list[str]:
    with pdfplumber.open(pdf) as f:
        return [p.extract_text() or "" for p in f.pages]


def words_outside(pdf: Path, margin: float = 20) -> list[str]:
    """Words that start or end in the outer margin: text that ran off the page."""
    bad = []
    with pdfplumber.open(pdf) as f:
        for n, p in enumerate(f.pages, 1):
            bad += [f"p{n}:{w['text']}" for w in p.extract_words() if w["x1"] > p.width - margin or w["x0"] < margin or w["bottom"] > p.height - margin / 2]
    return bad


def pdf_fonts(pdf: Path) -> set[str]:
    with pdfplumber.open(pdf) as f:
        return {ch["fontname"].split("+")[-1] for page in f.pages for ch in page.chars}
