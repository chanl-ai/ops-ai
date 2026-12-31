"""A single structured call (no loop) keeps the cached input count its answer reports: in what the call returns as
spent, and in what the endpoint's `answered` is told. The gateway is faked at the HTTP edge."""

from __future__ import annotations

from typing import Any, cast

import httpx
from openai import AsyncOpenAI

from ops_agent_kernel import structured
from ops_agent_kernel.contract import ModelEndpoint

ANSWER = {
    "id": "chatcmpl_1",
    "object": "chat.completion",
    "created": 1,
    "model": "bank-standard",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "Nine."}, "finish_reason": "stop"}],
    "usage": {
        "prompt_tokens": 30,
        "completion_tokens": 1,
        "total_tokens": 31,
        "prompt_tokens_details": {"cached_tokens": 20},
    },
}


async def test_a_structured_call_returns_and_tells_the_cached_count_its_answer_reports() -> None:
    gateway = httpx.MockTransport(lambda _: httpx.Response(200, json=ANSWER))
    http = httpx.AsyncClient(transport=gateway)
    client = AsyncOpenAI(base_url="http://models/v1", api_key="mk", http_client=cast(Any, http))
    told: list[tuple[object, ...]] = []

    def answered(*got: object) -> None:
        told.append(got)

    endpoint = ModelEndpoint(client, "bank-standard", answered=cast(Any, answered))
    said = await structured.ask(endpoint, system="Answer in a word.", prompt="How many?", purpose="turn")
    spent = said.usage
    assert (spent.input_tokens, getattr(spent, "cached_input_tokens", None), spent.output_tokens) == (30, 20, 1)
    # `answered` is told two values for the one call: what it spent, and its seconds.
    assert [(len(got), getattr(got[0], "cached_input_tokens", None), type(got[-1])) for got in told] == [
        (2, 20, float)
    ], told
