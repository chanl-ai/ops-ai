"""A model's JSON false for a true-or-false field: the answer schema takes it, and the quote that says "No" backs it,
so the read passes its checks instead of going to a person."""

from __future__ import annotations

from typing import Any

from ops_extract.checks import answer_schema, score
from ops_extract.prompt import schema_errors
from ops_extract.shapes import FieldDefinition

SMOKER: FieldDefinition = {"key": "smoker", "type": "boolean", "required": True}
PAGES = {1: "Applicant\nSmoker: No"}


def test_a_json_false_passes_the_schema_and_is_backed_by_the_quote_that_says_no() -> None:
    answer: dict[str, Any] = {"value": False, "quote": "Smoker: No", "page": 1}
    assert schema_errors({"smoker": answer}, answer_schema([SMOKER])) == []
    read = score(SMOKER, answer, PAGES, set(), file_id="fil_1", schema_below=None, floor=0.8)
    assert (read["value"], read["confidence"], read["needsReview"]) == (False, 1.0, False)
