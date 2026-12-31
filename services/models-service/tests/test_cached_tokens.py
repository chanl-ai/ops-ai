"""The cached input tokens a provider reports (OpenAI's `usage.prompt_tokens_details.cached_tokens`), by failure mode:
the count dropped between the provider's answer and the reply or the call list, on a reply or on a stream; a count the
provider did not report stored empty, or a null in its place failing a paid call; cached tokens billed at the full
input price when the alias version prices them lower; a count above the input making the call cheaper than its output
alone; a call held at the input price when cache writes cost more; and a cached price left above the input price, by
either of the two being saved, or lost when a version is saved without one. Every call goes through LiteLLM to a
faked provider, and is read back from the call list."""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from ops_models.providers import LiteLLMProvider

from .conftest import ADMIN
from .test_litellm_provider import Rig, connect, rigged

# 4,000 input tokens, 3,000 of them read from the provider's cache, and 200 output tokens. At the test price (1.25 in,
# 10 out per million) that is 0.007000 with every input token at the input price.
INPUT, CACHED, OUTPUT = 4000, 3000, 200
FULL_PRICE = Decimal("0.007000")
# A tenth of the input price, as OpenAI lists it: 1,000 at 1.25, 3,000 at 0.125 and 200 at 10 per million.
CACHED_PRICE = {"cachedInputPerMillion": "0.125"}
WITH_CACHED_PRICE = Decimal("0.003625")
NOT_SENT = object()


def usage(details: Any = NOT_SENT) -> dict[str, Any]:
    """What the provider says it used; `details` is its `prompt_tokens_details`, left out when not given."""
    said: dict[str, Any] = {"prompt_tokens": INPUT, "completion_tokens": OUTPUT, "total_tokens": INPUT + OUTPUT}
    return said if details is NOT_SENT else {**said, "prompt_tokens_details": details}


@pytest.fixture
async def rig(models: Any) -> Any:
    async with rigged(models) as made:
        made.upstream.usage = usage({"cached_tokens": CACHED})
        yield made


async def priced(rig: Rig, price: dict[str, str] = CACHED_PRICE) -> None:
    """Moves the rig to an alias whose version carries `price` beside the test price."""
    rig.alias = await connect(rig.models.client, "gpt-up", ADMIN, price=price)


async def the_call(rig: Rig) -> dict[str, Any]:
    listed = await rig.models.calls(rig.key_id)
    assert len(listed) == 1, listed
    return listed[0]


async def versions(rig: Rig, alias: str) -> list[dict[str, Any]]:
    """The alias's versions, newest first."""
    r = await rig.models.client.get(f"/v1/models/aliases/{alias}/versions", headers=ADMIN)
    assert r.status_code == 200, r.text
    return sorted(r.json()["data"]["data"], key=lambda v: -v["version"])


@pytest.mark.parametrize(
    ("details", "kept", "reported"),
    [
        ({"cached_tokens": CACHED}, CACHED, True),
        ({"cached_tokens": None}, 0, False),
    ],
    ids=["a count", "a null count"],
)
async def test_a_cached_count_is_kept_as_the_provider_reported_it(
    rig: Rig, details: Any, kept: int, reported: bool
) -> None:
    """The call list holds a number for every call, 0 when the provider reported none; the reply says only what the
    provider said; and a null where a count belongs is no count, on a call that still answers. A count
    that is a word has no case: LiteLLM refuses that usage block as it reads the answer, and the call ends 502."""
    rig.upstream.usage = usage(details)
    r = await rig.complete()
    assert r.status_code == 200, r.text
    said = r.json()["usage"]
    assert (said["prompt_tokens"], said["completion_tokens"]) == (INPUT, OUTPUT)
    if reported:
        assert said["prompt_tokens_details"]["cached_tokens"] == kept, "the reply lost the provider's cached count"
    else:
        assert "prompt_tokens_details" not in said, "the reply reports a cached count the provider did not"
    call = await the_call(rig)
    assert "cachedInputTokens" in call, call
    assert (call["inputTokens"], call["cachedInputTokens"], call["cacheWriteTokens"]) == (INPUT, kept, 0)
    # The alias version names no cached price, so the call costs what it cost before the count was kept.
    assert Decimal(call["cost"]) == FULL_PRICE == await rig.models.spent(rig.key_id)


