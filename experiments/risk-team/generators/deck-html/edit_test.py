"""Editability test: open each pptx with python-pptx, replace the wording of two paragraphs the way a person editing in
PowerPoint would (type a longer sentence into the existing text box), render with LibreOffice 7.4 and put the results
side by side: left = baseline export (browser line breaks frozen), right = export with the fixes.
    python3 -B edit_test.py"""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pypdfium2
from PIL import Image, ImageDraw
from pptx import Presentation

HERE = Path(__file__).parent
FONTS = Path(os.environ.get("DECK_FONTS", Path(__file__).resolve().parent.parent / "fonts" / "html" / "static"))
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
EDITS = {  # (slide index, text the box starts with) -> new text
    (0, "Platform that moves"): "Platform that moves business loan files from application to decision in two days instead of nine, with every credit call, exception and approver on the record for the examiner.",
    (2, "Ratios, collateral"): "Ratios, collateral, exceptions and covenant history assembled for the analyst before the committee packet is cut",
}


def edit(src: Path, dst: Path) -> None:
    prs = Presentation(src)
    for (i, start), new in EDITS.items():
        for sh in prs.slides[i].shapes:
            if sh.has_text_frame and sh.text_frame.text.startswith(start):
                p = sh.text_frame.paragraphs[0]
                first = p.runs[0]
                for el in list(p._p):
                    if el.tag in (f"{A}r", f"{A}br") and el is not first._r:
                        p._p.remove(el)
                first.text = new
                break
        else:
            raise SystemExit(f"no box starting {start!r}")
    prs.save(dst)


def render(pptx: Path, pages: list[int]) -> list[Image.Image]:
    work = Path(tempfile.mkdtemp(prefix="deckedit-")); work.chmod(0o777)
    shutil.copy(pptx, work / "d.pptx")
    subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "soffice", "-v", f"{work}:/work",
                    "-v", f"{FONTS}:/usr/local/share/fonts/deck:ro", "ops-ai-converter:dev",
                    "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard",
                    "-env:UserInstallation=file:///tmp/profile", "--convert-to", "pdf:impress_pdf_Export",
                    "--outdir", "/work", "/work/d.pptx"], check=True, capture_output=True, timeout=240)
    pdf = pypdfium2.PdfDocument(str(work / "d.pdf"))
    out = [pdf[i].render(scale=1).to_pil().convert("RGB") for i in pages]
    shutil.rmtree(work, ignore_errors=True)
    return out


rows = []
for label, d in (("baseline export (browser line breaks frozen)", HERE / "out/baseline"), ("export with fixes", HERE / "out")):
    tmp = Path(tempfile.mkdtemp()) / "edited.pptx"
    edit(d / "deck.pptx", tmp)
    rows.append((label, render(tmp, [0, 2])))
W, H = rows[0][1][0].size
sheet = Image.new("RGB", (W * 2 + 20, (H + 24) * 2), (255, 255, 255))
dr = ImageDraw.Draw(sheet)
for r, (label, imgs) in enumerate(rows):
    for c, im in enumerate(imgs):
        sheet.paste(im, (c * (W + 20), r * (H + 24) + 24))
        dr.text((c * (W + 20) + 6, r * (H + 24) + 6), f"{label}: edited slide {[1, 3][c]}", fill=(0, 0, 0))
sheet.save(HERE / "out/edit-test.png")
print("wrote", HERE / "out/edit-test.png", sheet.size)
