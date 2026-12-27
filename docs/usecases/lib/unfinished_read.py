"""The restraining notice TEST001.pdf as a read the model cannot finish, for uc-999: the fake model's rules with the
notice's reply ended early on every ask, the file uploaded, and the read made. Both layers of the use case share this,
so the sdk script shows only what a developer writes."""

from __future__ import annotations

import sys
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from own_upload import own_upload_url  # noqa: E402

DOCS = Path(__file__).resolve().parents[3] / "services" / "documents-service"
RULES = DOCS / "tests" / "fixtures" / "fake-model"
NOTICE = DOCS / "tests" / "fixtures" / "restraining" / "TEST001.pdf"
TYPE = "restraining_notice"
# The rule that answers the notice's field read; its case number is printed on the page.
NOTICE_RULE = r"^Fields:.*SYN\-2026\-0001"
# What the type requires of a person, in the type's own field order: the case number, then the debtor.
REQUIRED = ["case_no", "debtor_name"]


def rules_folder(shared: Path, into: Path) -> Path:
    """`shared`'s fake-model rules with the notice's reply cut off on every ask, the second ask included."""
    rules = json.loads((shared / "script.json").read_text())
    ended = [r for r in rules["rules"] if r["when"] == NOTICE_RULE]
    assert ended, "no rule answers the notice"
    for rule in ended:
        rule["ends"] = "cut_off"
    into.mkdir(parents=True, exist_ok=True)
    (into / "script.json").write_text(json.dumps(rules))
    return into


def upload(files: httpx.Client, body: bytes = b"", name: str = NOTICE.name) -> str:
    """Stores the notice (or `body`, a variant of it that is a different file) and returns its file id."""
    body = body or NOTICE.read_bytes()
    meta = {"name": name, "size": len(body), "mime": "application/pdf", "purpose": "case_attachment"}
    ticket = files.post("/v1/files/uploads", json={**meta, "digest": hashlib.sha256(body).hexdigest()}).json()["data"]
    files.put(own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body).raise_for_status()
    return str(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete").json()["data"]["file"]["id"])


def read_it(files: httpx.Client, documents: httpx.Client) -> dict[str, Any]:
    """Uploads the notice and reads it with the restraining notice type; returns the extraction as served."""
    made = documents.post("/v1/documents/extractions", json={"fileId": upload(files), "documentTypeId": TYPE})
    return made.json()["data"]  # type: ignore[no-any-return]