async def test_cached_tokens_cost_the_alias_versions_cached_price(rig: Rig) -> None:
    await priced(rig)
    assert [Decimal(v["cachedInputPerMillion"]) for v in await versions(rig, rig.alias)] == [Decimal("0.125")]
    r = await rig.complete()
    assert r.status_code == 200, r.text
    call = await the_call(rig)
    assert Decimal(call["cost"]) == WITH_CACHED_PRICE == await rig.models.spent(rig.key_id)
    assert FULL_PRICE - Decimal(call["cost"]) == CACHED * (Decimal("1.25") - Decimal("0.125")) / 1_000_000


# A count above the input beside blocks and keys the API document does not name.
ABOVE = {
    **usage({"cached_tokens": INPUT + 5000, "audio_tokens": 0}),
    "completion_tokens_details": {"reasoning_tokens": 7},
    "cost": 1,
}
# A usage block with no `completion_tokens_details` key.
SILENT = usage({"cached_tokens": CACHED})


@pytest.mark.parametrize(
    ("reported", "kept", "cost"),
    [
        (SILENT, (INPUT, OUTPUT, {"cached_tokens": CACHED}), WITH_CACHED_PRICE),
        (ABOVE, (INPUT, OUTPUT, {"cached_tokens": INPUT}), Decimal("0.002500")),
    ],
    ids=["within the input, no output details", "above the input, with other blocks"],
)
async def test_a_streams_cached_count_is_kept_and_priced(
    rig: Rig, reported: dict[str, Any], kept: tuple[int, int, dict[str, int]], cost: Decimal
) -> None:
    """A stream's last chunk counts as the call's row does, keeps the provider's `completion_tokens_details`, and holds
    no key beside those and the ones the API document names."""
    await priced(rig)
    rig.upstream.usage = reported
    status, events = await rig.stream()
    assert (status, events[-1]) == (200, "[DONE]"), events
    totals = [found for e in events[:-1] if (found := json.loads(e).get("usage"))]
    said = {"prompt_tokens": kept[0], "completion_tokens": kept[1], "total_tokens": kept[0] + kept[1]}
    output = {k: v for k, v in reported.items() if k == "completion_tokens_details"}
    assert totals == [{**said, "prompt_tokens_details": kept[2], **output}], events
    call = await the_call(rig)
    counted = (call["inputTokens"], call["outputTokens"], call["cachedInputTokens"], call["cacheWriteTokens"])
    assert counted == (*kept[:2], kept[2]["cached_tokens"], 0), call
    assert Decimal(call["cost"]) == cost


class Opened:
    """A stream LiteLLM opened, with only the attributes given beside its parts."""

    def __init__(self, stream: Any, **kept: Any) -> None:
        self.stream = stream
        vars(self).update(kept)

    def __aiter__(self) -> Any:
        return aiter(self.stream)

    async def aclose(self) -> None:
        await self.stream.aclose()


LIST_DETAILS = SimpleNamespace(usage=SimpleNamespace(completion_tokens_details=[{"reasoning_tokens": 7}]))


