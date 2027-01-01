# pyright: basic, reportMissingImports=false
"""What the uc-1342 layers read out of the answers and files: a logo to upload, the parts of a Word file, the pages of
a PDF, and the two starter templates the use case loads."""

from __future__ import annotations

import io
import json
import re
import struct
import zipfile
import zlib
from typing import Any

from usecase_harness import ROOT

LOAN, REPORT = "tpl_loan-proposal", "tpl_monthly-report"
SECURES = "A first charge on the two ovens."


def starters() -> list[dict[str, Any]]:
    folder = ROOT / "scripts/sample-team/templates"
    return [json.loads((folder / f"{name}.json").read_text()) for name in ("loan-proposal", "monthly-report")]


def png() -> bytes:
    """A small green square, for a logo."""

    def chunk(kind: bytes, held: bytes) -> bytes:
        return struct.pack(">I", len(held)) + kind + held + struct.pack(">I", zlib.crc32(kind + held))

    rows = b"".join(b"\x00" + b"\x14\x3f\x33" * 16 for _ in range(16))
    head = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def inside(word: bytes, part: str) -> str:
    if not word:
        return ""
    with zipfile.ZipFile(io.BytesIO(word)) as z:
        return "\n".join(z.read(n).decode() for n in z.namelist() if n.startswith(part) and n.endswith(".xml"))


def pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page\b", pdf))


def left(answer: Any) -> int | None:
    return ((answer or {}).get("toFill") or {}).get("count")


def written_over(document: dict[str, Any], words: str, part: str) -> dict[str, Any]:
    """The edit that writes SECURES over the open place `words` in the piece `part`. The list of places is sent as it
    was held: the service judges which of them still stand."""
    held = next(p for p in document["pieces"] if p["id"] == part)
    kept = {k: v for k, v in held.items() if k not in ("id", "origin", "sources", "toConfirm")}
    over = json.loads(json.dumps(kept).replace(json.dumps(words)[1:-1], SECURES))
    return {"op": "replace", "id": part, "piece": {**over, "toConfirm": held.get("toConfirm")}}


def with_logos(cover: dict[str, Any], file_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The edits that put a logo on the cover and in the header, and those that take both off again."""
    kept = {k: v for k, v in cover.items() if k not in ("id", "origin", "sources")}
    picture = {"kind": "image", "fileId": file_id, "widthMm": 40, "alt": "Harbor & Pine Bank"}
    on = [
        {"op": "replace", "id": cover["id"], "piece": {**kept, "logoFileId": file_id}},
        {"op": "setPage", "page": {"header": {"left": [[picture]]}}},
    ]
    off = [{"op": "replace", "id": cover["id"], "piece": kept}, {"op": "setPage", "page": {"header": {"left": []}}}]
    return on, off


def header_lost_the_name(word: bytes) -> bool:
    header = inside(word, "word/header")
    said = re.sub(r"<[^>]+>", " ", header)
    logos = "<w:drawing" in header and "<w:drawing" in inside(word, "word/document")
    return logos and "Harbor &amp; Pine Bank" not in said


def note_on_page_one(word: bytes) -> bool:
    text = inside(word, "word/document")
    note_at, first_break = text.find("This text is a starting point."), text.find('w:type="page"')
    return 0 <= note_at and (first_break < 0 or note_at < first_break)
