# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1011 add Word forms and macro-enabled Office files, sdk layer: docs/usecases/kb-service/add-word-forms-and-macro-
enabled.md. A risk analyst uploads the shapes real uploads come in (a Word form, a macro-enabled memo, workbook and
deck, an old .doc) to a knowledge base through the Python SDK, and each one is read rather than refused or left empty.
Own kb-service with its files-service and documents-service; no model is called. The .doc is read from its drawing, so
the run needs the converter worker (CONVERTER=1 on the box, or make converter-up)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import ROOT, check, finish, in_team, kb, put_in_files

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI

FIXTURES = ROOT / "packages" / "ops_ingest" / "tests" / "fixtures"
OWNER = "ngozi.okafor@harborpine.example"
# Each sample, the type a browser declares for it, and words its reading must hold.
SAMPLES = [
    ("risk_form.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
     ["Risk owner: Treasury operations", "J. Okafor", "Residual risk rating: Medium"]),
    ("escrow_memo.docm", "application/vnd.ms-word.document.macroenabled.12", ["second approver"]),
    ("rates.xlsm", "application/vnd.ms-excel.sheet.macroenabled.12", ["High-interest savings", "3.10%"]),
    ("pilot_deck.pptm", "application/vnd.ms-powerpoint.presentation.macroenabled.12", ["Branch pilot"]),
    ("risk_form_legacy.doc", "application/msword", ["Risk owner: Treasury operations"]),
]  # fmt: skip


def converter_url() -> str:
    given = os.environ.get("OPS_DOCUMENTS_CONVERTER_URL")
    return given or f"http://127.0.0.1:{8780 + int(os.environ.get('OPS_PORT_OFFSET') or 0)}"


def text(kb_api: Any, item_id: str) -> str:
    """Every page's words of the item's reading, headings included (a slide's title is one), joined."""
    first = kb_api.items_get_text(item_id)
    pages = [first, *(kb_api.items_get_text(item_id, page=n) for n in range(2, len(first["pages"]) + 1))]
    return " ".join(w for t in pages for s in t["sections"] for w in (*s["headingPath"], *(b["text"] for b in s["blocks"])))


def main() -> None:
    worker = converter_url()
    try:
        httpx.get(f"{worker}/health", timeout=5).raise_for_status()
    except httpx.HTTPError:
        raise SystemExit(f"FAIL the converter worker is not answering at {worker}: run with CONVERTER=1") from None
    with (
        tempfile.TemporaryDirectory(prefix="uc-1011-sdk-") as tmp,
        kb(Path(tmp) / "files", documents_env={"OPS_DOCUMENTS_CONVERTER_URL": worker}) as k,
        httpx.Client(headers=in_team("team_ops"), timeout=60) as team_http,
    ):
        ops = OpsAI.anonymous("http://127.0.0.1", services={"kb": str(k.base_url).rstrip("/")}, http=team_http)
        kb_api: Any = ops.raw.kb
        base = kb_api.knowledge_bases_create({"name": "Treasury risk", "owner": OWNER})
        # The console's upload: each file goes to files-service first, then the base takes the file ids.
        ids = [put_in_files(k.files_url, name, (FIXTURES / name).read_bytes(), mime=mime) for name, mime, _ in SAMPLES]
        kb_api.knowledge_bases_add_documents(base["id"], {"fileIds": ids})
        deadline = time.monotonic() + 300
        rows: dict[str, Any] = {}
        while time.monotonic() < deadline:
            rows = {r["fileId"]: r for r in kb_api.knowledge_bases_list_documents(base["id"], page_size=50)["data"]}
            if len(rows) == len(SAMPLES) and all(r["status"] in ("indexed", "failed") for r in rows.values()):
                break
            time.sleep(2)
        # By file, not by name: a document is listed under its own title (the deck as "Branch pilot").
        for n, (file_id, (name, _mime, words)) in enumerate(zip(ids, SAMPLES, strict=True), start=1):
            row = rows.get(file_id)
            read = text(kb_api, row["id"]) if row and row["status"] == "indexed" else ""
            check(
                f"{n} {name} is read into the base and its words can be found",
                bool(row) and row["status"] == "indexed" and all(w in read for w in words),
                {"status": row and row["status"], "error": row and row.get("error"), "missing": [w for w in words if w not in read]},
            )
    finish()


main()
