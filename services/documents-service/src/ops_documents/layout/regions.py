# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Flagged regions: only these go to the vision model, one region per call, never the whole page.

- chart: the model returns columns and named series; a series becomes a table row only when its name is a word printed
  on the page and, when the legend gives a swatch colour, the series was read from that colour. Otherwise it is a
  problem (series_unnamed, series_swapped) and holds no data.
- struck: the model names which of the region's words are struck through; they stay on the page, marked struck.
- handwriting: the model's reading becomes a new word marked handwritten, with the model's confidence."""

from __future__ import annotations

from typing import Any, Protocol

from ops_documents.layout.words import Page, Region, Table, Word
from ops_extract.checks import fold


class Vision(Protocol):
    def look(self, region: Region, page: Page) -> dict[str, Any]: ...


def _problem(page: Page, check: str, why: str) -> dict[str, str]:
    problem = {"check": check, "why": why}
    page.problems.append(problem)
    return problem


def printed(name: str, page: Page) -> list[Word]:
    """The first run of consecutive words on the page that spells `name` (a legend entry may be several words)."""
    want = fold(name).split()
    words = [w for w in page.words if w.text.strip()]
    for i in range(len(words) - len(want) + 1):
        if [fold(w.text) for w in words[i : i + len(want)]] == want:
            return words[i : i + len(want)]
    return []


def _chart(region: Region, answer: dict[str, Any], page: Page) -> list[dict[str, str]]:
    raw: list[Any] = answer.get("columns") or []
    columns = [str(c) for c in raw]
    head = [Word(f"{region.id}:c{i}", page.number, c, region.box) for i, c in enumerate(columns)]
    grid: list[list[list[str]]] = [[[], *[[w.id] for w in head]]]
    problems, added = list[dict[str, str]](), list[Word](head)
    all_series: list[dict[str, Any]] = answer.get("series") or []
    for j, series in enumerate(all_series):
        name = str(series.get("name") or "")
        legend = printed(name, page) if name.strip() else []
        if not legend:
            problems.append(
                _problem(page, f"series_unnamed:{region.id}", f"series {j} has no name printed on the page")
            )
            continue
        colour = series.get("colour")
        if legend[0].colour and colour and fold(str(colour)) != fold(legend[0].colour):
            problems.append(
                _problem(page, f"series_swapped:{region.id}", f"{name} was read from another series' colour")
            )
            continue
        values = [
            Word(f"{region.id}:s{j}:v{i}", page.number, str(v), region.box) for i, v in enumerate(series["values"])
        ]
        added += values
        grid.append([[w.id for w in legend], *[[v.id] for v in values]])
    page.words += added
    page.tables.append(Table(id=region.id, page=page.number, grid=grid))
    return problems


def read(page: Page, vision: Vision) -> list[dict[str, str]]:
    """Ask the vision model about each flagged region of the page and fold its answers into the page."""
    problems = list[dict[str, str]]()
    for region in page.regions:
        answer = vision.look(region, page)
        if region.kind == "chart":
            problems += _chart(region, answer, page)
        elif region.kind == "struck":
            struck = set(answer.get("struck") or [])
            for w in page.words:
                w.struck = w.struck or w.id in struck
        else:
            text = str(answer.get("text") or "").strip()
            if text:
                confidence = float(answer.get("confidence") or 0)
                page.words.append(Word(f"{region.id}:w0", page.number, text, region.box, confidence, handwritten=True))
            else:
                problems.append(_problem(page, f"handwriting_unread:{region.id}", "the handwriting could not be read"))
    return problems
