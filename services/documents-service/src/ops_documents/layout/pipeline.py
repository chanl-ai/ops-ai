# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The layout-first pipeline end to end, on pages a reader already gave: the vision model on flagged regions, stacked
tables split, column sums, the language model mapping word ids to fields, then the unit and date checks. A failed
check marks or refuses a field; it never rewrites the value."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ops_documents.layout import checks, mapping, regions, tables
from ops_documents.layout.words import Page


@dataclass
class Read:
    fields: dict[str, dict[str, Any]]
    problems: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


def run(
    pages: list[Page],
    definitions: list[dict[str, Any]],
    vision: regions.Vision,
    language: mapping.Language,
    *,
    floor: float,
) -> Read:
    for page in pages:
        if page.readable:
            regions.read(page, vision)
            page.tables = [part for whole in page.tables for part in tables.split(whole, page)]
            checks.column_sums(page)
    got = mapping.extract(pages, definitions, language, floor=floor)
    checks.units(got, definitions)
    checks.dates(got, definitions)
    return Read(got, [p for page in pages for p in page.problems])
