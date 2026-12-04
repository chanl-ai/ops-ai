"""The scripted model a stack runs without a provider key, by failure mode: a step that asks for JSON by schema
(Classify, Summarise, Draft) gets prose back and fails as schema_error; a read that forces its tool call (Extract
from file) gets text back and fails with every field missing; a use case's own `answer {...}` line is overridden."""

from __future__ import annotations

import json
from typing import Any, cast

from ops_models.providers import ScriptedProvider
from ops_service_kit.http import Json, JsonList

SCHEMA: Json = {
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
SMALLEST: Json = {"category": "none", "confidence": 0, "reason": "", "urgent": True, "tags": [], "sender": {"name": ""}}
FORMAT: Json = {"type": "json_schema", "json_schema": {"name": "answer", "schema": SCHEMA}}


def user(text: str) -> Json:
    return {"role": "user", "content": text}


async def test_a_schema_answer_is_the_smallest_valid_object() -> None:
    body: Json = {"messages": [user("Sort this email.")], "response_format": FORMAT}
    done = await ScriptedProvider().complete("fake-chat", body)
    assert done.text is not None and json.loads(done.text) == SMALLEST, done.text


async def test_a_forced_tool_call_calls_that_tool_with_the_smallest_valid_arguments() -> None:
    tools: JsonList = [{"type": "function", "function": {"name": "final_result", "parameters": SCHEMA}}]
    body: Json = {"messages": [user("Read the invoice.")], "tools": tools, "tool_choice": "required"}
    done = await ScriptedProvider().complete("fake-chat", body)
    [call] = done.tool_calls or [None]
    assert call is not None, done
    fn = cast(Json, call["function"])
    assert (fn["name"], json.loads(str(fn["arguments"]))) == ("final_result", SMALLEST)


async def test_a_use_cases_answer_line_still_wins() -> None:
    body: Json = {"messages": [user('answer {"category": "fraud", "confidence": 0.9}')], "response_format": FORMAT}
    done = await ScriptedProvider().complete("fake-chat", body)
    assert done.text is not None and json.loads(done.text) == {"category": "fraud", "confidence": 0.9}, done.text


GUARD: Json = {
    "type": "object",
    "properties": {"topic": {"type": "string", "enum": ["investment advice", "none"]}, "reason": {"type": "string"}},
    "required": ["topic"],
}
JUDGE: Json = {
    "type": "object",
    "properties": {"passed": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["passed", "reason"],
}


async def called(schema: Json, said: str) -> Any:
    tools: JsonList = [{"type": "function", "function": {"name": "answer", "parameters": schema}}]
    choice: Json = {"type": "function", "function": {"name": "answer"}}
    done = await ScriptedProvider().complete(
        "fake-chat", {"messages": [user(said)], "tools": tools, "tool_choice": choice}
    )
    fn = cast(Json, (done.tool_calls or [{}])[0]["function"])
    return json.loads(str(fn["arguments"]))


async def test_a_guard_and_a_judge_pass_by_default_and_an_answer_line_makes_them_refuse() -> None:
    """A guard check answered its first topic, a blocked one, and a judge false, so every walk on a keyless stack
    was stopped by its own checks."""
    assert await called(GUARD, "Should I buy shares?") == {"topic": "none"}
    assert await called(JUDGE, "Check the reply.") == {"passed": True, "reason": ""}
    refused = await called(JUDGE, 'answer {"passed": false, "reason": "No source."}')
    assert refused == {"passed": False, "reason": "No source."}
