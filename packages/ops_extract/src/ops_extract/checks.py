"""Extracted-field checks: a field's confidence comes from signals these checks verify, never from the
model. The quote the model gives must be on the page it cites; the value must be a valid value of its type; a page
read by OCR counts for less. A field needs a person when its confidence is below the highest of its own threshold, the
schema's and the workspace floor, or when it is always reviewed, so no step can set a threshold below the floor.

Pure functions only: the caller (files-service's extraction API, the engine's Extract from file step) parses the file
and calls the model, then hands the answers here.
"""

from __future__ import annotations

import re
import unicodedata

import regex

# The value types and their canonical forms are shared with case types (ops_contracts.field_values).
from ops_contracts.field_values import (
    BOOLEAN_WORDS,
    DEFAULT_DATE_ORDER,
    NORMALISED,
    as_date,
    as_number,
    normalise,
    rate_numbers,
)
from ops_extract.shapes import GROUP, LIST, FieldDefinition, children, kind_of
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import Malformed, entries

# Signals (research): quote exact 1.0, found after folding 0.85, not found 0; value valid as given 1.0,
# normalised 0.9, invalid 0; a page read by OCR multiplies by its words' recognition confidence when the reader kept
# it (a layout), else by 0.7.
EXACT, FOLDED = 1.0, 0.85
OCR_FACTOR = 0.7
# The longest a field's `pattern` may take on one value.
PATTERN_SECONDS = 0.05
DEFAULT_FLOOR = 0.8

_SPACE = re.compile(r"\s+")
_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"})

# A field's cleanup rules (`clean`), run on the model's text before the field's other rules and its score, for
# copying habits a description does not stop: a trailing comma after a name, a masked number given whole, a label kept
# with its value. Each is opt-in per field, so a value that needs its punctuation keeps it.
# The rule a rejected value broke, on the field's result as `rejected`.
REJECTED_TYPE = "type"
TRIM_PUNCTUATION = "trimPunctuation"
LAST_FOUR = "lastFour"
STRIP_LABEL = "stripLabel"
CLEAN_RULES = (TRIM_PUNCTUATION, LAST_FOUR, STRIP_LABEL)
_TRAILING = re.compile(r"[\s,;:]+$")
# A label is a short run of words starting with a letter, then a colon and space: "Case reference: ", "Release: ".
_LABEL = re.compile(r"^[A-Za-z][A-Za-z .#/()'-]{0,39}:\s+(?=\S)")


def fold(text: str) -> str:
    """Text compared loosely: Unicode-normalised, curly quotes and dashes made plain, case and runs of space ignored."""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", text).translate(_QUOTES)).strip().casefold()


def ground(quote: str | None, page: int | None, pages: dict[int, str]) -> float:
    """How well a quote is found on the page it cites: exactly, after folding, or not at all (0, so an invented quote
    is never accepted, whatever the value)."""
    if not quote or not quote.strip() or page is None or page not in pages:
        return 0.0
    text = pages[page]
    if quote in text:
        return EXACT
    return FOLDED if fold(quote) in fold(text) else 0.0


# Markdown's strike-through (`docs/markdown.py` writes crossed-out words as ~~x~~ and tells readers they are not
# current); readers still copy them into values.
_STRUCK = re.compile(r"~~(.+?)~~", re.S)


def _word(w: str) -> str:
    return fold(w).strip(".,;:()\"'")


def unstruck(value: str, page: str) -> tuple[str, list[str]]:
    """The value without the words its page prints only crossed out, and those words. A word also printed outside a
    strike on the page stays, so a crossed-out repeat of a current word is kept."""
    inside = {_word(w) for m in _STRUCK.findall(page) for w in m.split()}
    gone = inside - {_word(w) for w in _STRUCK.sub(" ", page).split()} - {""}
    if not gone:
        return value, []
    kept, dropped = list[str](), list[str]()
    for w in value.split():
        (dropped if _word(w) in gone else kept).append(w)
    return " ".join(kept), dropped


