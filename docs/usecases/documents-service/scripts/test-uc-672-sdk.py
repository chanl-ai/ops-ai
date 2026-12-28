# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-672 every file is read once, sdk layer: docs/usecases/documents-service/files-read-once.md, stories S5 and S6. A
developer asks for a scanned file's reading through the Python SDK in sdk/python and reads its OCR'd page, then a long PDF of text. Own
files-service, documents-service and kb-service; Tesseract on this machine; no model is called."""

from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
from reportlab.pdfgen.canvas import Canvas
from usecase_harness import ROOT, check, finish, in_team, kb, put_in_files, until

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI
from ops_ai._transport import every_page

SCAN = ROOT / "packages" / "ops_ingest" / "tests" / "fixtures" / "scanned.pdf"
LONG_PAGES = 100


def long_pdf() -> bytes:
    """`LONG_PAGES` pages of plain text, about 3,000 characters each."""
    out = io.BytesIO()
    canvas = Canvas(out)
    for n in range(1, LONG_PAGES + 1):
        for line in range(32):
            words = f"{n}.{line} The account holder agrees to the terms set out in this section and each later one."
            canvas.drawString(36, 780 - line * 14, words)
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-672-sdk-") as tmp, kb(Path(tmp)) as k:
        fid = put_in_files(k.files_url, "scanned.pdf", SCAN.read_bytes())
        # The stack under test names the person by the team header alone, so each client carries it in its own http client.
        in_ops = httpx.Client(headers=in_team("team_ops"), timeout=60)
        client = OpsAI.anonymous("http://127.0.0.1", services={"documents": k.documents_url}, http=in_ops)
        asked: dict[str, Any] = client.raw.documents.documents_ask_reading({"fileId": fid, "ocr": "auto"})
        done = (
            until(
                lambda: (r := client.raw.documents.documents_get_reading(fid, ocr="auto"))["status"] == "done" and r,
                timeout=90,
            )
            or {}
        )
        page = (done.get("pages") or [{}])[0]
        check(
            "1 the SDK asks for a scan's reading, which is queued, then reads its page as OCR'd text",
            asked["status"] == "queued" and page.get("source") == "ocr" and "LATE PAYMENT FEE" in page.get("text", "").upper(),
            {"asked": asked["status"], "source": page.get("source"), "text": page.get("text", "")[:100]},
        )  # fmt: skip

        # 2. Files listed one row a page come back whole: the helper follows every page, whatever the size.
        for n in range(2):
            put_in_files(k.files_url, f"extra-{n}.pdf", SCAN.read_bytes() + bytes([n]))
        files = OpsAI.anonymous("http://127.0.0.1", services={"files": k.files_url}, http=in_ops).raw.files
        small = every_page(files.files_list, page_size=1)
        whole = every_page(files.files_list)
        check(
            "2 files read one row a page and fifty a page are the same rows, three of them past the first page",
            len(small) >= 3 and [f["id"] for f in small] == [f["id"] for f in whole],
            {"small": len(small), "whole": len(whole)},
        )

        # 3. A long PDF of text is read whole.
        long_id = put_in_files(k.files_url, "long.pdf", long_pdf())
        client.raw.documents.documents_ask_reading({"fileId": long_id, "ocr": "auto"})
        long_done: Any = (
            until(
                lambda: (r := client.raw.documents.documents_get_reading(long_id, ocr="auto"))["status"] == "done" and r,
                timeout=180,
            )
            or {}
        )
        pages = long_done.get("pages") or []
        unread = [p["number"] for p in pages if p.get("source") == "none"]
        check(
            "3 a 100-page text PDF is read through the SDK with no page left unread",
            len(pages) == LONG_PAGES and not unread,
            {"status": long_done.get("status"), "pages": len(pages), "unread": unread[:10]},
        )


main()
finish()
