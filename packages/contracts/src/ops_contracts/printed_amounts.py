"""The amounts of money a running text prints: what a quote backs. A number backs the amount it is, in full, only when
the piece of text around it is an amount by the rule of a whole text (`ops_contracts.amounts.read_amount`); one that a
word, a mark or a later number's scale may change ("1.2 Mio", "5-6 million", "(500.00)", "DR 500.00") backs nothing,
so a person looks."""

from __future__ import annotations

import re
from typing import Literal, NamedTuple

from .amounts import (
    CURRENCY,
    CURRENCY_SIGNS,
    CURRENCY_WORDS,
    LEADING,
    LETTERS,
    SCALES,
    any_of,
    figure,
    plain,
    read_amount,
)

# The words that may follow a number in a sentence and change nothing of it. Any other word after a number may be a
# scale this does not know (Mio, lakh, trillion), so a quote with it backs no amount.
_HARMLESS = frozenset(
    """
    a an and are as at balance be before after by due each excl excluding exclusive fee for from gross had has have if
    in incl including inclusive is limit must net of on only or outstanding owed owing paid payable payment per plus
    shall sterling subtotal tax that the this to total until upon vat gst was were when which will with within without
    annual annually daily day month monthly quarter quarterly week weekly year yearly
    """.split()  # noqa: SIM905
)
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2212"), "-")

