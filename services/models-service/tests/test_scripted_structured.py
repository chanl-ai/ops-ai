"""The scripted model a stack runs without a provider key, by failure mode: a step that asks for JSON by schema
(Classify, Summarise, Draft) gets prose back and fails as schema_error; a read that forces its tool call (Extract
from file) gets text back and fails with every field missing; a use case's own `answer {...}` line is overridden."""

from __future__ import annotations

import json
from typing import Any

from ops_models.providers import ScriptedProvider

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["refund", "fraud", "none"]},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
        "urgent": {"type": "boolean"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "sender": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        "note": {"type": "string"},
    },
    "required": ["category", "confidence", "reason", "urgent", "tags", "sender"],
}
SMALLEST = {"category": "refund", "confidence": 0, "reason": "", "urgent": False, "tags": [], "sender": {"name": ""}}
FORMAT = {"type": "json_schema", "json_schema": {"name": "answer", "schema": SCHEMA}}


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


async def test_a_schema_answer_is_the_smallest_valid_object() -> None:
    body = {"messages": [user("Sort this email.")], "response_format": FORMAT}
    done = await ScriptedProvider().complete("fake-chat", body)
    assert done.text is not None and json.loads(done.text) == SMALLEST, done.text


async def test_a_forced_tool_call_calls_that_tool_with_the_smallest_valid_arguments() -> None:
    tools = [{"type": "function", "function": {"name": "final_result", "parameters": SCHEMA}}]
    body = {"messages": [user("Read the invoice.")], "tools": tools, "tool_choice": "required"}
    done = await ScriptedProvider().complete("fake-chat", body)
    [call] = done.tool_calls or [None]
    assert call is not None, done
    assert (call["function"]["name"], json.loads(call["function"]["arguments"])) == ("final_result", SMALLEST)


async def test_a_use_cases_answer_line_still_wins() -> None:
    body = {"messages": [user('answer {"category": "fraud", "confidence": 0.9}')], "response_format": FORMAT}
    done = await ScriptedProvider().complete("fake-chat", body)
    assert done.text is not None and json.loads(done.text) == {"category": "fraud", "confidence": 0.9}, done.text
