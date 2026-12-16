"""Extract from text with a document type that has a true-or-false field: the step asks the model for a boolean, not
for text that then has to be read as one."""

from __future__ import annotations

from typing import Any

from ops_engine.ai_steps import resolve_fields, run
from ops_engine.ports import AgentResult, PromptRequest


class Prompts:
    def __init__(self) -> None:
        self.requests: list[PromptRequest] = []

    async def prompt(self, request: PromptRequest) -> AgentResult:
        self.requests.append(request)
        return AgentResult(True, {"smoker": False})


async def applicant_fields(type_id: str, version: int | None) -> list[dict[str, Any]]:
    return [{"key": "smoker", "label": "Smoker", "type": "boolean"}]


async def test_extract_from_text_asks_for_a_boolean_field_as_a_boolean() -> None:
    prompts = Prompts()
    params = await resolve_fields({"documentType": {"id": "applicant"}, "text": "Smoker: No"}, applicant_fields)
    await run("ops.ai.extractText", params, prompts, turn_id="turn_1")
    schema: dict[str, Any] = prompts.requests[0].output_schema
    assert "boolean" in schema["properties"]["smoker"]["type"]
