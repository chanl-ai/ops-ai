# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-250 Every fixture of four document types is read end to end, sdk layer, check 11:
docs/usecases/documents-service/every-fixture-is-read-end-to-end.md. A developer corrects a cell, adds a row and
confirms a group of a dock invoice's read through the Python SDK in sdk/python, the code of the docs page "Correct a
document read" (docs/sdk/python.md); a stale revision raises Conflict and writes nothing. The fake model answers the
invoice, so no model is paid for."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import dock_invoice
import httpx
from usecase_harness import ROOT, check, fake_openai, finish, in_team, kb, models

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import Conflict, OpsAI

RULES = ROOT / "services" / "documents-service" / "tests" / "fixtures" / "fake-model"


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc250-sdk-") as tmp,
        fake_openai(dock_invoice.rules_folder(RULES, Path(tmp) / "fake-model")) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(Path(tmp) / "files", models_url=models_url, document_types=True) as knowledge,
        httpx.Client(base_url=knowledge.files_url, headers=in_team("team_ops"), timeout=60) as files,
        httpx.Client(base_url=knowledge.documents_url, headers=in_team("team_ops"), timeout=180) as documents,
    ):
        extraction_id = dock_invoice.read_it(files, documents)["id"]
        # The stack under test names the person by the team header alone, so the client carries it in its own http client.
        ops = OpsAI.anonymous("http://127.0.0.1", services={"documents": knowledge.documents_url}, http=documents)

        # The docs page's snippet, as written there.
        docs = ops.raw.documents
        read = docs.documents_get_extraction(extraction_id)
        rev = read["revision"]
        read = docs.documents_correct_field(extraction_id, "line_items", {"path": "line_items[0].amount", "value": "5.50", "revision": rev})
        corrected = read["summary"]["checksFailed"]
        read = docs.documents_add_row(extraction_id, {"list": "line_items", "index": 4, "cells": {"description": "Fee", "amount": "-1.00"}, "revision": read["revision"]})
        read = docs.documents_confirm_fields(extraction_id, {"paths": ["invoice"], "revision": read["revision"]})
        stale = None
        try:
            docs.documents_remove_row(extraction_id, {"list": "line_items", "index": 1, "revision": rev})
        except Conflict as refused:
            stale = refused
            read = docs.documents_get_extraction(extraction_id)
        actions = [(c["field"], c["action"]) for c in read["corrections"]]
        check(
            "11 the SDK corrects a cell, adds a row and confirms a group, and a stale remove raises Conflict and writes nothing",
            corrected == ["lines_add_up"]
            and read["summary"]["checksFailed"] == []
            and stale is not None
            and len(read["fields"]["line_items"]["rows"]) == 5
            and actions == [("line_items[0].amount", "set"), ("line_items[4]", "add_row"), ("invoice", "confirm")],
            {"corrected": corrected, "stale": repr(stale), "rows": len(read["fields"]["line_items"]["rows"]), "actions": actions},
        )  # fmt: skip


main()
finish()
