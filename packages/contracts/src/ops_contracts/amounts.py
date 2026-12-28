"""Amounts of money as documents print them. One rule: every mark of a text must be understood, and a text that can be
read two ways gives no amount, so a person looks at it. The console reads a typed correction by the same rule
(apps/console/src/lib/amounts.ts); packages/contracts/amount-cases.json holds both to it, lists and cases.

A scale (k, m, bn, million) counts only when the whole text has one of the plain forms in SHORT_FORMS; any other letter
beside the number gives no amount, but a currency's and the CR of a statement.

What settles a mark: a comma with one or two digits at the end is a decimal; groups have three digits (or two and then
three, as in 1,25,000). One dot before exactly three digits may be either, so it is no amount.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal
from typing import NamedTuple

# What an amount written short is multiplied by. In a money field only: in a number field "12m" may be months or metres.
SCALES = {
    **dict.fromkeys(("k", "thousand"), Decimal(10) ** 3),
    **dict.fromkeys(("m", "mm", "mn", "million"), Decimal(10) ** 6),
    **dict.fromkeys(("b", "bn", "billion"), Decimal(10) ** 9),
}
# The words that name a currency and say nothing of the amount: ISO 4217 codes, some of them no longer in use, and the
# names and marks documents print.
CURRENCY_WORDS = frozenset(
    """
    aed afn all amd ang aoa ars aud awg azn bam bbd bdt bgn bhd bif bmd bnd bob brl bsd btn bwp byn bzd cad cdf chf
    clp cny cop crc cuc cup cve czk djf dkk dop dzd egp ern etb eur fjd fkp gbp gel ghs gip gmd gnf gtq gyd hkd hnl
    hrk htg huf idr ils inr iqd irr isk jmd jod jpy kes kgs khr kmf kpw krw kwd kyd kzt lak lbp lkr lrd lsl lyd mad
    mdl mga mkd mmk mnt mop mru mur mvr mwk mxn myr mzn nad ngn nio nok npr nzd omr pab pen pgk php pkr pln pyg
    qar ron rsd rub rwf sar sbd scr sdg sek sgd shp sle sll sos srd ssp stn svc syp szl thb tjs tmt tnd top try ttd
    twd tzs uah ugx usd uyu uzs ves vnd vuv wst xaf xcd xcg xdr xof xpf xsu yer zar zmw zwg zwl dollar dollars euro
    euros pound pounds sterling yen rand rupee rupees peso pesos franc francs us rs kr ksh dhs zł
    """.split()  # noqa: SIM905
)
# Marks that name a currency only in front of its amount: R 500, RM 500.
BEFORE_WORDS = frozenset(("r", "rm"))
# Abbreviations whose dot is not a decimal point: "Rs. 500".
_DOTTED = frozenset(("rs", "kr", "dhs"))
# Currencies counted in crore: "₹1,250.00 Cr" may be ten million times more.
CRORE = frozenset(("rs", "inr", "rupee", "rupees", "₹", "₨", "bdt", "৳", "pkr", "npr", "lkr", "btn"))
# Currencies counted in thousandths: "12,500 TND" may be twelve and a half dinars.
THOUSANDTHS = frozenset(("bhd", "iqd", "jod", "kwd", "lyd", "omr", "tnd"))
CURRENCY_SIGNS = "$€£¥₹₦₱₩₽₺฿₫₴₵₪₡₲₭₮₸₼₾₨৳៛"
# A country's letters beside the dollar sign: US$, C$, HK$. One that may be a scale ("5 M$", "2 G$") is not here.
DOLLAR_COUNTRIES = frozenset("a ar au bz c ca cl co ec fj hk j jm mx n na nt nz r rd s sg sr tt us".split())  # noqa: SIM905
# Every way an amount is written short: the number, a space or none, and its scale, a word in small letters; ¤ in front
# when the text names a currency. Two decimals before one letter may be a till's tax code ("3.49 B", "$3.49B") or kobo
# ("5.00K"), a letter apart from a whole number a currency ("1500 K" kyat), and MN moneda nacional ("$250 MN").
SHORT_FORMS = (
    r"¤?(?:0|[1-9]\d{0,2})(?:[.,]\d\d?)? ?(?:thousand|million|billion|bn|Bn|BN)",
    r"¤?(?:0|[1-9]\d{0,2})(?:[.,]\d[1-9]?)? ?(?:mm|MM)",
    r"¤?(?:0|[1-9]\d{0,2})(?:[.,]\d)? ?(?:mn|Mn)",
    r"(?:0|[1-9]\d{0,2})[kKmMb]",
    r"(?:0|[1-9]\d{0,2})[.,]\d ?[kKmMbB]",
    r"(?:0|[1-9]\d{0,2})[.,]\d[1-9][mb]",
    r"¤(?:0|[1-9]\d{0,2})(?:[.,]\d)? ?[kKmMbB]",
    r"¤(?:0|[1-9]\d{0,2})[.,]\d[1-9][mMb]",
)
_SHORT = re.compile("|".join(SHORT_FORMS))
# The longest text read as an amount and the most digits in one: a longer one is no amount.
MAX_TEXT, MAX_NUMBER = 100, 24
_CENT = Decimal("0.01")
# Marks printed in another script or at full width, and spaces of any width, as their plain ones.
_PLAIN = {
    **{c: chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)},
    **dict.fromkeys((0x00A0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000), " "),
    0x066B: ".",
    0x066C: ",",
    0xFFE1: "£",
    0xFFE5: "¥",
}
# Letters and spaces that Python and the console do not match alike: a Turkish i, a byte order mark, control characters.
_ODD = re.compile("[\u0130\u0131\ufeff\x1c-\x1f\x85]")
_OTHER_DIGIT = re.compile(r"[^\D0-9]")
LETTERS = r"[^\W\d_]+"


def any_of(words: Iterable[str]) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


# No letter before a word, and none after it.
_OPEN, _SHUT = r"(?<![^\W\d_])", r"(?![^\W\d_])"
# A currency: a dollar with a country beside it, a sign, a word; and in front of an amount R and RM too.
CURRENCY = (
    rf"(?:{_OPEN}(?:{any_of(DOLLAR_COUNTRIES)})\s?\$|\$\s?(?:{any_of(DOLLAR_COUNTRIES)}){_SHUT}|[{CURRENCY_SIGNS}]"
    rf"|{_OPEN}(?:{any_of(CURRENCY_WORDS)}){_SHUT}|{_OPEN}(?:{any_of(_DOTTED)})\.)"
)
LEADING = rf"(?:{CURRENCY}|{_OPEN}(?:{any_of(BEFORE_WORDS)}){_SHUT})"
# A whole text: a minus at its start or at its number, currencies on either side, and one scale or CR.
_TEXT = re.compile(
    rf"(?:(?P<sign>[-+])\s*)?(?P<left>(?:{LEADING}\s*)*)(?P<minus>(?(sign)|[-+]?))(?P<named>(?:{LEADING}\s*)*)"
    rf"(?P<number>{_OPEN}\.\d+|\d[\d.,]*(?: [.,]?\d[\d.,]*)*)"
    rf"(?:(?P<gap>\s*)(?P<word>{any_of((*SCALES, 'cr'))}){_SHUT})?(?P<right>(?:\s*{CURRENCY})*)[.,]?",
    re.IGNORECASE,
)
_CENTS = re.compile(r"[.,]\d\d$")
_ONE_COMMA = re.compile(r"\d{1,3},\d{3}")
# A number as each country groups it, spaces and all, and which mark is its decimal point.
_GROUPED = (
    (re.compile(r"\d+"), ""),
    (re.compile(r"[1-9]\d{0,2}(?: \d{3})+(?:[.,]\d{1,2})?"), "last"),
    (re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?"), "."),
    (re.compile(r"[1-9]\d?(?:,\d{2})+,\d{3}(?:\.\d+)?"), "."),
    (re.compile(r"[1-9]\d{0,2}(?:\.\d{3})+,\d+"), ","),
    (re.compile(r"[1-9]\d{0,2}(?:\.\d{3}){2,}"), ""),
    (re.compile(r"\d+,\d{1,2}"), ","),
    # One dot before exactly three digits may group them, unless no group starts as this number does.
    (re.compile(r"(?![1-9]\d{0,2}\.\d{3}$)\d*\.\d+"), "."),
)


class Amount(NamedTuple):
    value: float
    # Whether the text names a currency, by a word or a sign.
    named: bool


def cents(value: Decimal) -> float:
    """`value` to the cent, half a cent up."""
    return float(value.quantize(_CENT, ROUND_HALF_UP)) if abs(value) < Decimal(10) ** 20 else float(value)


def figure(number: str) -> Decimal | None:
    """The number a run of digits, dots, commas and spaces prints, or None when it may be two or is none."""
    if len(number) > MAX_NUMBER:
        return None
    point = next((mark for shape, mark in _GROUPED if shape.fullmatch(number)), None)
    if point is None:
        return None
    if point == "last":
        point = "," if "," in number else "."
    units, _, part = number.rpartition(point) if point and point in number else (number, "", "")
    return Decimal(f"{re.sub(r'[ .,]', '', units) or 0}.{part or 0}")


def plain(text: str) -> str:
    """`text` with the digits and marks of other scripts as their plain ones, each in its place. A CR beside
    digits of another script may be a crore, which "Cr" stands for."""
    text = text.translate(_PLAIN)
    return re.sub(
        r"\d", lambda digit: str(int(digit[0])), text.replace("CR", "Cr") if _OTHER_DIGIT.search(text) else text
    )


def read_amount(raw: str) -> Amount | None:
    """The amount a whole text prints: a number, its scale, and any words and signs that name its currency."""
    text = plain(raw).strip()
    found = _TEXT.fullmatch(text) if len(text) <= MAX_TEXT and not _ODD.search(raw) else None
    if found is None:
        return None
    around = " ".join((found["left"], found["named"], found["right"])).casefold()
    named, marks = bool(around.strip()), set(re.findall(rf"{LETTERS}|[{CURRENCY_SIGNS}]", around))
    number, word = found["number"].rstrip(".,"), found["word"] or ""
    scale = Decimal(1)
    if word == "CR":
        # A statement's credit on an amount with cents, not one grouped as crores are.
        if marks & CRORE or re.search(r",\d\d,", number) or not _CENTS.search(number):
            return None
    elif word:
        spelt = word.lower() if len(word) > 2 else word
        if not _SHORT.fullmatch(f"{'¤' if named else ''}{found['number']}{' ' if found['gap'] else ''}{spelt}"):
            return None
        scale = SCALES[word.lower()]
    elif marks & THOUSANDTHS and _ONE_COMMA.fullmatch(number):
        return None
    value = figure(number)
    if value is None:
        return None
    return Amount(cents(value * (-scale if "-" in (found["sign"], found["minus"]) else scale)), named)


def bare_amount(text: str) -> float | None:
    """The amount of a text that names no currency, else None: 5m USD and 5m EUR are not the same."""
    found = read_amount(text)
    return found.value if found and not found.named else None
