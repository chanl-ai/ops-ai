"""Renders out/deck.pptx with the product's LibreOffice 7.4 converter image (fonts mounted so the real ones are used)
and writes out/compare-<slide>.png: browser render on the left, pptx render on the right.

    python3 -B compare.py [--out out]
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pdfplumber
import pypdfium2
from PIL import Image, ImageDraw

HERE = Path(__file__).parent
ORDER = ["cover", "gap", "capabilities", "platform", "a-chat"]
FONTS = Path(os.environ.get("DECK_FONTS", HERE.resolve().parent / "fonts" / "html" / "static"))
out = HERE / (sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else "out")

work = Path(tempfile.mkdtemp(prefix="deckhtml-"))
work.chmod(0o777)  # the image runs as uid 10001
shutil.copy(out / "deck.pptx", work / "deck.pptx")
cmd = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "soffice",
       "-v", f"{work}:/work", "-v", f"{FONTS}:/usr/local/share/fonts/deck:ro",
       "ops-ai-converter:dev", "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard",
       "-env:UserInstallation=file:///tmp/profile", "--convert-to", "pdf:impress_pdf_Export",
       "--outdir", "/work", "/work/deck.pptx"]  # fmt: skip
r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
print(r.stdout.strip()[-300:], r.stderr.strip()[-300:])
shutil.copy(work / "deck.pdf", out / "deck.pdf")
shutil.rmtree(work, ignore_errors=True)

with pdfplumber.open(out / "deck.pdf") as pdf:
    fonts = sorted({(c["fontname"]) for p in pdf.pages for c in p.chars})
    print("pdf pages:", len(pdf.pages), "page size pt:", pdf.pages[0].width, pdf.pages[0].height)
    print("fonts in pdf:", fonts)
    for i, sid in enumerate(ORDER):
        page = pdf.pages[i]
        # pypdfium2 directly: pdfplumber's PageImage.save() quantises to 256 colours by default, which turned the white
        # card and the F5F7F4 page into the same 248 grey (save(..., quantize=False) keeps the exact colours)
        pypdfium2.PdfDocument(str(out / "deck.pdf"))[i].render(scale=2).to_pil().convert("RGB").save(out / f"pptx-{sid}.png")
        a = Image.open(out / f"browser-{sid}.png").convert("RGB")
        b = Image.open(out / f"pptx-{sid}.png").convert("RGB").resize(a.size)
        w, h = 1200, 675
        sheet = Image.new("RGB", (w * 2 + 30, h + 40), (255, 255, 255))
        sheet.paste(a.resize((w, h)), (0, 40))
        sheet.paste(b.resize((w, h)), (w + 30, 40))
        d = ImageDraw.Draw(sheet)
        d.text((8, 12), f"{sid}: browser (Chromium)", fill=(0, 0, 0))
        d.text((w + 38, 12), f"{sid}: pptx rendered by LibreOffice 7.4", fill=(0, 0, 0))
        sheet.save(out / f"compare-{sid}.png")
print("done")
