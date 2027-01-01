# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Where an item's text names a fact. Charts' own words, a picture's description and a sheet's cells are not read for
names: they are drawn as written."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import cast

from pydantic import JsonValue

from ops_contracts import pieces as p

# An escaped character, which names nothing, or a fact's name.
NAMED = re.compile(rf"\\.|\{{({p.FACT_NAME})\}}", re.DOTALL)
_AS_WRITTEN = frozenset(
    {"id", "kind", "origin", "toConfirm", "fileId", "alt", "categories", "series", "target", "cells", "formats"}
)


def _strings(value: JsonValue) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for x in value:
            yield from _strings(x)
    elif isinstance(value, dict):
        for key, x in value.items():
            if key not in _AS_WRITTEN:
                yield from _strings(x)


def names(text: str) -> list[str]:
    """The facts `text` names, `\\{` being a typed brace."""
    return [m[1] for m in NAMED.finditer(text) if m[1]]


def named(pieces: Sequence[p.Piece], page: p.PageSettings) -> list[str]:
    """The facts the parts and the running lines name, each once, in the order they are first met."""
    held = [x.model_dump(mode="json", by_alias=True, exclude_none=True) for x in pieces]
    found = [name for text in _strings(cast(JsonValue, held)) for name in names(text)]
    zones = (page.header, page.first_header, page.footer, page.first_footer)
    for zone in zones:
        for line in (*zone.left, *zone.center, *zone.right) if zone is not None else ():
            found += [name for run in line if isinstance(run, p.ZoneText) for name in names(run.text)]
    return list(dict.fromkeys(found))
