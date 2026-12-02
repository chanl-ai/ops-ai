"""The query route's written answer, by failure mode: a base whose shape is answer_with_citations gets the first
passage's 280-character snippet instead of an answer, so a fact further into the passage is never said; an answer that
cites no passage is shown though the base withholds one; a model that cannot answer fails the query instead of giving
the passages back with the reason."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import ModelsQuery
from ops_service_kit.model_calls import ModelCalls

from .conftest import kb_client
from .test_bases_and_sources import data

# The fee sits well past the first 280 characters of its passage, where a snippet cuts it off.
LEAD = "Outgoing wires are sent through the bank's correspondent network and settle the same business day. " * 4
FACT = "An outgoing international wire costs 45 dollars."
NO_ANSWER = "I could not find that in the payments handbook."


class ScriptedChat:
    """models-service's chat route as kb-service's query model calls it: answers from the passages it was sent, citing
    passage 1 unless told not to, or refuses as a down provider does."""

    def __init__(self, *, cite: bool = True, down: bool = False) -> None:
        self.cite, self.down = cite, down
        self.asked: list[dict[str, Any]] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body)
        if self.down:
            return httpx.Response(503, json={"error": {"code": "provider_unreachable", "message": "down"}})
        sent = body["messages"][-1]["content"]
        said = FACT if FACT in sent else "I do not know."
        args = json.dumps({"answer": f"{said} [1]" if self.cite else said})
        call = {"id": "c1", "type": "function", "function": {"name": "final_result", "arguments": args}}
        reply = {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}, "finish_reason": "tool_calls"}]}
        return httpx.Response(200, json={**reply, "usage": {"prompt_tokens": 40, "completion_tokens": 9}})


async def ask(engine: AsyncEngine, tenant: str, tmp_path: Path, chat: ScriptedChat) -> dict[str, Any]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(chat.answer), base_url="http://models")
    query = ModelsQuery(ModelCalls(http, "kb-key"))
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=query) as client:
        kb = data(
            await client.post("/v1/knowledge-bases", json={"name": "Payments", "owner": "james@harborpine.example"}),
            201,
        )
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"answer": {"noAnswerMessage": NO_ANSWER}}))
        page = {"title": "Wire fees", "text": f"## International wires\n\n{LEAD}{FACT}"}
        data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=page), 201)
        return data(
            await client.post(f"/v1/knowledge-bases/{kb['id']}/query", json={"question": "international wire fee"})
        )


async def test_an_answer_base_says_a_fact_from_past_the_snippet_with_its_citation(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat()
    got = await ask(engine, tenant, tmp_path, chat)
    assert FACT in got["answer"] and "[1]" in got["answer"], got["answer"]
    assert got["shape"] == "answer_with_citations" and got["citations"] and len(chat.asked) == 1, got


async def test_an_uncited_answer_is_withheld_with_the_bases_message(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(cite=False))
    assert got["answer"] == NO_ANSWER and got["shape"] == "answer_with_citations", got


async def test_a_model_that_cannot_answer_gives_the_passages_back_and_says_why(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(down=True))
    assert got["shape"] == "chunks" and got["chunks"] and got["synthesisMs"] == 0, got
    assert got["answerSkipped"] == "model_unavailable: provider_unreachable", got
