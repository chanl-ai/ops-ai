"""Reads out/deck.pptx back with python-pptx and reports, per slide: native text boxes, shapes, tables, pictures,
text runs with the expected font, flattened regions (pictures beyond the img/svg elements in the HTML), page-number
form, hard line breaks, and a word diff between the DOM text and the text frames.

    python3 -B inspect_pptx.py [--out out]
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE as T

HERE = Path(__file__).parent
out = HERE / (sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else "out")
ORDER = ["cover", "gap", "capabilities", "platform", "a-chat"]
FAMILIES = {"Public Sans", "IBM Plex Mono"}
dom = json.loads((out / "dom-text.json").read_text())
prs = Presentation(out / "deck.pptx")
print(f"slide size {prs.slide_width / 914400:.3f} x {prs.slide_height / 914400:.3f} in, {len(prs.slides)} slides")
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def walk(shapes):
    for s in shapes:
        yield s
        if s.shape_type == T.GROUP:
            yield from walk(s.shapes)


def words(t: str) -> Counter:
    return Counter(w for w in re.findall(r"[\w%$’'.,·:-]+", t.replace(" ", " ")) if w not in {"·"})


for sid, slide in zip(ORDER, prs.slides):
    shapes = list(walk(slide.shapes))
    pics = [s for s in shapes if s.shape_type == T.PICTURE]
    tables = [s for s in shapes if getattr(s, "has_table", False) and s.has_table]
    textboxes = [s for s in shapes if s.has_text_frame and s.text_frame.text.strip()]
    plain = [s for s in shapes if s.shape_type != T.PICTURE and s not in textboxes and s not in tables and s.shape_type != T.GROUP]
    runs = [r for s in textboxes for p in s.text_frame.paragraphs for r in p.runs if r.text.strip()]
    fam = Counter()
    for r in runs:
        el = r._r.find(f"{A}rPr/{A}latin")
        fam[el.get("typeface") if el is not None else "(none)"] += 1
    right = sum(c for f, c in fam.items() if f in FAMILIES)
    xml = slide._element.xml
    brs = xml.count("<a:br")
    fld = "slidenum" in xml
    wrap_none = sum(1 for s in textboxes if s.text_frame._txBody.find(f"{A}bodyPr").get("wrap") == "none")
    paras = sum(len(s.text_frame.paragraphs) for s in textboxes)
    expect_pics = dom[sid]["imgs"] + dom[sid]["svgs"]
    d, p = words(dom[sid]["text"]), words("\n".join(s.text_frame.text for s in textboxes))
    missing, extra = d - p, p - d
    # pictures that are not one of the <img>/<svg>: size and the slide area they cover
    big = [(round(s.width / 914400, 2), round(s.height / 914400, 2)) for s in pics]
    print(f"\n== {sid}")
    print(f"  native text boxes {len(textboxes)} | other shapes (no text) {len(plain)} | tables {len(tables)} | pictures {len(pics)} (HTML img+svg {expect_pics}) -> flattened regions {max(0, len(pics) - expect_pics)}")
    print(f"  text runs {len(runs)} in {paras} paragraphs; font families {dict(fam)}; right font {right}/{len(runs)}")
    print(f"  page number as {'field' if fld else 'plain text'} | <a:br> soft breaks {brs} | wrap=none boxes {wrap_none}/{len(textboxes)}")
    print(f"  picture sizes in: {big}")
    print(f"  DOM words missing from text frames: {dict(missing) or 'none'}; extra in text frames: {dict(extra) or 'none'}")