_scales = any_of({*SCALES, *(f"{w}s" for w in SCALES if len(w) > 2)})
_FLAGS = re.IGNORECASE
# A number; digits either side of a space are one run, and a line break parts two numbers.
_RUN = re.compile(r"(?<!\w)-(?=[\d.])|(?<![\w.,])\.\d+|\d[\d.,]*(?: [.,]?\d[\d.,]*)*")
# A mark that joins digits in a way this does not read: 1'250.00, 1250:50, 12€50.
_GLUED, _GLUE = (re.compile(mark) for mark in (rf"\d['\u2019:{CURRENCY_SIGNS}]$", rf"['\u2019:{CURRENCY_SIGNS}]\d"))
_LEFT = re.compile(rf"{LEADING}\s*$", _FLAGS)
_RIGHT = re.compile(rf"\s*{CURRENCY}(?!\w)", _FLAGS)
# The brackets a statement prints a minus with, right around an amount, and a debit or a minus on either side of it.
# One may stand in the next cell of a table, whose cells the page text joins with " | ".
_OPENED = re.compile(rf"[(<\[][\s|]*(?:{LEADING}[\s|]*)*-?$", _FLAGS)
_CLOSED = re.compile(rf"(?:\s*(?:{CURRENCY}|(?:{_scales}|dr|cr)\b))*[\s|]*[)>\]]", _FLAGS)
_DEBIT = r"(?:dr|(?<!direct )debit|minus|negative)"
_DEBIT_BEFORE = re.compile(rf"(?:\b{_DEBIT}\b|[(\[]-[)\]])[\s.:)|]*(?:{LEADING}[\s|]*)*-?$", _FLAGS)
_DEBIT_AFTER = re.compile(
    rf"(?:[\s|]*{CURRENCY})*(?:[\s|]*[(\[]?\s*{_DEBIT}\b|[\s|]*[(\[]\s*-|\.?-(?=\s|$|[.,;)])|[\s|]+-\s*(?:$|\n|[.,;)|]))",
    _FLAGS,
)
# A bracket that repeats an amount and its currency just written in words: "five hundred dollars ($500.00)".
_SPELT = re.compile(
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty"
    r"|seventy|eighty|ninety|hundred|thousand|million|billion)"
    r"(?:\s+(?:us|united\s+states|canadian|australian))?\s+(?:dollars|euros?|pounds|rupees|francs|pesos|yen|rand)\s*\($",
    _FLAGS,
)
# A dash before an amount and its currency; between two amounts it joins them.
_DASH = re.compile(rf"([\s|]*)-([\s|]*)(?:{LEADING}[\s|]*)*$", _FLAGS)
_RANGE = re.compile(rf"\d[\d.,]*\s*(?:(?:{CURRENCY}|(?:{_scales})\b)\s*)*$", _FLAGS)
# The scales a heading or a unit in front of a number names, in words and as they are shortened, and the currency codes
# they are written with, but those that read as a word with a letter before them (mall, bang, mars, Bern).
_UNITS = any_of(
    {w for w in SCALES if len(w) > 1}
    | {"thousands", "millions", "billions", "lakh", "lakhs", "crore", "crores", "mio", "mrd", "tsd", "tausend"}
)
_CODES = any_of({w for w in CURRENCY_WORDS if len(w) == 3} - {"all", "ang", "ars", "ern", "top", "try"})
# A scale the text states for all its numbers: "in thousands", "amounts in millions", "In 000s", "£'000", "€m", "TEUR",
# "Mio. €", "USD million", "₹ Cr", "(million)". Then only a number with a scale of its own is certain.
# A letter joined to a code counts in capitals ("KSEK"), but T, K and M before EUR, USD, GBP and CHF in any case (teur).
_STATED = re.compile(
    rf"\b(?:thousand|million|billion|lakh|crore)s\b|\bin\s+(?:{_UNITS})\b"
    rf"|(?<![\d.,])000s\b|(?<!\d)['\u2018\u2019]000\b"
    rf"|(?:^|[(\[|])\s*(?:{_UNITS})\.?\s*(?:$|[)\]|])"
    rf"|[{CURRENCY_SIGNS}]\s?(?:'?000|{_scales})\b(?!\.)"
    rf"|(?:[{CURRENCY_SIGNS}]|(?<!\w)(?:{_CODES}))\s?(?:{_UNITS}|[kmb])\b"
    rf"|(?:[₹₨৳]|\b(?:rs|inr|bdt|pkr|npr)\b)\.?\s?(?:cr|lakhs?|crores?)\b"
    rf"|(?<!\w)(?:{_scales})\s?[{CURRENCY_SIGNS}]|(?<!\w)t[{CURRENCY_SIGNS}]"
    rf"|(?<!\w)(?<!\d[\s-])(?:mio|mrd|tsd|mn|mm|bn)\b\.?\s?(?:[{CURRENCY_SIGNS}]|(?:{_CODES})\b)"
    rf"|(?<!\w)(?<!\w[\s-])(?:thousand|million|billion)\s(?:{_CODES})\b"
    rf"|(?<!\w)(?-i:[TtKkMmBb](?:{_CODES.upper()}))\b"
    r"|(?<!\w)[tkm](?:eur|usd|gbp|chf)\b",
    _FLAGS,
)
# What makes a number another amount: a colon that makes it a label, a cent, coin or percent
# sign, a printed fraction, a half in words, or a scale in or after brackets ("USD 5 (in millions)",
# "$5 (2023: $4) million").
_CHANGED = re.compile(
    r":|\s*[¢₿%¼½¾⅓⅔⅛]"
    r"|[\s-]+and[\s-]+(?:(?:a|an|one|two|three)[\s-]+)*(?:half|halves|quarters?|thirds?)\b"
    rf"|\s*(?:\([^()]*)?\)\s*(?:{_scales})\b"
    rf"|\s*\(\s*(?:in\s+|{CURRENCY}\s*)*(?:{_scales})\b",
    _FLAGS,
)
_AFTER = re.compile(rf"([\s-]*)({LETTERS})(\w?)")
# What joins a number to the next one, so that a scale or a unit after the next is its own too: "$5 to $6 million".
_JOINED = re.compile(rf"\s*(?:{CURRENCY}\s*)*(-|/|\bto\b|\band\b|\bor\b|)\s*(?:{CURRENCY}\s*)*", _FLAGS)


# What follows a number: a scale, or a word or mark this does not know; None for nothing that changes it.
_Next = Literal["scale", "unknown"] | None


class _Number(NamedTuple):
    text: str
    start: int
    end: int
    minus: bool
    # Another number of the same run follows it after a space.
    inside: bool


def _numbers(text: str) -> list[_Number]:
    out: list[_Number] = []
    minus = False
    for found in _RUN.finditer(text):
        run = re.sub(r"\s", " ", found.group())
        if run == "-":
            minus = True
            continue
        if not (_GLUED.search(text[max(0, found.start() - 2) : found.start()]) or _GLUE.match(text, found.end())):
            # Digits either side of a space are one number when they group as one ("1 500,00"), else several.
            parts = [run] if figure(run.rstrip(".,")) is not None else run.split(" ")
            at = found.start()
            for i, part in enumerate(parts):
                out.append(_Number(part, at, at + len(part), minus and i == 0, i + 1 < len(parts)))
                at += len(part) + 1
        minus = False
    return out


