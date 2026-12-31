"""Field value types: the types a document type's field and a case type's field may have, and each type's canonical
form. A value is read in its type's form and scored by how much it had to change: as given (1.0), reformatted (0.9:
a date to ISO, a money string to a number, a rate's "%" and words dropped, an enum's case), or not a valid value
(None, 0). Extraction scores fields with it (ops_extract.checks); a case shows and checks its fields with it
(agents-service case_fields), without importing extraction. What counts as a value (`has_value`) and which required
fields have none (`required_empty`) is decided here too, so Confirm of a read (documents-service) and Approve of its
review (agents-service) agree.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, cast

from pydantic import JsonValue

FIELD_TYPES = ("text", "number", "money", "rate", "date", "boolean", "enum")
VALID, NORMALISED = 1.0, 0.9
# What a document prints for a true-or-false field, by the value it means: a word alone, never a number (1 and 0 may
# be a count). A ticked-box glyph is not here: reading one is the checkbox work's.
BOOLEAN_WORDS = {"true": True, "yes": True, "checked": True, "false": False, "no": False}
_NAMED_FORMATS = ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%Y/%m/%d")
# A numeric date's order is the document type's setting (`dateOrder`): 03/04/2026 is March 4 in a US levy and 3 April
# in a day-first one. A field with no setting reads month first, as a document type with none does. A date that only the
# other order can hold (17.09.2026 in a month-first type) is read in that one.
DATE_ORDERS = ("MDY", "DMY")
DEFAULT_DATE_ORDER = "MDY"
_NUMERIC_FORMATS = {
    "MDY": ("%m/%d/%Y", "%m.%d.%Y", "%m-%d-%Y"),
    "DMY": ("%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y"),
}
_CURRENCY = re.compile(r"[A-Za-z$€£¥]+")
# A number in a printed rate, with a decimal point or comma ("21.4", "21,4") or comma-grouped thousands ("1,250.5"). A
# sign counts only at the start of a number, so the dash of "3-5%" separates two numbers.
_RATE_NUMBER = re.compile(r"(?<![\w.,])-?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?)")
_BARE_RATE = re.compile(r"-?\d+(?:\.\d+)?")


class FieldSpec(Protocol):
    """A field definition as `normalise` reads it: any mapping with `get` (a document type's field TypedDict, a case
    type's field as a plain dict), read only, so a caller passes its own without a copy."""

    def get(self, key: str, /) -> object: ...


def as_number(raw: Any) -> tuple[float | None, float]:
    if isinstance(raw, bool):
        return None, 0.0
    if isinstance(raw, int | float):
        return float(raw), VALID
    if not isinstance(raw, str):
        return None, 0.0
    s = _CURRENCY.sub("", raw).replace(" ", "").replace("\u00a0", "")
    # 1.234,56: the comma is the decimal point.
    s = s.replace(".", "").replace(",", ".") if re.fullmatch(r"-?\d{1,3}(\.\d{3})+,\d+", s) else s.replace(",", "")
    try:
        return float(Decimal(s)), (VALID if s == raw.strip() else NORMALISED)
    except InvalidOperation:
        return None, 0.0


def rate_numbers(text: str) -> list[float]:
    """Every number a text prints, in order, with a decimal comma read as a point: "21,4 %" holds 21.4, where
    `as_number` would join its digits into 214."""
    out: list[float] = []
    for token in _RATE_NUMBER.findall(text):
        grouped = re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", token) is not None
        out.append(float(token.replace(",", "") if grouped else token.replace(",", ".")))
    return out


def as_rate(raw: Any) -> tuple[float | None, float]:
    """A rate as the percentage it prints, never rescaled: "21.4% APR", "2.0% per month" and "21,4 %" are 21.4, 2.0 and
    21.4, and a bare 0.214 stays 0.214, since nothing says whether a document meant 0.214% or 21.4%. A text with no
    number, or with two different ones ("2% to 5%"), is not a rate. Only a bare number (a JSON number, "21.4") is
    kept as given."""
    if isinstance(raw, bool):
        return None, 0.0
    if isinstance(raw, int | float):
        return float(raw), VALID
    if not isinstance(raw, str):
        return None, 0.0
    found = set(rate_numbers(raw))
    if len(found) != 1:
        return None, 0.0
    return found.pop(), (VALID if _BARE_RATE.fullmatch(raw.strip()) else NORMALISED)


def as_date(raw: Any, order: str = DEFAULT_DATE_ORDER) -> tuple[str | None, float]:
    if not isinstance(raw, str) or not raw.strip():
        return None, 0.0
    s = raw.strip()
    try:
        return date.fromisoformat(s).isoformat(), VALID
    except ValueError:
        pass
    first = order if order in DATE_ORDERS else DEFAULT_DATE_ORDER
    orders = (first, *(o for o in DATE_ORDERS if o != first))
    for fmt in (*_NAMED_FORMATS, *(f for o in orders for f in _NUMERIC_FORMATS[o])):
        try:
            return datetime.strptime(s, fmt).date().isoformat(), NORMALISED
        except ValueError:
            continue
    return None, 0.0


def as_boolean(raw: Any) -> tuple[bool | None, float]:
    """True or false from a JSON boolean, or from one of `BOOLEAN_WORDS` (the words true and false as given score 1.0,
    any other word or case 0.9); any other word, and any number, is not a value."""
    if isinstance(raw, bool):
        return raw, VALID
    if not isinstance(raw, str):
        return None, 0.0
    value = BOOLEAN_WORDS.get(raw.strip().casefold())
    if value is None:
        return None, 0.0
    return value, (VALID if raw == str(value).lower() else NORMALISED)


def normalise(field: FieldSpec, raw: Any) -> tuple[Any, float]:
    """The value in its type's canonical form and how much it was changed to get there: as given (1.0), reformatted
    (0.9: a date to ISO, a money string to a number, a rate's percent sign and words dropped, an enum's case, yes to
    true), or not a valid value (None, 0)."""
    kind = str(field.get("type") or "text")
    if kind == "boolean":
        return as_boolean(raw)
    if kind == "rate":
        return as_rate(raw)
    if kind in ("number", "money"):
        value, signal = as_number(raw)
        if value is not None and kind == "money":
            value = round(value, 2)
        return value, signal
    if kind == "date":
        return as_date(raw, str(field.get("dateOrder") or DEFAULT_DATE_ORDER))
    if kind == "enum":
        options = [str(o) for o in cast(list[Any], field.get("options") or [])]
        if isinstance(raw, str) and raw in options:
            return raw, VALID
        matched = next((o for o in options if isinstance(raw, str) and o.casefold() == raw.strip().casefold()), None)
        return (matched, NORMALISED) if matched is not None else (None, 0.0)
    if isinstance(raw, str | int | float) and not isinstance(raw, bool) and str(raw).strip():
        return str(raw).strip(), VALID
    return None, 0.0


class Record(Protocol):
    """A record's plain values by field key (a read's `values`, or what `rules.plain` returns), read only."""

    def get(self, key: str, /) -> JsonValue: ...


def has_value(value: JsonValue) -> bool:
    """Whether a plain value holds something: not null and not blank text, and for a list or group (rows, an object)
    at least one leaf under it that does. A row of nulls and blanks leaves its list empty. A false is a value, so a
    required checkbox read as unticked is filled."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(has_value(v) for v in value)
    if isinstance(value, dict):
        return any(has_value(v) for v in value.values())
    return True


def required_empty(fields: Sequence[FieldSpec], values: Record) -> list[str]:
    """The keys, in the fields' order, of the required fields with no value in `values`. The one rule Confirm of a
    read and Approve of its review both apply, so what counts as filled is the same on both."""
    keys = [str(f.get("key")) for f in fields if f.get("required")]
    return [k for k in keys if not has_value(values.get(k))]
