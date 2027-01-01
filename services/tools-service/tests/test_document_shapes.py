# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What a model is told of a document's operations is written by hand, since the contract's own schema is several
times the length of all the document tools and is sent on every call. By failure mode: the contract gaining an
operation, a part, a field or a choice the model is never told of; an exception kept after its reason went."""

from __future__ import annotations

import json
import re
from typing import Any, cast

from pydantic import TypeAdapter

from ops_contracts import pieces as p
from ops_tools.modules.seed import DOCUMENT_TOOLS

# What the contract takes and chat is not offered: a name here is a decision, not an oversight.
NOT_OFFERED = {
    # The server's own.
    "origin": "where a part came from",
    "toConfirm": "set when a picture was read",
    "documentId": "part of origin",
    "pieceId": "part of origin",
    "changedSince": "part of origin",
    # The person sets these in the editor.
    "align": "editor formatting",
    "style": "editor formatting",
    "levels": "editor formatting",
    "caption": "editor formatting",
    "callout": "editor formatting",
    "columnWidths": "editor formatting",
    "totalRow": "editor formatting",
    "formats": "a sheet's number formats",
    "charts": "a sheet's charts",
    # Not offered to chat yet.
    "setTitle": "renaming an item",
    "slot": "a place in a slide's layout",
    "notes": "a slide's speaker notes",
    "size": "paper size",
    "A4": "paper size",
    "Letter": "paper size",
    "Legal": "paper size",
    "orientation": "paper turn",
    "portrait": "paper turn",
    "landscape": "paper turn",
    "margins": "page margins",
    "top": "page margins",
    "bottom": "page margins",
    "differentFirstPage": "a first page's own header",
    "firstHeader": "a first page's own header",
    "firstFooter": "a first page's own header",
}


def _names(node: object, out: set[str]) -> None:
    """Every operation, field and choice a JSON schema holds."""
    if isinstance(node, dict):
        held = cast(dict[str, Any], node)
        out |= set(held.get("properties", {}))
        out |= {v for v in [*held.get("enum", []), held.get("const")] if isinstance(v, str)}
        for value in held.values():
            _names(value, out)
    elif isinstance(node, list):
        for value in cast(list[object], node):
            _names(value, out)


def test_the_model_is_told_of_everything_the_contract_takes() -> None:
    held: set[str] = set()
    _names(TypeAdapter(list[p.Operation]).json_schema(by_alias=True), held)
    told = json.dumps(DOCUMENT_TOOLS, ensure_ascii=False)
    missing = {n for n in held if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", told)}
    assert missing - set(NOT_OFFERED) == set(), "describe these in modules/seed.py, or say in NOT_OFFERED why not"
    assert set(NOT_OFFERED) - held == set(), "these left the contract"
