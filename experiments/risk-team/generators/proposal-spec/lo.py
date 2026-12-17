"""LibreOffice conversions in the product's converter image (`ops-ai-converter:dev`), with the brand fonts mounted so the
render uses them. Same docker pattern as deck-blocks/render.py; this one also takes a filter per file type, because
that helper only knows Impress."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

IMAGE = os.environ.get("DOCGEN_CONVERTER_IMAGE", "ops-ai-converter:dev")
# ops-ai-converter:dev has Writer and Impress only; opening an .xlsx needs Calc (Dockerfile.calc adds it).
IMAGE_CALC = os.environ.get("PROPOSAL_CALC_IMAGE", "proposal-spec-converter-calc:tmp")
COMMON = ["--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard"]
PDF_FILTER = {".pptx": "pdf:impress_pdf_Export", ".docx": "pdf:writer_pdf_Export", ".xlsx": "pdf:calc_pdf_Export"}
# One csv per sheet: the last field, -1, is "export every sheet" (LibreOffice 7.2 and later).
CSV_ALL_SHEETS = 'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1'


def available() -> bool:
    return bool(shutil.which("soffice") or (shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True).returncode == 0))


def convert(src: Path, target: str, dest_dir: Path, fonts_dir: Path | None, timeout: int = 300) -> list[Path]:
    """Convert one file; `target` is a LibreOffice filter string or an extension (xlsx, pdf). Returns the files written."""
    src, dest_dir = Path(src), Path(dest_dir)
    if not available():
        raise SystemExit("no soffice and no running docker: cannot convert (start Docker Desktop or install LibreOffice)")
    work = Path(tempfile.mkdtemp(prefix="proposal-lo-"))
    try:
        work.chmod(0o777)  # the image runs as uid 10001
        shutil.copy(src, work / src.name)
        sub = work / "out"  # a separate folder, so converting xlsx to xlsx does not overwrite its own input
        sub.mkdir()
        sub.chmod(0o777)
        flt = PDF_FILTER[src.suffix] if target == "pdf" else target
        if shutil.which("soffice"):
            cmd = ["soffice", *COMMON, f"-env:UserInstallation=file://{work}/profile", "--convert-to", flt, "--outdir", str(sub), str(work / src.name)]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        else:
            base = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "soffice", "-v", f"{work}:/work"]
            if fonts_dir:
                base += ["-v", f"{fonts_dir}:/usr/share/fonts/truetype/deckfonts:ro"]
            r = subprocess.run(base + [IMAGE_CALC if src.suffix == ".xlsx" else IMAGE, *COMMON, "-env:UserInstallation=file:///tmp/profile", "--convert-to", flt, "--outdir", "/work/out", f"/work/{src.name}"],
                               capture_output=True, text=True, timeout=timeout)
        made = [p for p in sub.iterdir() if p.is_file()]
        if r.returncode != 0 or not made:
            raise SystemExit(f"soffice failed on {src.name} ({r.returncode}): {(r.stderr or r.stdout)[-400:]}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        out = []
        for p in made:
            shutil.copy(p, dest_dir / p.name)
            out.append(dest_dir / p.name)
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)
