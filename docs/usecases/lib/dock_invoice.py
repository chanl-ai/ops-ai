"""Fixture for the document correction steps of uc-250 (api and sdk): a harbour dock invoice with a list of line
items, its document type, and the fake model's answer for it. The seeded types have no lists, so the corrections of a
cell and a row need a type of their own. No model is called: the fake answers what DOCK_READ holds."""

from __future__ import annotations

import sys
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from own_upload import own_upload_url  # noqa: E402

TEXT = "\n".join(
    ["Invoice DOCKFEE-2041", "Pallet storage 4.50", "Forklift hire 4.50", "Cold room surcharge 4.50", "Customs hold 4.50", "Total 18.00"]
)
TYPE_ID = "dock_invoice"
# The rows add up to the total, so a person's correction is what makes the sum check fail or pass.
SUM = {"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total"}
FIELDS: list[dict[str, Any]] = [
    {"key": "invoice", "type": "text", "required": True},
    {
        "key": "line_items",
        "type": "list",
        "label": "Line items",
        "fields": [{"key": "description", "type": "text"}, {"key": "amount", "type": "money"}],
    },
    {"key": "total", "type": "money", "required": True},
]


def _row(line: str, description: str) -> dict[str, Any]:
    return {"quote": line, "page": 1, "cells": {"description": description, "amount": "4.50"}}


READ: dict[str, Any] = {
    "invoice": {"value": "DOCKFEE-2041", "quote": "Invoice DOCKFEE-2041", "page": 1},
    "line_items": {
        "rows": [
            _row("Pallet storage 4.50", "Pallet storage"),
            _row("Forklift hire 4.50", "Forklift hire"),
            _row("Cold room surcharge 4.50", "Cold room surcharge"),
            _row("Customs hold 4.50", "Customs hold"),
        ]
    },
    "total": {"value": "18.00", "quote": "Total 18.00", "page": 1},
}


def rules_folder(shared: Path, into: Path) -> Path:
    """`shared`'s fake-model rules with the dock invoice's answer added, written under `into` for the fake to read."""
    rules = json.loads((shared / "script.json").read_text())
    rules["rules"].append({"when": "^Fields:.*DOCKFEE-2041", "tool": "final_result", "arguments": READ})
    into.mkdir(parents=True, exist_ok=True)
    (into / "script.json").write_text(json.dumps(rules))
    return into


def read_it(files: httpx.Client, documents: httpx.Client) -> dict[str, Any]:
    """Uploads the invoice, makes its type with the sum check, and reads it; returns the extraction as served."""
    body = TEXT.encode()
    meta = {"name": "dock-invoice.txt", "size": len(body), "mime": "text/plain", "purpose": "case_attachment"}
    ticket = files.post("/v1/files/uploads", json={**meta, "digest": hashlib.sha256(body).hexdigest()}).json()["data"]
    files.put(own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body).raise_for_status()
    done = files.post(f"/v1/files/uploads/{ticket['fileId']}/complete").json()["data"]
    made = documents.post(
        "/v1/document-types",
        json={"id": TYPE_ID, "name": "Dock invoice", "fields": FIELDS, "checks": [SUM]},
    )
    made.raise_for_status()
    got = documents.post("/v1/documents/extractions", json={"fileId": done["file"]["id"], "documentTypeId": TYPE_ID})
    return got.json()["data"]  # type: ignore[no-any-return]
