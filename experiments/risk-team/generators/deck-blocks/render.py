"""Render .pptx files the way the product's converter does: LibreOffice 7.4 in the ops-ai-converter image, with a
folder of font files mounted so the render uses the real brand fonts. Then PNGs per slide, a font report, and
side-by-side comparisons with the reference deck's screenshots.

    python render.py out/sample-forest.pptx out/sample-harbor.pptx --fonts-dir $FONTS

Needs docker with the ops-ai-converter:dev image (soffice on PATH also works). Without either it says so and stops."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pdfplumber
from PIL import Image

IMAGE = os.environ.get("DOCGEN_CONVERTER_IMAGE", "ops-ai-converter:dev")
COMMON = ["--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard"]
HERE = Path(__file__).parent


def converter_available() -> str | None:
    if shutil.which("soffice"):
        return "soffice"
    if shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True).returncode == 0:
        return "docker"
    return None


def _docker(extra: list[str], fonts_dir: Path | None, work: Path | None, cmd: list[str], timeout=300):
    base = ["docker", "run", "--rm", "--network", "none", "--entrypoint", cmd[0]]
    if work:
        base += ["-v", f"{work}:/work"]
    if fonts_dir:
        base += ["-v", f"{fonts_dir}:/usr/share/fonts/truetype/deckfonts:ro"]
    return subprocess.run(base + extra + [IMAGE] + cmd[1:], capture_output=True, text=True, timeout=timeout)


def font_match(fonts_dir: Path, names: list[str]) -> dict[str, str]:
    """What fontconfig inside the converter picks for each family and weight: a silent fallback shows up here."""
    out = {}
    for name in names:
        for weight in ("", ":bold"):
            r = _docker([], fonts_dir, None, ["fc-match", f"{name}{weight}", "family", "style", "file"])
            out[f"{name}{weight}"] = r.stdout.strip()
    return out


def to_pdf(pptx_paths: list[Path], fonts_dir: Path | None) -> list[Path]:
    how = converter_available()
    if not how:
        raise SystemExit("no soffice and no running docker: cannot render (start Docker Desktop or install LibreOffice)")
    work = Path(tempfile.mkdtemp(prefix="deckrender-"))
    try:
        work.chmod(0o777)  # the image runs as uid 10001
        names = []
        for p in pptx_paths:
            shutil.copy(p, work / p.name)
            names.append(p.name)
        flt = "pdf:impress_pdf_Export"
        if how == "soffice":
            cmd = ["soffice", *COMMON, f"-env:UserInstallation=file://{work}/profile", "--convert-to", flt, "--outdir", str(work),
                   *[str(work / n) for n in names]]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        else:
            cmd = ["soffice", *COMMON, "-env:UserInstallation=file:///tmp/profile", "--convert-to", flt, "--outdir", "/work",
                   *[f"/work/{n}" for n in names]]
            r = _docker([], fonts_dir, work, cmd)
        if r.returncode != 0:
            raise SystemExit(f"soffice failed ({r.returncode}): {r.stderr[-400:]}")
        pdfs = []
        for p in pptx_paths:
            pdf = work / p.with_suffix(".pdf").name
            if not pdf.is_file():
                raise SystemExit(f"no PDF produced for {p.name}: {r.stdout[-300:]} {r.stderr[-300:]}")
            shutil.copy(pdf, p.with_suffix(".pdf"))
            pdfs.append(p.with_suffix(".pdf"))
        return pdfs
    finally:
        shutil.rmtree(work, ignore_errors=True)


def to_pngs(pdf: Path, out_dir: Path, dpi: int = 144) -> list[Path]:
    """1920x1080 per slide at 144 dpi (the slide is 13.333 x 7.5 in)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("slide-*.png"):
        old.unlink()
    paths = []
    with pdfplumber.open(pdf) as f:
        for i, page in enumerate(f.pages, 1):
            p = out_dir / f"slide-{i:02d}.png"
            page.to_image(resolution=dpi).save(p)
            paths.append(p)
    return paths


def pdf_fonts(pdf: Path) -> set[str]:
    with pdfplumber.open(pdf) as f:
        return {ch["fontname"].split("+")[-1] for page in f.pages for ch in page.chars}


def words_off_slide(pdf: Path, margin: float = 24) -> list[str]:
    bad = []
    with pdfplumber.open(pdf) as f:
        for n, page in enumerate(f.pages, 1):
            bad += [f"slide {n}: {w['text']}" for w in page.extract_words() if w["x1"] > page.width - margin or w["x0"] < margin
                    or w["bottom"] > page.height - margin / 2 or w["top"] < margin / 2]
    return bad


# slide area inside the reference screenshots (app chrome around it): x 183-986, y 66-518
REF_BOX = (183, 66, 987, 519)


def compare(ours: Path, ref_shot: Path, out: Path, height: int = 720) -> None:
    """Reference screenshot (cropped to the slide) on the left, our render on the right, same height."""
    ref = Image.open(ref_shot).convert("RGB").crop(REF_BOX)
    mine = Image.open(ours).convert("RGB")
    ref = ref.resize((round(ref.width * height / ref.height), height), Image.LANCZOS)
    mine = mine.resize((round(mine.width * height / mine.height), height), Image.LANCZOS)
    sheet = Image.new("RGB", (ref.width + mine.width + 12, height), "#888888")
    sheet.paste(ref, (0, 0))
    sheet.paste(mine, (ref.width + 12, 0))
    sheet.save(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pptx", nargs="*", type=Path)
    ap.add_argument("--fonts-dir", type=Path, default=Path(os.environ["DECK_FONTS_DIR"]) if os.environ.get("DECK_FONTS_DIR") else None)
    ap.add_argument("--fc-match", nargs="*", metavar="FAMILY", help="print what fontconfig picks for these families, then stop")
    args = ap.parse_args(argv)
    if args.fc_match:
        for k, v in font_match(args.fonts_dir, args.fc_match).items():
            print(f"{k:28} -> {v}")
        return 0
    pdfs = to_pdf(args.pptx, args.fonts_dir)
    for pdf in pdfs:
        pngs = to_pngs(pdf, pdf.with_name(pdf.stem + "-pngs"))
        bad = words_off_slide(pdf)
        print(f"{pdf.name}: {len(pngs)} slides; fonts in the PDF: {sorted(pdf_fonts(pdf))}; text near/over the edge: {bad[:6] or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