def _negative(before: str, after: str, minus: bool) -> bool:
    """Whether a minus, brackets or DR beside an amount may make it a negative one. A minus right at the
    number (`minus`) is read as its own."""
    if _DEBIT_BEFORE.search(before):
        return True
    if (opened := _OPENED.search(before)) and _CLOSED.match(after):
        return not _SPELT.search(before[: opened.start() + 1])
    dash = _DASH.search(before)
    if minus or dash is None:
        return False
    # A dash that opens a cell, or has a space before it and none after it, is a minus, whatever stands before:
    # "100.00 | - 500.00", "100.00 -$500.00".
    if "|" in dash[1] or (dash[1] and not dash[2]):
        return True
    if _RANGE.search(before[: dash.start()]):
        return False
    if "|" in dash[2]:
        return True
    # A dash with a space on both sides parts a label from its amount: "Fee - $500".
    label = re.search(rf"({LETTERS})\W?$", before[: dash.start()])
    return not (dash[1] and dash[2] and label and not re.search(rf"{CURRENCY}$", before[: dash.start()], _FLAGS))


def _alone(number: _Number, text: str) -> tuple[float | None, _Next]:
    """The amount a number prints given the marks and the word beside it, or None when they may change it; and what
    the word after it is, which a number joined to this one shares."""
    digits = number.text.rstrip(".,")
    before, after = text[max(0, number.start - 60) : number.start], text[number.end : number.end + 60]
    if _negative(before, after, number.minus):
        return None, None
    left = _LEFT.search(before)
    # The dot of "Rs." is no part of the number.
    piece = f"{left.group().strip().rstrip('.')} {digits}" if left else digits
    if digits != number.text or number.inside:
        # A mark after the number parts it from the next word: "500, renewed".
        return _amount(piece), None
    piece, after = _with_currency(piece, after)
    if _DEBIT_AFTER.match(after) or _CHANGED.match(after):
        return None, "unknown"
    following = _AFTER.match(after)
    if following is None:
        return _amount(piece), None
    gap, word, more = following.groups()
    if more:
        return None, "unknown"
    known = word.casefold()
    if known in SCALES or known == "cr":
        piece, rest = _with_currency(f"{piece}{' ' if gap else ''}{word}", after[following.end() :])
        # The end of a fraction or of a pair ("3/4 million") is not this many.
        value = None if re.search(r"\d/$", before) or _DEBIT_AFTER.match(rest) else _amount(piece)
        return value, "scale" if known in SCALES else None
    return (_amount(piece), None) if known in _HARMLESS else (None, "unknown")


def _with_currency(piece: str, after: str) -> tuple[str, str]:
    """A piece of text with the currencies that follow it, and what is left after them."""
    while right := _RIGHT.match(after):
        piece, after = f"{piece} {right.group().strip()}", after[right.end() :]
    return piece, after


def _amount(piece: str) -> float | None:
    found = read_amount(piece)
    return found.value if found else None


def printed_amounts(raw: str) -> set[float]:
    """Every amount a running text prints for certain, in full: "Up to 1.2m in 2026" holds 1200000 and 2026."""
    text = plain(raw).translate(_DASHES)
    out: set[float] = set()
    stated = _STATED.search(text) is not None
    shared: _Next = None
    following: _Number | None = None
    for number in reversed(_numbers(text)):
        value, after = _alone(number, text)
        between = _JOINED.fullmatch(text, number.end, following.start) if following else None
        if between and shared and after is None:
            # What follows the next number is this one's too when a dash or a word joins them: "5 to 6 lakh". A comma or
            # a space may as well part two entries, so there only a scale is: "5, 6 or 7 million".
            listed = shared == "scale" and (number.text.endswith(",") or number.inside)
            if between[1] or listed:
                value, after = None, shared
        if value is not None and (after == "scale" or not stated):
            out.add(-value if number.minus else value)
        shared, following = after, number
    return out
