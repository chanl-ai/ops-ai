"""The time a caller says it has left (`X-Call-Deadline-S`), by failure mode: a provider that cannot be connected to
(refused, or a connect that never completes) answered `provider_unreachable` after the caller's wait has ended, on a
chat, a stream and an embedding; a refused connect not sent again though the caller had time to wait for the retry; a
call without the header that reads a connect timeout as the provider being slow, or is no longer retried; and a header
that is not a time left shortening a call, or one that is cutting off a request the provider already has. Every test
counts the provider's hits against the rows written."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from ops_models.providers import litellm_module
from ops_service_kit.settings import Settings

from .conftest import Models
from .test_litellm_provider import Rig, keyless_alias, rigged, rows

HEADER = "X-Call-Deadline-S"
# What a caller keeps back from its wait for the answer to travel (`models_deadline_margin_s`).
MARGIN = 0.5


async def send(rig: Rig, alias: str, via: str, left: float) -> tuple[httpx.Response, float]:
    """One call of kind `via` (chat, stream or embed) that says its caller has `left` seconds, and how long it took."""
    headers = {"Authorization": f"Bearer {rig.secret}", "X-Tenant-Id": "local", HEADER: str(left)}
    messages = [{"role": "user", "content": "Is case DSP-2210 open?"}]
    started = time.monotonic()
    if via == "embed":
        r = await rig.models.client.post(
            "/v1/models/embeddings", json={"model": alias, "input": ["Is case DSP-2210 open?"]}, headers=headers
        )
    else:
        body = {"model": alias, "messages": messages, "stream": via == "stream"}
        r = await rig.models.client.post("/v1/models/chat/completions", json=body, headers=headers)
    return r, time.monotonic() - started


@pytest.mark.parametrize(
    ("step", "via", "left"),
    [
        # Refused at once: the first backoff (0.5 s at least) is longer than the time left, so it is not sent again.
        # Without the header this call is sent three times and takes 3.5 s at least.
        ("connect", "chat", 0.4),
        # Never completes: an attempt waits for the connect no longer than its connect wait or the time left.
        ("blackhole", "chat", 2.5),
        ("blackhole", "stream", 2.5),
        ("blackhole", "embed", 2.5),
    ],
)
async def test_a_provider_that_cannot_be_connected_to_is_unreachable_before_the_callers_wait_ends(
    models: Models, monkeypatch: pytest.MonkeyPatch, *, step: str, via: str, left: float
) -> None:
    # 2.5 s stands in for the 60 s one attempt waits today, and 1 s for the connect wait that is shorter than it.
    monkeypatch.setenv("OPS_MODELS_PROVIDER_WAIT_S", "2.5")
    monkeypatch.setenv("OPS_MODELS_PROVIDER_CONNECT_S", "1")
    # The app imports LiteLLM when it starts; this rig serves it without a lifespan, so the first call would pay the
    # 1.3 s import inside the time the caller gave it.
    litellm_module()
    async with rigged(models) as rig:
        embed = via == "embed"
        alias, model = (await keyless_alias(rig, "embedding"), "gpt-local") if embed else (rig.alias, "gpt-up")
        rig.upstream.steps[model] = [step] * 6
        r, took = await send(rig, alias, via, left)
        hits = rig.upstream.hits
        code = r.json().get("error", {}).get("code")
        seen = [(h[1], round(h[2] - hits[0][2], 1), c) for h, c in zip(hits, rig.upstream.connects, strict=True)]
        assert (r.status_code, code) == (502, "provider_unreachable"), f"{r.text} after {took:.1f}s, hits {seen}"
        # Answered inside the time the caller said it had, plus the margin it keeps back for the answer to travel.
        assert took < left + MARGIN, f"answered after {took:.1f}s, the caller had {left}s; hits (step, at, wait) {seen}"
        if step == "connect":
            assert len(hits) == 1, "a refused call was sent again with no time left to wait for it"
        assert max(c for c in rig.upstream.connects if c is not None) <= 1.0, rig.upstream.connects
        assert rig.upstream.open_attempts == 0, "an attempt is still waiting on the provider"
        found = await rows(rig.models, rig.key_id)
        assert len(found) == len(hits), found
        assert [c["reason"] for c in found if c["attempt_of"] is None] == ["provider_unreachable"], found


async def test_a_refused_connect_is_sent_again_when_the_caller_has_time_for_the_retry(models: Models) -> None:
    # kb's search wait: about 3.5 s in the header, shorter than the 5 s connect wait, so one refused connect must not
    # end the step when the retry fits in the time left.
    litellm_module()
    async with rigged(models) as rig:
        rig.upstream.steps["gpt-up"] = ["connect"]
        r, took = await send(rig, rig.alias, "chat", 3.5)
        hits = rig.upstream.hits
        seen = [(h[1], round(h[2] - hits[0][2], 1)) for h in hits]
        assert (r.status_code, len(hits)) == (200, 2), f"{r.text} after {took:.1f}s, hits (step, at) {seen}"
        found = await rows(rig.models, rig.key_id)
        assert len(found) == len(hits), found


async def test_without_the_header_a_connect_that_times_out_is_unreachable_and_sent_again_as_before(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_MODELS_PROVIDER_WAIT_S", "2")
    monkeypatch.setenv("OPS_MODELS_PROVIDER_CONNECT_S", "0.3")
    async with rigged(models) as rig:
        rig.upstream.steps["gpt-up"] = ["blackhole"] * 3
        r = await rig.complete()
        hits = rig.upstream.hits
        assert (r.status_code, r.json()["error"]["code"], len(hits)) == (502, "provider_unreachable", 3), r.text
        assert rig.upstream.connects == [0.3, 0.3, 0.3], "every attempt waits the connect wait, not the provider's wait"
        found = await rows(rig.models, rig.key_id)
        assert sorted((c["outcome"], c["reason"]) for c in found) == [
            ("error", "provider_unreachable"),
            ("retried", "provider_unreachable"),
            ("retried", "provider_unreachable"),
        ], found
        assert await rig.models.spent(rig.key_id) == 0
    assert Settings.model_fields["models_provider_connect_s"].default == 5


async def test_a_callers_deadline_only_shortens_a_call_and_never_cuts_off_a_request_the_provider_has(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_MODELS_CALL_DEADLINE_S", "3")
    monkeypatch.setenv("OPS_MODELS_LITELLM_RETRIES", "1")
    async with rigged(models) as rig:
        hits = rig.upstream.hits
        rig.upstream.steps["gpt-up"] = ["connect", "connect"]
        r = await rig.complete(**{HEADER: "0.2"})
        assert (r.status_code, len(hits)) == (502, 1), "a deadline shorter than the first wait ends the retries"
        # Above the service's own deadline, zero, negative, not a number, infinite, text: each is read as no header.
        odd = ["999", "0", "-1", "nan", "inf", "soon"]
        rig.upstream.steps["gpt-up"] = ["connect"] * 12
        answers = await asyncio.gather(*(rig.complete(**{HEADER: value}) for value in odd))
        assert [a.status_code for a in answers] == [502] * len(odd), [a.text for a in answers]
        assert len(hits) == 1 + 12, f"a header that is no time left shortened a call: {len(hits)} hits"
        # A request the provider has is waited for until the service's own deadline, whatever the caller said.
        rig.upstream.steps["gpt-up"] = ["hang"]
        started = time.monotonic()
        r = await rig.complete(**{HEADER: "0.2"})
        took = time.monotonic() - started
        assert (r.status_code, r.json()["error"]["code"]) == (504, "provider_timeout"), r.text
        assert took >= 2.5, f"a request the provider had was cut off after {took:.1f}s, not at the service's 3 s"
        found = await rows(rig.models, rig.key_id)
        assert len(found) == len(hits) == 1 + 12 + 1, found
        assert len([c for c in found if c["attempt_of"] is None]) == 1 + len(odd) + 1, "one row of its own per call"
        assert await rig.models.spent(rig.key_id) == 0
