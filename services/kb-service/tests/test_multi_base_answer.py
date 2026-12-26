"""The answer over several bases (a risk project's own base and its team's corpus, or the corpus alone), by failure
mode: a citation that does not say which base it came from; a second base the person cannot read, or one deleted,
read and cited; a first base the person cannot read, or one deleted, answered from the others; nothing found answered
with a guess; weak matches given back with no word that none of them answers, or that a lane was skipped; an answer
citing a passage number the reply does not list; and a service token answered, though only a person asks a question
here."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import ModelsQuery
from ops_service_kit.model_calls import ModelCalls

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_query_answer import FACT, LEAD, NO_ANSWER, ScriptedChat

OPS, FRAUD = {"X-Team-Id": "team_ops"}, {"X-Team-Id": "team_fraud"}
ASK = "international wire fee"


@asynccontextmanager
async def _client(
    engine: AsyncEngine, tenant: str, tmp_path: Path, chat: ScriptedChat
) -> AsyncGenerator[httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(chat.answer), base_url="http://models")
    query = ModelsQuery(ModelCalls(http, "kb-key"))
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=query) as client:
        yield client


async def _base(client: httpx.AsyncClient, name: str, text: str, team: dict[str, str], **answer: Any) -> str:
    """A base of `team` holding one page; rerank off, so the scripted chat is asked only for the written answer."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": name, "owner": "j@x.com"}, headers=team), 201)
    patch = {"answer": {"noAnswerMessage": NO_ANSWER, **answer}, "retrieval": {"rerank": False}}
    data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json=patch, headers=team))
    page = {"title": name, "text": f"## International wires\n\n{text}"}
    data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=page, headers=team), 201)
    return kb["id"]


async def _answer(client: httpx.AsyncClient, kb_ids: list[str], question: str = ASK) -> httpx.Response:
    return await client.post("/v1/knowledge-bases/answers", json={"kbIds": kb_ids, "question": question}, headers=OPS)


async def test_each_citation_names_the_base_its_passage_came_from(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with _client(engine, tenant, tmp_path, ScriptedChat()) as client:
        project = await _base(client, "Vendor review", f"{LEAD}{FACT}", OPS)
        corpus = await _base(client, "Wire policy", "An international wire fee is reviewed every year.", OPS)
        got = data(await _answer(client, [project, corpus]))
    assert got["read"] == [project, corpus], got
    assert FACT in got["answer"] and {c["kbId"] for c in got["citations"]} == {project, corpus}, got


async def test_a_second_base_the_person_cannot_read_or_one_deleted_is_skipped_and_never_cited(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with _client(engine, tenant, tmp_path, ScriptedChat()) as client:
        project = await _base(client, "Vendor review", f"{LEAD}{FACT}", OPS)
        theirs = await _base(client, "Fraud wires", "An international wire fee is 30 dollars.", FRAUD)
        gone = await _base(client, "Old policy", "An international wire fee is 10 dollars.", OPS)
        assert (await client.delete(f"/v1/knowledge-bases/{gone}", headers=OPS)).status_code == 204
        for corpus in (theirs, gone):
            got = data(await _answer(client, [project, corpus]))
            assert got["read"] == [project], got
            assert got["citations"] and {c["kbId"] for c in got["citations"]} == {project}, got


async def test_a_first_base_the_person_cannot_read_or_one_deleted_is_refused_as_unknown(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat()
    async with _client(engine, tenant, tmp_path, chat) as client:
        corpus = await _base(client, "Wire policy", f"{LEAD}{FACT}", OPS)
        theirs = await _base(client, "Fraud wires", "An international wire fee is 30 dollars.", FRAUD)
        gone = await _base(client, "Vendor review", "An international wire fee is 10 dollars.", OPS)
        assert (await client.delete(f"/v1/knowledge-bases/{gone}", headers=OPS)).status_code == 204
        for first in (theirs, gone):
            r = await _answer(client, [first, corpus])
            assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", r.text
        too_many = await _answer(client, [corpus, corpus, corpus])
        assert too_many.status_code == 400, too_many.text
    assert chat.asked == []


async def test_a_service_token_is_refused_even_with_knowledge_view(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat()
    async with _client(engine, tenant, tmp_path, chat) as client:
        corpus = await _base(client, "Wire policy", f"{LEAD}{FACT}", OPS)
        # Named to the base's team, so only the person-only check can refuse it.
        token = mint_service_token(
            dev_service_signer(), service="agents", audience="kb", tenant_id=tenant, ttl_s=TEST_TOKEN_TTL_S,
            scopes=["knowledge:view"], team_id=OPS["X-Team-Id"],
        )  # fmt: skip
        r = await client.post(
            "/v1/knowledge-bases/answers",
            json={"kbIds": [corpus], "question": ASK},
            headers={"Authorization": f"Bearer {token}"},
        )
    assert (r.status_code, r.json()["error"]["code"]) == (403, "scope_required"), r.text
    assert chat.asked == []


async def test_nothing_found_says_the_first_bases_no_answer_message_with_no_citations_and_no_model_call(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat()
    async with _client(engine, tenant, tmp_path, chat) as client:
        corpus = await _base(client, "Wire policy", f"{LEAD}{FACT}", OPS)
        got = data(await _answer(client, [corpus], question="Weather in Lisbon tomorrow?"))
    assert got["answer"] == NO_ANSWER and got["citations"] == [] and got["noAnswer"] is True, got
    assert got["read"] == [corpus] and chat.asked == [], got


async def test_weak_matches_with_no_written_answer_say_so_and_name_the_lane_that_did_not_run(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """No answer is written when the model is down or the base gives back pieces only. The passages are then the reply,
    which says when none of them answers and, as the query route does, which lanes ran. This install has no embedding
    model, so the meaning lane is skipped."""
    weak = "international wire forecast Lisbon"
    chat = ScriptedChat(down=True)
    async with _client(engine, tenant, tmp_path, chat) as client:
        text = f"{LEAD}{FACT} The fee is set every year."
        no_model = await _base(client, "Wire policy", text, OPS)
        pieces = await _base(client, "Wire pieces", text, OPS, shape="chunks")
        for kb_id in (no_model, pieces):
            got = data(await _answer(client, [kb_id], question=weak))
            assert got["shape"] == "chunks" and got["citations"], got
            assert got.get("noAnswer") is True, f"weak matches alone, and the reply holds {[*got]}"
            asked = {"question": weak}
            query = data(await client.post(f"/v1/knowledge-bases/{kb_id}/query", json=asked, headers=OPS))
            assert got["lanes"] == query["lanes"] and got["lanes"]["ran"] == ["keyword"], got
            assert [s["lane"] for s in got["lanes"]["skipped"] if s["reason"]] == ["meaning"], got["lanes"]
            good = data(await _answer(client, [kb_id]))
            assert good["citations"] and "noAnswer" not in good, good
        chat.down = False
        written = data(await _answer(client, [no_model], question=weak))
        assert FACT in written["answer"] and "noAnswer" not in written, written


async def test_an_answer_citing_a_number_the_reply_does_not_list_is_declined(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat(cite=False, says=f"{FACT} [7]")
    async with _client(engine, tenant, tmp_path, chat) as client:
        project = await _base(client, "Vendor review", f"{LEAD}{FACT}", OPS)
        got: dict[str, Any] = data(await _answer(client, [project]))
    assert len(chat.asked) == 1, chat.asked
    assert got["answer"] == NO_ANSWER and got["citations"] == [] and got["noAnswer"] is True, got
