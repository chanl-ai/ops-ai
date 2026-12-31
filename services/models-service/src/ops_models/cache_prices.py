"""The price an alias version holds for input tokens its provider read from its cache or wrote to it: the one rule
every writer of a chat version uses (the alias routes, the chat-model route and start-up's shared default).
Start-up's embedding alias names none: it gets a version only when it is new or its model changed."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ops_metering import MICRO, MILLION
from ops_service_kit.narrow import json_object

from .providers import litellm_module


@dataclass(frozen=True)
class CachePrices:
    """Per million tokens; None prices the tokens as input."""

    cached_input: Decimal | None = None
    cache_write: Decimal | None = None


class CachedPriceAboveInput(ValueError):
    """A cached read priced above the input it stands for. A cache write above the input is how providers bill one,
    so it is never refused."""

    def __init__(self, model_id: str, cached: Decimal, price_in: Decimal) -> None:
        super().__init__(
            f"The cached input price {cached} for {model_id} is above its input price {price_in}; a cached token "
            "never costs more than an input token. Give a cached input price at or below the input price."
        )


def listed_cache_prices(model_id: str) -> CachePrices:
    """What LiteLLM's price list holds for the model, per million tokens; None where it lists none."""
    held = json_object(litellm_module().model_cost.get(model_id))

    def per_million(field: str) -> Decimal | None:
        per_token = held.get(field)
        if not isinstance(per_token, int | float) or isinstance(per_token, bool) or per_token < 0:
            return None
        return (Decimal(str(per_token)) * MILLION).quantize(MICRO)

    return CachePrices(per_million("cache_read_input_token_cost"), per_million("cache_creation_input_token_cost"))


def cache_prices(
    model_id: str,
    price_in: Decimal,
    given: CachePrices,
    *,
    serving: tuple[str, CachePrices] | None,
    listed: bool,
) -> CachePrices:
    """The cache prices a new version of an alias is written with, each settled alone. A price given is used. One
    left out is the serving version's when that version is on the same model (`serving` is its model and prices), so
    a save of the other prices keeps it. On another model, or a first version, it is LiteLLM's list price when the
    version takes the catalog's prices (`listed`), and None when the writer gave its own.

    Raises CachedPriceAboveInput when the cached read price, given or kept, is above `price_in`. A list price above
    it is left out instead."""
    same = serving[1] if serving is not None and serving[0] == model_id else None
    default = listed_cache_prices(model_id) if listed and same is None else CachePrices()
    if default.cached_input is not None and default.cached_input > price_in:
        default = CachePrices(None, default.cache_write)
    kept = same or default
    cached = given.cached_input if given.cached_input is not None else kept.cached_input
    written = given.cache_write if given.cache_write is not None else kept.cache_write
    if cached is not None and cached > price_in:
        raise CachedPriceAboveInput(model_id, cached, price_in)
    return CachePrices(cached, written)