_WORD = re.compile(r"[^\W\d_]+")
# "No" before a number or "of" abbreviates "number" ("Policy No. 4471", "No. of dependents"); it answers nothing.
_NUMBER_SIGN = re.compile(r"\.?\s*#?\s*\d|\.\s+of\b")
# "checked" and "ticked" say true on their own and false after a negation; "unchecked" and "unticked" say false.
_TICKS = {"checked": True, "ticked": True, "unchecked": False, "unticked": False}
# A box or signature line as a transcribed page prints it, and the ballot boxes a Word file prints; [?] is one too
# faint to call.
_MARK = re.compile(r"\[(x| ?|\?|signed|not signed)\]|[\u2610\u2611\u2612]")
_ON = {"[x]", "[signed]", "\u2611", "\u2612"}
_UNSURE = "[?]"
# A label with one of these says the opposite of its tick, or may.
_NEGATIONS = {"not", "no", "never", "none", "without", "false"}


def _marked_meanings(text: str, marks: list[re.Match[str]]) -> set[bool]:
    """What a folded quote's marks say for a true-or-false field. A mark stands before its label: a ticked box beside
    yes or no answers that word, any other box answers whether it is ticked. Nothing when a mark is too faint, when only
    empty yes and no boxes are quoted, or when a ticked label holds a negation, whose tick can mean either."""
    said: set[bool] = set()
    for i, mark in enumerate(marks):
        if mark.group() == _UNSURE:
            return set()
        label = text[mark.end() : marks[i + 1].start() if i + 1 < len(marks) else len(text)]
        words = _WORD.findall(re.sub(r"n't\b", " not", label))
        option = BOOLEAN_WORDS.get(words[0]) if len(words) == 1 else None
        if mark.group() in _ON:
            if option is None and _NEGATIONS.intersection(words):
                return set()
            said.add(True if option is None else option)
        elif option is None:
            said.add(False)
    return said


def _boolean_meanings(quote: str) -> set[bool]:
    """The values a quote says for a true-or-false field: yes, true and a tick word (`_TICKS`) say true, no and false
    say false, and a "not" right before the word turns it round. Whole words only, so "Policy No. 4471" says nothing,
    "Box not checked" and "Not true" say false. A quote that says both ("Yes, no changes") returns both. A quote with a
    box or signature mark is read by its marks (`_marked_meanings`)."""
    text = re.sub(r"n't\b", " not", fold(quote))
    if marks := list(_MARK.finditer(text)):
        return _marked_meanings(text, marks)
    words = list(_WORD.finditer(text))
    said: set[bool] = set()
    for i, found in enumerate(words):
        word = found.group()
        if word == "no" and _NUMBER_SIGN.match(text, found.end()):
            continue
        meant = _TICKS.get(word, BOOLEAN_WORDS.get(word))
        if meant is not None:
            said.add(meant != (i > 0 and words[i - 1].group() == "not"))
    return said


def in_quote(field: FieldDefinition, value: JsonValue, quote: str | None) -> bool:
    """Whether the value is what the quote says, so a true quote cannot carry an invented value: a number or money
    amount or rate is one of the quote's numbers, a date is one of its dates, a true or false has a word in the quote
    that means it (yes, no, checked), text and enum values appear in it."""
    if not quote or value is None:
        return False
    kind = str(field.get("type") or "text")
    if kind == "boolean":
        # The value is read in its canonical form, so the word it was printed as ("No" for false) is not in it. A quote
        # that says both meanings backs neither: whichever the model answered is a guess.
        return isinstance(value, bool) and _boolean_meanings(quote) == {value}
    if kind in ("number", "money", "rate"):
        if not isinstance(value, int | float | str):
            raise Malformed(f"{kind} value {value!r} is not a number")
        if kind == "rate":
            # Parsed as the value was (a decimal comma is a point), and compared to the printed precision: 5.12 is not
            # the 5.125 a quote prints, which the cent tolerance below would pass.
            return any(abs(n - float(value)) < 1e-6 for n in rate_numbers(quote))
        numbers = [as_number(m)[0] for m in re.findall(r"-?[\d][\d.,\s]*\d|\d", quote)]
        return any(n is not None and abs(n - float(value)) < 0.005 for n in numbers)
    if kind == "date":
        order = str(field.get("dateOrder") or DEFAULT_DATE_ORDER)
        return str(value) in {d for d in (as_date(m, order)[0] for m in _date_candidates(quote)) if d}
    return fold(str(value)) in fold(quote) or fold(str(value)) in fold(_STRUCK.sub(" ", quote))


