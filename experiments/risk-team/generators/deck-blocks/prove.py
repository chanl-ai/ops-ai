"""Proof run. Opens each built .pptx with python-pptx and asserts what the brand and the layout promise.

    python prove.py              checks out/sample-forest.pptx and out/sample-harbor.pptx, then a mutation demo

Checks per deck: slide count, a title on every slide, no shape past the slide edge, a real slide-number field on every
slide, every run carrying an explicit font, fonts used exactly the brand's two, a picture alt text, no colour from the
other brand. Across the code: no hex literal inside any block or helper (blocks read tokens only).
The mutation demo changes one run's font in a copy: the font check must fail on the copy and pass on the original."""

from __future__ import annotations

import ast
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from pptx import Presentation
from pptx.oxml.ns import qn

from pptx.opc.constants import RELATIONSHIP_TYPE as RT

import render
from blocks import Brand

HERE = Path(__file__).parent
OUT = HERE / "out"
SHARED_DEFAULT_COLOURS = {"FFFFFF", "B3261E", "8A5A00"}  # white, and the alert/warn defaults both brands inherit
results: list[tuple[str, bool, str]] = []


def case(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    return ok


def brand_of(name: str) -> Brand:
    p = HERE / f"brand-{name}.json"
    return Brand(json.loads(p.read_text()), p.parent)


def used_fonts(prs) -> tuple[set[str], int]:
    """(every typeface named anywhere on the slides, count of runs and fields with no explicit latin font)."""
    faces, bare = set(), 0
    for slide in prs.slides:
        root = slide._element
        for el in root.iter():
            if el.get("typeface") is not None and el.tag in (qn("a:latin"), qn("a:ea"), qn("a:cs"), qn("a:sym"), qn("a:buFont")):
                faces.add(el.get("typeface"))
        for tag in ("a:r", "a:fld"):
            for run in root.iter(qn(tag)):
                rpr = run.find(qn("a:rPr"))
                if rpr is None or rpr.find(qn("a:latin")) is None:
                    bare += 1
    return faces, bare


def font_check(prs, brand: Brand) -> tuple[bool, str]:
    faces, bare = used_fonts(prs)
    want = {brand.font("text"), brand.font("mono")}
    ok = faces == want and bare == 0
    return ok, f"fonts {sorted(faces)} want {sorted(want)}; runs without a font: {bare}"


def colours(prs) -> set[str]:
    return {el.get("val").upper() for s in prs.slides for el in s._element.iter(qn("a:srgbClr"))}


def check_deck(path: Path, brand: Brand, deck: dict, other_colours: set[str] | None) -> set[str]:
    prs = Presentation(path)
    tag = path.stem
    case(f"{tag}: slide count is {len(deck['slides'])}", len(prs.slides) == len(deck["slides"]), str(len(prs.slides)))
    no_title = [i for i, s in enumerate(prs.slides, 1) if s.shapes.title is None or not s.shapes.title.text_frame.text.strip()]
    case(f"{tag}: every slide has title text", not no_title, f"slides {no_title}")
    sw, sh = prs.slide_width, prs.slide_height
    outside = []
    for i, s in enumerate(prs.slides, 1):
        for shp in s.shapes:
            if shp.left < 0 or shp.top < 0 or shp.left + shp.width > sw or shp.top + shp.height > sh:
                outside.append(f"slide {i} {shp.name}")
    case(f"{tag}: no shape extends past the slide", not outside, str(outside[:4]))
    if brand.show_page_number:
        missing = []
        for i, s in enumerate(prs.slides, 1):
            flds = [f for shp in s.shapes if shp.name == "pagenum" for f in shp._element.iter(qn("a:fld"))]
            if not flds or flds[0].get("type") != "slidenum":
                missing.append(i)
        case(f"{tag}: page-number field (slidenum) on every footer slide", not missing, f"slides {missing}")
    ok, detail = font_check(prs, brand)
    case(f"{tag}: fonts are exactly the brand's two, none implicit", ok, detail)
    if deck.get("transition") == "fade":
        no_fade = [i for i, s in enumerate(prs.slides, 1) if s._element.find(qn("p:transition")) is None
                   or s._element.find(qn("p:transition")).find(qn("p:fade")) is None]
        case(f"{tag}: fade transition on every slide", not no_fade, f"slides {no_fade}")
    pics = [(i, p) for i, s in enumerate(prs.slides, 1) for p in s.shapes if p.shape_type == 13]
    case(f"{tag}: every picture has alt text", all(p._element.nvPicPr.cNvPr.get("descr") for _, p in pics), f"{len(pics)} pictures")
    theme = prs.slide_master.part.part_related_by(RT.THEME).blob.decode()
    case(f"{tag}: theme fonts and colours follow the brand",
         f'typeface="{brand.font("text")}"' in theme and brand.accent in theme and brand.dark in theme)
    pdf = path.with_suffix(".pdf")
    if pdf.is_file():
        want = {f.replace(" ", "") for f in (brand.font("text"), brand.font("mono"))} | {"OpenSymbol"}  # OpenSymbol: LibreOffice's bullet glyph
        got = {f for f in render.pdf_fonts(pdf)}
        stray = {f for f in got if not any(f.startswith(w) for w in want)}
        case(f"{tag}: PDF render used only the brand fonts (real files, no silent fallback)", not stray, f"{sorted(got)}")
        case(f"{tag}: PDF render has no text at the slide edge", not render.words_off_slide(pdf), str(render.words_off_slide(pdf)[:3]))
    used = colours(prs)
    if other_colours is not None:
        leak = (used & other_colours) - SHARED_DEFAULT_COLOURS
        case(f"{tag}: no colour from the other brand", not leak, str(sorted(leak)))
    return used


def hex_literals(source: str) -> list[str]:
    """Six-digit hex strings inside functions, other than the brand loader's own (Brand, mix, _hex, _rgb)."""
    tree = ast.parse(source)
    skip = {"mix", "_hex", "_rgb"}
    for c in ast.walk(tree):
        if isinstance(c, ast.ClassDef) and c.name == "Brand":
            skip |= {n.name for n in ast.walk(c) if isinstance(n, ast.FunctionDef)}
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name not in skip:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and re.fullmatch(r"#?[0-9A-Fa-f]{6}", sub.value):
                    bad.append(f"{node.name}:{sub.lineno} {sub.value}")
    return bad


def check_no_hex_in_blocks() -> None:
    """Blocks read tokens: a hex colour inside a block or helper is a hard-coded brand. The scanner is itself checked
    against a source that contains one, so a scanner that finds nothing cannot pass by being broken."""
    planted = hex_literals('def cover(c, d):\n    return "5CC46B"\n')
    case("hex scanner can fail (planted colour is found)", planted == ["cover:2 5CC46B"], str(planted))
    bad = hex_literals((HERE / "blocks.py").read_text())
    case("blocks.py: no hex colour literal outside the brand loader", not bad, str(bad[:4]))


def mutation_demo(path: Path, brand: Brand) -> None:
    prs = Presentation(path)
    ok_before, _ = font_check(prs, brand)
    tmp = Path(tempfile.mkdtemp(prefix="mutate-"))
    try:
        copy = tmp / path.name
        shutil.copy(path, copy)
        m = Presentation(copy)
        victim = next(m.slides[2]._element.iter(qn("a:latin")))
        was = victim.get("typeface")
        victim.set("typeface", "Calibri")
        m.save(copy)
        ok_after, detail = font_check(Presentation(copy), brand)
        print(f"\nmutation: slide 3 run font {was!r} -> 'Calibri' in a copy")
        print(f"  font check on the mutated copy: {'PASS (not detected!)' if ok_after else 'FAIL, as it should'}  [{detail}]")
        print(f"  font check on the original:     {'PASS' if ok_before else 'FAIL'}")
        case("mutation: font check goes red on a one-run change and green on the original", (not ok_after) and ok_before)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    deck = json.loads((HERE / "deck-sample.json").read_text())
    brands = {n: brand_of(n) for n in ("forest", "harbor")}
    paths = {n: OUT / f"sample-{n}.pptx" for n in brands}
    missing = [str(p) for p in paths.values() if not p.is_file()]
    if missing:
        print("build first:", missing)
        return 2
    used = {}
    for n, b in brands.items():
        used[n] = check_deck(paths[n], b, deck, used.get("forest") if n == "harbor" else None)
    check_no_hex_in_blocks()
    mutation_demo(paths["forest"], brands["forest"])
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
