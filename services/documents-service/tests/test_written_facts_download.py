# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A download of a document that names facts. By failure mode: the file prints `{name}` though the fact has a value,
or an empty gap when it has none, a value's marks are read as marks, or nobody is told what is missing."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from docx import Document
from docx.enum.text import WD_COLOR_INDEX

from ops_documents.exports import Exports
from ops_documents.store.exports import ExportRow
from ops_identity.acting_for import ACTING_FOR_KIND
from ops_store.jobs import Job

PIECES: list[dict[str, Any]] = [
    {"id": "pc_1", "kind": "text", "text": "Dear {client}, your rate is {rate}."},
    {"id": "pc_2", "kind": "table", "columns": ["Note"], "rows": [["{note}"]]},
]
PAGE: dict[str, Any] = {"header": {"left": [[{"kind": "text", "text": "For {client}"}]]}}
# A value is words only: nothing in it is a mark, a link or another fact.
MARKS = "**not bold** {client} [x](https://x.test)"
FIELDS = {"client": "Alder Street Bakery", "note": MARKS}
INFO: dict[str, dict[str, Any]] = {
    "client": {"label": "Client", "required": True, "missing": False},
    "note": {"missing": False},
    "rate": {"label": "Interest rate", "missing": True},
    "signer": {"label": "Signer", "required": True, "missing": True},
}
# What files-service says is left to fill in, passed on as it is.
TO_FILL: dict[str, Any] = {
    "count": 2,
    "items": [
        {"kind": "fact", "name": "rate", "words": "Interest rate", "pieceId": "pc_1"},
        {"kind": "fact", "name": "signer", "words": "Signer"},
    ],
}


def _exports() -> tuple[Exports, list[bytes], list[str]]:
    """The download jobs over stand-ins for the table, Files and the tokens: the files kept and how a job ended."""
    now = datetime.now(UTC)
    row = ExportRow(
        id="exp_1", team="team_ops", item_id="fil_1", requested_by="usr_1", requester_email="james@bank.test",
        format="docx", version=1, status="preparing", progress=0, error_code=None, error_message=None,
        key_hash="k", created_at=now, updated_at=now,
    )  # fmt: skip
    claims = {
        "kind": ACTING_FOR_KIND, "act": {"sub": "service:documents"}, "tenant_id": "t1", "team_id": "team_ops",
        "sub": "usr_1", "email": "james@bank.test",
    }  # fmt: skip
    token = f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()}.s"
    kept: list[bytes] = []
    ended: list[str] = []

    class Store:
        async def get(self, _: str) -> ExportRow:
            return row

        async def move(self, _: str, *, to: str, **__: object) -> None:
            ended.append(to)

        async def of_item(self, *_: object) -> list[ExportRow]:
            return []

    class Files:
        async def read_written(self, *_: object, **__: object) -> SimpleNamespace:
            return SimpleNamespace(
                kind="document",
                title="Letter",
                page=PAGE,
                pieces=PIECES,
                updated_at=None,
                version=1,
                fields=FIELDS,
                field_info=INFO,
                theme=None,
                to_fill=TO_FILL,
            )

        async def keep_export(self, *given: object, **__: object) -> None:
            kept.append(cast(bytes, given[4]))

        async def export_scans(self, *_: object, **__: object) -> dict[str, Any]:
            return {"version": 1, "data": []}

    class Tokens:
        async def token(self, **_: object) -> str:
            return token

    async def finish(*_: object) -> None:
        return None

    jobs = SimpleNamespace(jobs=SimpleNamespace(finish=finish))
    exports = Exports(cast(Any, Store()), cast(Any, Files()), cast(Any, Tokens), cast(Any, lambda: jobs))
    return exports, kept, ended


def test_the_word_file_holds_each_value_as_words_and_marks_a_missing_one() -> None:
    exports, kept, ended = _exports()
    asyncio.run(exports.run(Job(1, "team_ops", "exp_1", 1, 0, 1, "t1", "export")))
    assert ended == ["checking"], ended
    made = Document(io.BytesIO(kept[0]))
    body = made.paragraphs[0]
    assert body.text == "Dear Alder Street Bakery, your rate is [Interest rate]."
    marked = [r.text for r in body.runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW]
    assert marked == ["[Interest rate]"]
    cell = made.tables[0].rows[1].cells[0]
    assert cell.text == MARKS and not any(r.bold for r in cell.paragraphs[0].runs)
    assert [x.text for x in made.sections[0].header.paragraphs] == ["For Alder Street Bakery"]


def test_what_is_missing_is_said_before_the_file_is_made() -> None:
    exports, _, _ = _exports()
    who = cast(Any, SimpleNamespace(sub="usr_1", email="james@bank.test", tenant_id="t1", team_id="team_ops"))
    said = asyncio.run(exports.choices(who, "fil_1", None)).model_dump(mode="json", by_alias=True)
    assert said["toFill"] == TO_FILL
    assert "missing" not in said, "one list, not two"