def _date_candidates(text: str) -> list[str]:
    """Substrings of `text` that may be a date: ISO, numeric with / . -, or with a month name."""
    patterns = (
        r"\d{4}-\d{2}-\d{2}",
        r"\d{4}/\d{1,2}/\d{1,2}",
        r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}",
        r"\d{1,2} [A-Za-z]{3,9} \d{4}",
        r"[A-Za-z]{3,9} \d{1,2}, \d{4}",
    )
    return [m for p in patterns for m in re.findall(p, text)]


def threshold(field: FieldDefinition, schema_below: float | None, floor: float) -> float:
    """The confidence a field must reach: the highest of its own, the schema's and the workspace floor."""
    below = field.get("reviewBelow") or 0
    if not isinstance(below, int | float | str):
        raise Malformed(f"reviewBelow {below!r} is not a number")
    return max(float(below), float(schema_below or 0), floor)


def quote_confidence(quote: str | None, words: dict[str, float] | None) -> float:
    """An OCR'd quote's confidence: the mean of its words' recognition confidence, or OCR_FACTOR when the reader kept
    none for this page or none of the quote's words were recognised alone."""
    if not quote or not words:
        return OCR_FACTOR
    found = [words[w] for w in fold(quote).split() if w in words]
    return sum(found) / len(found) if found else OCR_FACTOR


def _without_own_label(field: FieldDefinition, text: str) -> str:
    """A value without the field's own label and colon in front ("Name: Ada Bell" for the field Name). Another word
    before a colon stays, since a title may hold one; `stripLabel` takes off any label."""
    head, colon, rest = text.partition(":")
    own = {fold(str(field.get("label") or "")), fold(str(field["key"]).replace("_", " "))} - {""}
    return rest.strip() if colon and rest.strip() and fold(head) in own else text


def cleaned(field: FieldDefinition, raw: JsonValue) -> tuple[JsonValue, list[str]]:
    """The model's value without the field's own label, then after the field's cleanup rules, in the order the field
    lists them, and the rules that changed it. Anything but text is left as it is; so is a last four when the value has
    fewer than four digits."""
    if not isinstance(raw, str):
        return raw, []
    text = _without_own_label(field, raw)
    changed = [STRIP_LABEL] if text != raw else list[str]()
    for rule in entries(field.get("clean")):
        before = text
        if rule == TRIM_PUNCTUATION:
            text = _TRAILING.sub("", text)
        elif rule == STRIP_LABEL:
            text = _LABEL.sub("", text.strip())
        elif rule == LAST_FOUR:
            digits = re.sub(r"\D", "", text)
            text = digits[-4:] if len(digits) >= 4 else text
        if text != before and rule not in changed:
            changed.append(str(rule))
    return text, changed


def broken_rule(field: FieldDefinition, raw: JsonValue) -> str | None:
    """Which of the field's own rules the model's value breaks: `emptyWhen`, phrases that mean the document
    gives no value ("Not supplied on this form"), or `pattern`, a regular expression the whole value must match (a
    full SSN, so a masked "***-**-4321" is not one). None when it keeps both."""
    text = str(raw).strip()
    for phrase in entries(field.get("emptyWhen")):
        if not isinstance(phrase, str):
            raise Malformed(f"emptyWhen holds {phrase!r}, not text")
        if fold(text) == fold(phrase) or fold(text).startswith(fold(phrase)):
            return "emptyWhen"
    pattern = field.get("pattern")
    if isinstance(pattern, str) and pattern:
        # A team writes the pattern and the model writes the text, so a pattern that backtracks badly could hold the
        # extraction for minutes on `re`; `regex` gives up after PATTERN_SECONDS, and a value that cannot be checked
        # in time is treated as not matching.
        try:
            if regex.fullmatch(pattern, text, timeout=PATTERN_SECONDS) is None:
                return "pattern"
        except TimeoutError:
            return "pattern"
    return None


