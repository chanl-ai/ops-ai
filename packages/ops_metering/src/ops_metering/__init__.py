"""Usage accounting shared by every service that meters model calls: the agents service (thread budgets) and the
models service (key ledgers). Arithmetic only; callers own storage and the rule for what happens at a cap.

Money is `Decimal` rounded to millionths of the currency unit, so totals summed in any order agree to the cent."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

MICRO = Decimal("0.000001")
MILLION = Decimal(1_000_000)
ZERO = Decimal(0)

Limit = Literal["calls", "tokens", "cost"]


@dataclass(frozen=True)
class Price:
    """Price per million tokens, in the deployment's currency. Input tokens a provider read from its cache, or wrote
    to it, cost the input price when theirs is None."""

    input_per_million: Decimal = ZERO
    output_per_million: Decimal = ZERO
    cached_input_per_million: Decimal | None = None
    cache_write_per_million: Decimal | None = None

    def ceiling(self) -> Price:
        """The price a call is held at before its usage is known: every input token at the highest price an input
        token can cost, which is the cache write price where a provider bills a write above the input."""
        most = max(self.input_per_million, self.cache_write_per_million or ZERO)
        return Price(most, self.output_per_million)


class PriceTable:
    """Prices by model alias. An alias with no entry costs zero, so a scripted or self-hosted model meters tokens
    without inventing a price; `priced` tells the two cases apart."""

    def __init__(self, prices: Mapping[str, Price] | None = None) -> None:
        self._prices = dict(prices or {})

    @classmethod
    def parse(cls, raw: Mapping[str, Mapping[str, str | float | int]]) -> PriceTable:
        """From settings: `{"default": {"input": "1.25", "output": "10"}}`, per million tokens."""
        return cls(
            {
                alias: Price(Decimal(str(p.get("input", 0))), Decimal(str(p.get("output", 0))))
                for alias, p in raw.items()
            }
        )

    def price(self, alias: str) -> Price:
        return self._prices.get(alias, Price())

    def priced(self, alias: str) -> bool:
        return alias in self._prices


@dataclass(frozen=True)
class Usage:
    """One model call's usage. `calls` is the number of provider requests it made (a tool loop makes several).
    `input_tokens` is every input token; the cached reads and cache writes are the part of it priced apart."""

    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 1
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def cost(usage: Usage, price: Price) -> Decimal:
    """What the usage costs. Cached reads, then cache writes, are held within the input, so a count a provider
    reported outside it never prices a part of the input twice or below zero."""
    cached = min(max(usage.cached_input_tokens, 0), usage.input_tokens)
    written = min(max(usage.cache_write_tokens, 0), usage.input_tokens - cached)
    at_input = price.input_per_million
    cached_at = at_input if price.cached_input_per_million is None else price.cached_input_per_million
    written_at = at_input if price.cache_write_per_million is None else price.cache_write_per_million
    raw = (
        (usage.input_tokens - cached - written) * at_input
        + cached * cached_at
        + written * written_at
        + usage.output_tokens * price.output_per_million
    ) / MILLION
    return raw.quantize(MICRO, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Totals:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal = ZERO
    # The part of input_tokens read from a provider's cache; None for a total kept without that count.
    cached_input_tokens: int | None = None

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class Budget:
    """Caps on calls, tokens and cost; an unset cap does not limit."""

    max_calls: int | None = None
    max_tokens: int | None = None
    max_cost: Decimal | None = None

    def is_empty(self) -> bool:
        return self.max_calls is None and self.max_tokens is None and self.max_cost is None

    def updated(self, other: Budget) -> Budget:
        """`other`'s caps where set, this budget's elsewhere: how a person raises one cap without clearing the rest."""
        return Budget(
            other.max_calls if other.max_calls is not None else self.max_calls,
            other.max_tokens if other.max_tokens is not None else self.max_tokens,
            other.max_cost if other.max_cost is not None else self.max_cost,
        )


@dataclass(frozen=True)
class Exhausted:
    limit: Limit
    spent: int | Decimal
    cap: int | Decimal


def exhausted(totals: Totals, budget: Budget) -> Exhausted | None:
    """The first cap already reached, or None. Checked before a call, so the call that crosses a cap still completes:
    spend can pass a cap by at most one call."""
    if budget.max_calls is not None and totals.calls >= budget.max_calls:
        return Exhausted("calls", totals.calls, budget.max_calls)
    if budget.max_tokens is not None and totals.tokens >= budget.max_tokens:
        return Exhausted("tokens", totals.tokens, budget.max_tokens)
    if budget.max_cost is not None and totals.cost >= budget.max_cost:
        return Exhausted("cost", totals.cost, budget.max_cost)
    return None
