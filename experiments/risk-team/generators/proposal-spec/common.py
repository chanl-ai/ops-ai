"""Shared by the renderers: the brand (deck-blocks' own loader, so all five outputs read one set of tokens), number
formatting, and the table facts that more than one output needs."""

from __future__ import annotations

import json
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
DECK_BLOCKS = HERE.parent / "deck-blocks"
sys.path.insert(0, str(DECK_BLOCKS))  # read-only reuse of the block library, brand loader and converter helpers

import blocks as deck_lib  # noqa: E402
from bind import RStr, apply_filter  # noqa: E402


def load_brand(name: str, fallback_fonts: bool = False) -> deck_lib.Brand:
    path = DECK_BLOCKS / f"brand-{name}.json"
    return deck_lib.Brand(json.loads(path.read_text()), path.parent, fallback_fonts=fallback_fonts)


def hexc(brand, key: str) -> str:
    return "#" + getattr(brand, key)


def money(v, cur: str = "USD") -> str:
    return apply_filter("money", v, cur)


def money2(v, cur: str = "USD") -> str:
    """Always two decimals: right-aligned columns of amounts read straight down."""
    sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(cur, "")
    d = Decimal(str(v)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"{'-' if d < 0 else ''}{sym}{abs(d):,.2f}"


def ratio(v) -> str:
    return apply_filter("ratio", v, "USD")


def pct1(v) -> str:
    return f"{(Decimal(str(v)) * 100).quantize(Decimal('0.1'), ROUND_HALF_UP)}%"


def cov_value(metric: str, v, cur: str) -> str:
    return money(v, cur) if metric == "liquidity" else ratio(v)


def cov_requirement(c: dict, cur: str) -> str:
    word = {">=": "At least", "<=": "At most", ">": "More than", "<": "Less than"}[c["op"]]
    return f"{word} {cov_value(c['metric'], c['threshold'], cur)}"


def table_with_total(items: list[str], rows: list[list], cur: str) -> tuple[list[list[str]], list[str] | None]:
    """Cell text per row, plus a total row when a column is all money. A column is summed only when every cell is a
    single `| money` reference, so a text column is never added up."""
    text = [[str(c) for c in r] for r in rows]
    sums: dict[int, Decimal] = {}
    for j in range(len(items)):
        col = [r[j] for r in rows if j < len(r)]
        if col and all(isinstance(c, RStr) and c.fmt == "money" and c.raw is not None for c in col):
            sums[j] = sum((Decimal(str(c.raw)) for c in col), Decimal(0))
    if not sums:
        return text, None
    total = ["Total" if j == 0 and j not in sums else (money(sums[j], cur) if j in sums else "") for j in range(len(items))]
    return text, total


def currency(doc: dict) -> str:
    return (doc["data"].get("facility") or {}).get("currency", "USD")


def long_date(iso: str) -> str:
    return apply_filter("date", iso, "USD")