def score(
    field: FieldDefinition,
    answer: Json | None,
    pages: dict[int, str],
    ocr_pages: set[int],
    *,
    file_id: str,
    schema_below: float | None,
    floor: float,
    word_confidence: dict[int, dict[str, float]] | None = None,
    in_row: bool = False,
) -> Json:
    """One field's result: the normalised value, what the model said, the confidence from the signals, whether a person
    must check it, and where it came from. `in_row` is a cell of a list row, which may print a word for an amount."""
    said_value = (answer or {}).get("value")
    raw, tidied = cleaned(field, said_value)
    quote = (answer or {}).get("quote")
    page = (answer or {}).get("page")
    page = int(page) if isinstance(page, int | float) and not isinstance(page, bool) else None
    struck: list[str] = []
    if isinstance(raw, str) and page in pages:
        raw, struck = unstruck(raw, pages[page])
    missing = raw is None or (isinstance(raw, str) and not raw.strip())
    rule = None if missing else broken_rule(field, raw)
    if rule is not None:
        # The value breaks a rule the document type sets: kept as what the model said, never used, and marked, so a
        # person sees why the field is empty (a masked SSN offered as the full number, a placeholder as an address).
        return {
            "value": None,
            "extractedValue": said_value,
            "confidence": 0.0,
            "needsReview": True,
            "rejected": rule,
            "citation": {"fileId": file_id, "page": page, "quote": quote},
        }
    if missing:
        # Nothing found carries no confidence: a required field goes to a person, an optional one has nothing to check.
        # A box or signature too faint to call is something found, so it goes to a person either way.
        faint = isinstance(quote, str) and _UNSURE in quote
        return {
            "value": None,
            "extractedValue": None,
            "confidence": None,
            "needsReview": faint or bool(field.get("required")) or bool(field.get("alwaysReview")),
            "citation": {"fileId": file_id, "page": page, "quote": quote} if faint else None,
        }
    value, valid = normalise(field, raw)
    said = str(quote) if quote is not None else None
    word = zero_amount_word(field, raw) if in_row else None
    if word is not None:
        # Free, Included or Waived where a row's amount goes: an amount of 0, and the word the quote must print.
        value, valid = 0.0, NORMALISED
        backed = said is not None and re.search(rf"\b{re.escape(word)}\b", fold(said)) is not None
    else:
        backed = in_quote(field, value, said)
    # The quote must be on its page and must say the value: either failing means nothing backs the value.
    confidence = ground(said, page, pages) * valid * (1.0 if backed else 0.0)
    if page in ocr_pages:
        confidence *= quote_confidence(said, (word_confidence or {}).get(page))
    confidence = round(confidence, 3)
    review = bool(field.get("alwaysReview")) or confidence < threshold(field, schema_below, floor)
    result: Json = {
        "value": value,
        "extractedValue": said_value,
        "confidence": confidence,
        "needsReview": review,
        "citation": {"fileId": file_id, "page": page, "quote": quote},
    }
    if tidied:
        result["cleaned"] = [*tidied]
    if struck:
        result["struck"] = [*struck]
    if value is None:
        # Said, but not a valid value of the field's type (a date of 41/18/2026): named, so a re-read is asked why.
        result["rejected"] = REJECTED_TYPE
    return result


_QUOTE: Json = {"type": ["string", "null"]}
_PAGE: Json = {"type": ["integer", "null"]}
_LEAF: Json = {
    "type": "object",
    "additionalProperties": False,
    "required": ["value", "quote", "page"],
    "properties": {"value": {"type": ["string", "number", "null"]}, "quote": _QUOTE, "page": _PAGE},
}
# A cell answers its printed value alone; its row carries the quote and page.
_CELL: Json = {"type": ["string", "number", "null"]}


class _AmountCell(dict[str, JsonValue]):
    """The schema of a number or money cell in a list row. It is the same JSON as any other cell, so a model, a second
    reader and a judge are given no rule about how an amount is written: documents print (1,234.56), 12.5%, 1'234.50 and
    $1,234.56*, and a rule that refuses one sends back a right row or drops a second opinion. The class alone marks the
    column for `unread_amounts`, so a schema copied through JSON loses the check and nothing else."""


_AMOUNT_CELL: Json = _AmountCell(_CELL)
_AMOUNT_KINDS = ("number", "money")
# What a document prints in an amount column when there is none.
_NO_AMOUNT = frozenset({"", "n/a", "na", "n.a.", "nil", "none", "null"})
_NO_AMOUNT_EDGES = " \t\r\n-*\N{EN DASH}\N{EM DASH}\N{MINUS SIGN}"
# What a list row prints in its amount column when the line costs nothing. The row is real, so it is saved with an
# amount of 0 and the word kept; a new word that means a zero amount goes in this set.
ZERO_AMOUNT_WORDS = frozenset({"free", "included", "waived"})
# TBD means the price is not set yet: a printed word, so not a note to send back, but not 0 either, which would read as
# free. Its cell has no value and goes to a person.
AMOUNT_WORDS = ZERO_AMOUNT_WORDS | {"tbd"}
# Where a value sits in an answer: the keys and list indexes from the top.
Place = tuple[str | int, ...]


