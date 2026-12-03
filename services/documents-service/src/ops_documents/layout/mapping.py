# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The language model maps word ids to fields. It sees the words with their ids and page boxes and answers ids only;
the value is built from those words' text, so it cannot write a value that is not on the page.

A field's answer is refused (`rejected`) when it names an id the pages do not hold (no_source) or a struck word
(struck), unless the field's definition sets `readsStruck` (a field whose job is to name what was struck out). It
goes to review when a word is handwritten, below the confidence floor, or flagged by a check."""

from __future__ import annotations

from typing import Any, Protocol

from ops_documents.layout.words import Page, Word


class Language(Protocol):
    def map(self, definitions: list[dict[str, Any]], words: list[dict[str, Any]]) -> dict[str, list[str]]: ...


def offered(pages: list[Page]) -> list[dict[str, Any]]:
    """What the language model sees: each readable word with its id, page, box and marks."""
    return [
        {"id": w.id, "page": w.page, "text": w.text, "box": [w.box.x0, w.box.y0, w.box.x1, w.box.y1],
         "struck": w.struck, "handwritten": w.handwritten}
        for p in pages if p.readable for w in p.words
    ]  # fmt: skip


def _flagged(pages: list[Page]) -> set[str]:
    return {i for p in pages for problem in p.problems for i in problem.get("words", "").split()}


def _value(definition: dict[str, Any], words: list[Word], floor: float, flagged: set[str]) -> dict[str, Any]:
    ids = [w.id for w in words]
    quote = " ".join(w.text for w in words)
    # The words as printed are the quote; the value drops punctuation that only ends the line ("DUNMORE-REYES,").
    value = quote.rstrip(",;:")
    confidence = min(w.confidence for w in words)
    review = confidence < floor or any(w.handwritten for w in words) or bool(flagged & set(ids))
    return {"value": value, "sources": ids, "quote": quote, "confidence": confidence, "needsReview": review}


def extract(
    pages: list[Page], definitions: list[dict[str, Any]], language: Language, *, floor: float
) -> dict[str, dict[str, Any]]:
    """Every field with its value and source word ids. A file with no readable page answers every field unread and
    never asks the model."""
    words = offered(pages)
    if not words:
        return {d["field"]: {"value": None, "sources": [], "unread": True} for d in definitions}
    by_id = {w.id: w for p in pages if p.readable for w in p.words}
    answers, flagged = language.map(definitions, words), _flagged(pages)
    got = dict[str, dict[str, Any]]()
    for d in definitions:
        ids = list(answers.get(d["field"]) or [])
        if not ids:
            got[d["field"]] = {"value": None, "sources": [], "needsReview": bool(d.get("required"))}
        elif any(i not in by_id for i in ids):
            got[d["field"]] = {"value": None, "sources": ids, "rejected": "no_source", "needsReview": True}
        elif not d.get("readsStruck") and any(by_id[i].struck for i in ids):
            got[d["field"]] = {"value": None, "sources": ids, "rejected": "struck", "needsReview": True}
        else:
            got[d["field"]] = _value(d, [by_id[i] for i in ids], floor, flagged)
    return got
