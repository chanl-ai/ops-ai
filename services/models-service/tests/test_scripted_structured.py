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
SMALLEST = {"category": "none", "confidence": 0, "reason": "", "urgent": True, "tags": [], "sender": {"name": ""}}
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


GUARD = {
    "type": "object",
    "properties": {"topic": {"type": "string", "enum": ["investment advice", "none"]}, "reason": {"type": "string"}},
    "required": ["topic"],
}
JUDGE = {
    "type": "object",
    "properties": {"passed": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["passed", "reason"],
}


async def called(schema: dict[str, Any], said: str) -> Any:
    tools = [{"type": "function", "function": {"name": "answer", "parameters": schema}}]
    choice = {"type": "function", "function": {"name": "answer"}}
    done = await ScriptedProvider().complete(
        "fake-chat", {"messages": [user(said)], "tools": tools, "tool_choice": choice}
    )
    return json.loads((done.tool_calls or [{}])[0]["function"]["arguments"])


async def test_a_guard_and_a_judge_pass_by_default_and_an_answer_line_makes_them_refuse() -> None:
    """A guard check answered its first topic, a blocked one, and a judge false, so every walk on a keyless stack
    was stopped by its own checks."""
    assert await called(GUARD, "Should I buy shares?") == {"topic": "none"}
    assert await called(JUDGE, "Check the reply.") == {"passed": True, "reason": ""}
    refused = await called(JUDGE, 'answer {"passed": false, "reason": "No source."}')
    assert refused == {"passed": False, "reason": "No source."}
