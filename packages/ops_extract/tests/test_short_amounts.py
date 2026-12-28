"""Amounts written short (1.2m, USD 500K, 2.5bn). A money field reads the number times its scale, takes a currency word
that starts with a scale's letter (MXN, KES) for a currency, and gives no value for any other letter; a number field
keeps the 12 of 12m and sends it to a person, from a page or from a typed form field; a quote backs an amount only with
its scale; and a lookup table's band is read with the same scales."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from ops_contracts import amounts
from ops_contracts.field_values import normalise
from ops_extract.checks import in_quote
from ops_extract.forms_map import mapped
from ops_extract.result import scored
from ops_extract.shapes import FieldDefinition
from ops_ingest.reading import FormField
from ops_ingest.strategies import parse_band

# The console's typed corrections are held to the same table (apps/console/src/lib/read-state.test.ts).
TABLE = json.loads((Path(__file__).parents[2] / "contracts" / "amount-cases.json").read_text())
CASES = TABLE["money"]
MONEY: FieldDefinition = {"key": "limit", "type": "money"}
NUMBER: FieldDefinition = {"key": "term", "type": "number"}


def test_a_money_field_reads_a_short_amount_in_full_and_no_amount_from_another_letter() -> None:
    assert {text: list(normalise(MONEY, text)) for text, _, _ in CASES} == {t: [v, s] for t, v, s in CASES}
    lists = {
        "currencyWords": sorted(amounts.CURRENCY_WORDS), "beforeWords": sorted(amounts.BEFORE_WORDS),
        "currencySigns": amounts.CURRENCY_SIGNS, "dollarCountries": sorted(amounts.DOLLAR_COUNTRIES),
        "thousandths": sorted(amounts.THOUSANDTHS), "shortForms": list(amounts.SHORT_FORMS),
        "scales": {word: scale.log10() for word, scale in amounts.SCALES.items()},
    }  # fmt: skip
    assert lists == {name: TABLE[name] for name in lists}
    # A number read from a reply is kept to the cent as a printed one is, half a cent up.
    assert [normalise(MONEY, n) for n in (2.675, -2.675, 1200)] == [(2.68, 1.0), (-2.68, 1.0), (1200, 1.0)]


def test_a_number_field_keeps_the_number_and_doubts_a_letter_that_may_scale_it() -> None:
    texts = ("12m", "12 M", "1.2 million", "40k", "12 months", "160 C", "12")
    read = {t: normalise(NUMBER, t) for t in texts}
    assert read == {
        "12m": (12, 0.5), "12 M": (12, 0.5), "1.2 million": (1.2, 0.5), "40k": (40, 0.5),
        "12 months": (12, 0.9), "160 C": (160, 0.9), "12": (12, 1.0),
    }  # fmt: skip


@pytest.mark.parametrize(
    ("said", "quote", "value", "review"),
    [
        ("1.2m", "Facility limit 1.2m", 1200000, False),
        ("1.2m", "Facility limit USD 1.2 million, renewed yearly", 1200000, False),
        (1200000, "Facility limit 1.2m", 1200000, False),
        (1.2, "Facility limit 1.2m", 1.2, True),
        ("1.2x", "Facility limit 1.2x", None, True),
    ],
)
def test_an_extraction_saves_a_short_amount_in_full_and_sends_a_doubtful_one_to_a_person(
    said: str | float, quote: str, value: float | None, review: bool
) -> None:
    answer: Any = {"limit": {"value": said, "quote": quote, "page": 1}}
    _, out = scored([MONEY], answer, {1: quote}, set(), file_id="f_1", many=False, review_below=None, floor=0.8)
    saved = cast(Any, out)["fields"]["limit"]
    assert (saved["value"], saved["needsReview"], saved["extractedValue"]) == (value, review, said), saved


def test_a_typed_form_field_is_read_as_a_page_is() -> None:
    typed = [FormField(name=n, value=v, kind="text", page=1) for n, v in (("limit", "1.2m"), ("term", "12m"))]
    got = cast(Any, mapped([MONEY, NUMBER], typed, file_id="f_1"))
    assert {k: (f["value"], f["confidence"], f["needsReview"]) for k, f in got.items()} == {
        "limit": (1200000, 1.0, False),
        "term": (12, 0.5, True),
    }


def test_a_quote_backs_an_amount_only_with_its_scale() -> None:
    backs = {quote: [v for v in values if in_quote(MONEY, v, quote)] for quote, values, _ in TABLE["quotes"]}
    assert backs == {quote: backed for quote, _, backed in TABLE["quotes"]}


def test_a_lookup_tables_band_is_read_with_the_same_scales() -> None:
    bands = ("<= $250,000", "500k+", "$1.2 Million - 2.5bn", "750 thousand", "12 months", "5x+")
    assert [parse_band(b) for b in bands] == [
        (0, 250000), (500000, None), (1200000, 2500000000), (750000, 750000), None, None,
    ]  # fmt: skip
