# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A download of a document with a look of its own. By failure mode: the default look differs from a document with
none; a colour, face or size does not reach the Word file."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import zipfile
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from ops_documents.exports import Exports
from ops_documents.store.exports import ExportRow
from ops_identity.acting_for import ACTING_FOR_KIND
from ops_store.jobs import Job

PIECES: list[dict[str, Any]] = [
    {"id": "pc_1", "kind": "heading", "level": 1, "text": "Offer"},
    {"id": "pc_2", "kind": "text", "text": "Words", "attrs": {"style": "callout"}},
    {"id": "pc_3", "kind": "table", "columns": ["Note"], "rows": [["One"]], "title": "Fees"},
    {"id": "pc_4", "kind": "chart", "type": "bar", "categories": ["A"], "series": [{"name": "S", "values": [1]}]},
    {"id": "pc_5", "kind": "figures", "items": [{"value": "7%", "label": "Rate"}, {"value": "3", "label": "Years"}]},
]
PAGE: dict[str, Any] = {"header": {"left": [[{"kind": "text", "text": "Harbor"}]]}}
# Today's look, as a theme that sets it reads.
DEFAULTS: dict[str, Any] = {
    "headingFont": "Cambria",
    "textFont": "Calibri",
    "textSize": 11,
    "colors": {
        "brand": "143F33",
        "accent": "C98412",
        "text": "1F2925",
        "muted": "5D6963",
        "line": "D3DAD6",
        "tint": "F1F5F3",
        "onBrand": "FFFFFF",
    },
    "chart": ["05893E", "009A9B", "796EDA", "DA950B", "E6443D"],
}
OWN: dict[str, Any] = {
    "headingFont": "Georgia",
    "textFont": "Arial",
    "textSize": 10,
    "colors": {
        "brand": "7A1F1F",
        "accent": "112233",
        "text": "222222",
        "muted": "666666",
        "line": "E0CCCC",
        "tint": "F8F0F0",
        "onBrand": "FFFFFF",
    },
    "chart": ["ABCDEF"],
}


def _made(theme: dict[str, Any] | None) -> bytes:
    """The Word file the download job keeps for these parts in this look."""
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

    class Store:
        async def get(self, _: str) -> ExportRow:
            return row

        async def move(self, _: str, **__: object) -> None:
            return None

    class Files:
        async def read_written(self, *_: object, **__: object) -> SimpleNamespace:
            return SimpleNamespace(
                title="Offer", page=PAGE, pieces=PIECES, updated_at=None, fields={}, field_info={}, theme=theme
            )

        async def keep_export(self, *given: object, **__: object) -> None:
            kept.append(cast(bytes, given[4]))

    class Tokens:
        async def token(self, **_: object) -> str:
            return token

    async def finish(*_: object) -> None:
        return None

    jobs = SimpleNamespace(jobs=SimpleNamespace(finish=finish))
    exports = Exports(cast(Any, Store()), cast(Any, Files()), cast(Any, Tokens), cast(Any, lambda: jobs))
    asyncio.run(exports.run(Job(1, "team_ops", "exp_1", 1, 0, 1, "t1", "export")))
    return kept[0]


def _parts(data: bytes) -> dict[str, bytes]:
    """What the file holds, part by part, a chart's workbook opened too. Left aside: the archive's own timestamps, and
    `docProps/core.xml` of a workbook, which holds the second it was made."""
    out: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as held:
        for name in held.namelist():
            if name.endswith(".xlsx"):
                out |= {
                    f"{name}/{inner}": kept
                    for inner, kept in _parts(held.read(name)).items()
                    if inner != "docProps/core.xml"
                }
            else:
                out[name] = held.read(name)
    return out


def test_no_theme_and_a_theme_of_the_default_settings_make_the_same_file() -> None:
    plain, made = _parts(_made(None)), _parts(_made(DEFAULTS))
    assert made.keys() == plain.keys()
    assert [name for name in plain if made[name] != plain[name]] == []


def test_the_word_file_takes_the_faces_sizes_and_colours_of_the_theme() -> None:
    data = _made(OWN)
    made = cast(Any, Document(io.BytesIO(data)))
    normal, heading = made.styles["Normal"].font, made.styles["Heading 1"].font
    assert (normal.name, normal.size, normal.color.rgb) == ("Arial", Pt(10), RGBColor.from_string("222222"))
    assert (heading.name, heading.color.rgb) == ("Georgia", RGBColor.from_string("7A1F1F"))
    fills = {x.get(qn("w:fill")) for x in made.element.body.iter(qn("w:shd"))}
    assert {"7A1F1F", "F8F0F0"} <= fills, fills
    assert made.sections[0].header.paragraphs[0].runs or made.sections[0].header.tables
    words = b"".join(_parts(data).values())
    assert b'val="ABCDEF"' in words, "the chart takes the theme's series colours"
    assert not [c for c in (b"143F33", b"C98412", b"1F2925", b"5D6963", b"D3DAD6", b"F1F5F3", b"05893E") if c in words]
