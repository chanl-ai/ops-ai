"""An OpenAI answer that comes in several message items, sent by OpenAI's Responses API as an agent's calls are, by
failure mode: the note on the way and the answer shown as one text, twice the same; a note left out that no answer
follows, or that stands before a tool call; two items running into each other or changing places; an answer in a
schema's form lost behind a note; and a whole answer read by another rule than a stream."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ops_models.providers import LiteLLMProvider, StreamUsage

from .conftest import NOTE, openai_answering, said
from .conftest import SHOWN as ANSWER
from .conftest import WITH_AN_EFFORT as ASKED

FORM = '{"missing": "wire ID"}'
CALL = {
    "id": "fc_1",
    "type": "function_call",
    "call_id": "call_1",
    "name": "place_wire_hold",
    "arguments": "{}",
    "status": "completed",
}
SCHEMA = {"type": "object", "properties": {"missing": {"type": "string"}}, "required": ["missing"]}
IN_A_FORM: dict[str, Any] = {
    **ASKED,
    "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "schema": SCHEMA}},
}


@pytest.mark.parametrize(
    ("items", "shown", "calls", "asked"),
    [
        ([said(0, "commentary", NOTE), said(1, "final_answer", ANSWER)], ANSWER, [], ASKED),
        ([said(0, "commentary", NOTE)], NOTE, [], ASKED),
        (
            [said(0, "commentary", NOTE), CALL, said(2, "final_answer", ANSWER)],
            f"{NOTE}\n\n{ANSWER}",
            ["place_wire_hold"],
            ASKED,
        ),
        ([said(0, "commentary", NOTE), said(1, "final_answer", FORM)], FORM, [], IN_A_FORM),
    ],
    ids=[
        "a note, then the answer",
        "a note alone",
        "a note, a call, then the answer",
        "a note, then an answer in a form",
    ],
)
async def test_an_answer_in_several_items_is_shown_once(
    items: list[dict[str, Any]], shown: str, calls: list[str], asked: dict[str, Any]
) -> None:
    async with openai_answering(items) as address, httpx.AsyncClient() as client:
        provider = LiteLLMProvider(
            address, "made-up-key", client, call="call-1", retries=0, timeout=5, deadline=10, connect_wait=2
        )
        usage = StreamUsage()
        chunks = [c async for c in provider.stream("gpt-5.4-mini", asked, usage)]
        done = await provider.complete("gpt-5.4-mini", asked)
    deltas: list[Any] = [choice["delta"] for c in chunks for choice in c["choices"]]  # pyright: ignore
    ends = [choice["finish_reason"] for c in chunks for choice in c["choices"] if choice.get("finish_reason")]  # pyright: ignore
    calls_sent: list[list[Any]] = [d.get("tool_calls") or [] for d in deltas]
    named = [t["function"]["name"] for sent in calls_sent for t in sent if t["function"].get("name")]
    assert ("".join(d.get("content") or "" for d in deltas), named) == (shown, calls)
    assert (ends, usage.input_tokens, usage.output_tokens) == (["tool_calls" if calls else "stop"], 10, 5)
    assert (done.text, [c["function"]["name"] for c in done.tool_calls]) == (shown, calls)  # pyright: ignore