async def test_a_stream_ends_whole_when_its_output_details_cannot_be_read(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The details are read from an attribute of LiteLLM's own stream. LiteLLM drops a provider's block of another
    shape before that, so the case is made here on the stream it opens."""
    through = LiteLLMProvider._through  # pyright: ignore[reportPrivateUsage]

    async def opened(self: LiteLLMProvider, *args: Any, **sent: Any) -> Any:
        return Opened(await through(self, *args, **sent), chunks=[LIST_DETAILS])

    monkeypatch.setattr(LiteLLMProvider, "_through", opened)
    status, events = await rig.stream()
    assert (status, events[-1]) == (200, "[DONE]"), events
    [totals] = [found for e in events[:-1] if (found := json.loads(e).get("usage"))]
    assert (totals["completion_tokens"], "completion_tokens_details" in totals) == (OUTPUT, False), events
    assert (await the_call(rig))["outcome"] == "ok"


@pytest.mark.parametrize(
    ("reported", "kept", "cost"),
    [
        ({"cached_tokens": INPUT + 5000}, (INPUT, 0), Decimal("0.002500")),
        # 3,000 read at 0.125, the 1,000 left written at the input price, and 200 out at 10 per million.
        ({"cached_tokens": CACHED, "cache_write_tokens": 5000}, (CACHED, INPUT - CACHED), WITH_CACHED_PRICE),
    ],
    ids=["above the input", "reads and writes above the input"],
)
async def test_a_cached_count_outside_the_input_never_moves_the_cost_past_it(
    rig: Rig, reported: dict[str, int], kept: tuple[int, int], cost: Decimal
) -> None:
    """A count above the input would make the uncached part negative and the call cheaper than its output alone. The
    call list holds cache reads and cache writes that together are within the input."""
    await priced(rig)
    rig.upstream.usage = usage(reported)
    r = await rig.complete()
    assert r.status_code == 200, r.text
    call = await the_call(rig)
    assert (call["cachedInputTokens"], call["cacheWriteTokens"]) == kept, call
    assert Decimal(call["cost"]) == cost == await rig.models.spent(rig.key_id)
    assert cost >= Decimal(OUTPUT) * 10 / 1_000_000


async def test_a_call_is_held_at_the_cache_write_price_when_it_is_the_higher(rig: Rig) -> None:
    """A provider bills a prompt it writes to its cache above the input price, so a hold taken at the input price lets
    through a call that can pass the key's budget."""
    _, secret = await rig.models.key(budget="0.5")
    # About 10,000 prompt tokens and 16 of reply: 0.013 held at the input price, 1.25 at the write price.
    long = [{"role": "user", "content": "Is case DSP-2210 open? " * 1300}]

    async def ask(alias: str) -> Any:
        body = {"model": alias, "messages": long, "max_tokens": 16}
        sent = {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}
        return await rig.models.client.post("/v1/models/chat/completions", json=body, headers=sent)

    fits = await ask(rig.alias)
    assert fits.status_code == 200, "the budget does not fit the call at the input price: " + fits.text
    await priced(rig, {**CACHED_PRICE, "cacheWritePerMillion": "125"})
    sent_before = len(rig.upstream.hits)
    refused = await ask(rig.alias)
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "key_budget_exhausted"), refused.text
    assert len(rig.upstream.hits) == sent_before, "the provider was called for a call the budget could not hold"


async def test_a_cached_price_is_never_above_the_input_price_and_outlives_a_save_without_it(rig: Rig) -> None:
    """The console and the install's own writes save a version with the two prices they know; a save that erased the
    cached price would bill every cached token at the input price again. A cached read never costs more than the
    input it stands for, whichever of the two prices a save moves; a cache write does, at every provider that bills
    one."""
    await priced(rig, {**CACHED_PRICE, "cacheWritePerMillion": "1.5625"})
    (first,) = await versions(rig, rig.alias)
    version = {"providerId": first["providerId"], "modelId": "gpt-up", "clearedSensitivity": "internal"}
    plain = {"inputPerMillion": "1.25", "outputPerMillion": "10"}
    url = f"/v1/models/aliases/{rig.alias}/versions"

    above = await rig.models.client.post(url, json={**version, **plain, "cachedInputPerMillion": "2"}, headers=ADMIN)
    assert (above.status_code, above.json()["error"]["code"]) == (422, "cached_price_above_input"), above.text
    # The input price alone, moved below the cached price the version would keep.
    cheaper = {"inputPerMillion": "0.1", "outputPerMillion": "10"}
    under = await rig.models.client.post(url, json={**version, **cheaper}, headers=ADMIN)
    assert (under.status_code, under.json()["error"]["code"]) == (422, "cached_price_above_input"), under.text

    same = await rig.models.client.post(url, json={**version, **plain}, headers=ADMIN)
    assert same.status_code == 201, same.text
    other = await rig.models.client.post(url, json={**version, **plain, "modelId": "gpt-other"}, headers=ADMIN)
    assert other.status_code == 201, other.text
    kept = [
        (v["modelId"], v["cachedInputPerMillion"], v["cacheWritePerMillion"]) for v in await versions(rig, rig.alias)
    ]
    assert [(m, c and Decimal(c), w and Decimal(w)) for m, c, w in kept] == [
        # Another model's cache is priced by its own provider, so nothing carries over to it.
        ("gpt-other", None, None),
        ("gpt-up", Decimal("0.125"), Decimal("1.5625")),
        ("gpt-up", Decimal("0.125"), Decimal("1.5625")),
    ]
