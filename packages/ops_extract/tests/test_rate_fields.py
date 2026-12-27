"""A rate field (a printed 21.4% APR or 2.0% per month), by failure mode: the percentage read as text, so it scores
against "21.4% APR" and never matches a 21.4 in a test set; a decimal comma read as thousands (21,4 % became 214); a
bare 0.214 scaled to 21.4; two rates in one value ("2% to 5%") taken as one of them; a document type refused for
declaring the type."""

from __future__ import annotations

from typing import Any

import pytest

from ops_contracts.field_values import FIELD_TYPES, NORMALISED, VALID, normalise
from ops_extract.checks import score
from ops_extract.shapes import FieldDefinition, shape_problems

RATE: FieldDefinition = {"key": "apr", "type": "rate", "required": True}
PAGES = {1: "Annual percentage rate: 21.4% APR\nLate fee 2.0% per month", 2: "Taux annuel 21,4 % par an"}


@pytest.mark.parametrize(
    ("raw", "value", "signal"),
    [
        ("21.4%", 21.4, NORMALISED),
        ("21.4 %", 21.4, NORMALISED),
        ("21.4% APR", 21.4, NORMALISED),
        ("2.0% per month", 2.0, NORMALISED),
        ("21.4 percent", 21.4, NORMALISED),
        ("21,4 %", 21.4, NORMALISED),
        ("21.4% (21.4% APR)", 21.4, NORMALISED),
        (21.4, 21.4, VALID),
        (5, 5.0, VALID),
        ("21.4", 21.4, VALID),
        ("0.214", 0.214, VALID),
        ("2% to 5%", None, 0.0),
        ("APR", None, 0.0),
        ("", None, 0.0),
    ],
)
def test_a_rate_is_its_percentage_as_a_number_and_never_rescaled(raw: Any, value: float | None, signal: float) -> None:
    assert normalise(RATE, raw) == (value, signal)


@pytest.mark.parametrize(
    ("said", "page", "quote", "value", "confidence"),
    [
        ("21.4% APR", 1, "21.4% APR", 21.4, 0.9),
        ("2.0% per month", 1, "Late fee 2.0% per month", 2.0, 0.9),
        ("21,4 %", 2, "Taux annuel 21,4 % par an", 21.4, 0.9),
        (21.4, 1, "21.4% APR", 21.4, 1.0),
        (18.0, 1, "21.4% APR", 18.0, 0.0),
    ],
)
def test_a_rate_scores_against_the_percentage_the_quote_prints(
    said: Any, page: int, quote: str, value: float, confidence: float
) -> None:
    answer = {"value": said, "quote": quote, "page": page}
    got = score(RATE, answer, PAGES, set(), file_id="fil_1", schema_below=None, floor=0.8)
    assert (got["value"], got["confidence"]) == (value, confidence), got
    assert "rejected" not in got, got


def test_a_document_type_may_declare_a_rate_field() -> None:
    fields: list[Any] = [{"key": "apr", "label": "APR", "type": "rate"}, {"key": "lender", "type": "text"}]
    assert shape_problems(fields, many=False, leaf_types=FIELD_TYPES) == []