def amount_word(text: str) -> str | None:
    """The word in `AMOUNT_WORDS` that a cell prints alone (with a footnote star or stray punctuation), else None."""
    word = _word(text).strip("* ")
    return word if word in AMOUNT_WORDS else None


def zero_amount_word(field: FieldDefinition, raw: JsonValue) -> str | None:
    """The word in `ZERO_AMOUNT_WORDS` a number or money cell prints alone, else None. Only a cell of a list row asks:
    outside a list nothing marks such a word as a priced line, so a lone Free has no value."""
    if isinstance(raw, str) and str(field.get("type")) in _AMOUNT_KINDS:
        word = amount_word(raw)
        return word if word in ZERO_AMOUNT_WORDS else None
    return None


def _is_note(text: str) -> bool:
    """Text with no digit in it that is neither an empty marker (blank, dashes, n/a, nil, none, null, with a footnote
    star) nor an amount word (`AMOUNT_WORDS`): a note such as "see attached" that would pass as a value and leave the
    row read as empty, with nobody asked."""
    return (
        not any(c.isdecimal() for c in text)
        and text.strip(_NO_AMOUNT_EDGES).casefold() not in _NO_AMOUNT
        and amount_word(text) is None
    )


def unread_amounts(answer: JsonValue, schema: JsonValue, at: Place = ()) -> list[tuple[Place, str]]:
    """Each number or money cell of a list row (`_AMOUNT_CELL` in the schema) whose answer is a note, with its place."""
    if isinstance(schema, _AmountCell):
        return [(at, answer)] if isinstance(answer, str) and _is_note(answer) else []
    if not isinstance(schema, dict):
        return []
    found: list[tuple[Place, str]] = []
    props = schema.get("properties")
    if isinstance(answer, dict) and isinstance(props, dict):
        for key, sub in props.items():
            if key in answer:
                found += unread_amounts(answer[key], sub, (*at, key))
    elif isinstance(answer, list):
        items = schema.get("items")
        for i, item in enumerate(answer):
            found += unread_amounts(item, items, (*at, i))
    return found


# A true-or-false field may answer a JSON true or false as well as the word printed; every other type keeps its schema.
_FLAG: Json = {"type": ["boolean", "string", "null"]}
_FLAG_LEAF: Json = {**_LEAF, "properties": {"value": _FLAG, "quote": _QUOTE, "page": _PAGE}}


def _strict(properties: Json) -> Json:
    return {"type": "object", "additionalProperties": False, "required": [*properties], "properties": properties}


def _node(field: FieldDefinition, in_row: bool) -> Json:
    """A field's answer: a leaf its value, quote and page (in a row, its value alone); a group an object of its fields;
    a list its rows, each with one quote and page for the row and its cells."""
    kind = kind_of(field)
    if kind == GROUP:
        return _strict({str(c["key"]): _node(c, in_row) for c in children(field)})
    if kind == LIST:
        cells = _strict({str(c["key"]): _node(c, True) for c in children(field)})
        one = _strict({"quote": _QUOTE, "page": _PAGE, "cells": cells})
        return _strict({"rows": {"type": "array", "items": one}})
    if kind == "boolean":
        return _FLAG if in_row else _FLAG_LEAF
    if in_row:
        return _AMOUNT_CELL if kind in _AMOUNT_KINDS else _CELL
    return _LEAF


def answer_schema(fields: list[FieldDefinition]) -> Json:
    """The JSON Schema the model answers: per field its value as written, the exact quote it came from and the page,
    walked into groups and lists (`_node`)."""
    return _strict({str(f["key"]): _node(f, False) for f in fields})


def records_schema(fields: list[FieldDefinition]) -> Json:
    """The answer for a document that names several of the thing (Extract many): one `answer_schema` object per
    record, in the order the document gives them."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["records"],
        "properties": {"records": {"type": "array", "items": answer_schema(fields)}},
    }
