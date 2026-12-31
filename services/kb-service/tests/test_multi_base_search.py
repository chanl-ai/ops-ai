"""One search over several knowledge bases, by failure mode: a strict base loosened by a loose one, a base filling more
places than it returns, one base's count of passages per document used for another's, a call over more bases than the
install allows, one base's rewrite wording used for another's question, and passages reranked under a base's own lowest
score returned, or another base held to it."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_rerank_and_rewrite import FakeQuery

ASK = "outgoing domestic wire costs"
HALF = "A domestic wire is taken at the branch."


async def base(client: httpx.AsyncClient, name: str, retrieval: dict[str, Any], *texts: str) -> str:
    kb = data(await client.post("/v1/knowledge-bases", json={"name": name, "owner": "j@x.com"}), 201)
    for n, text in enumerate(texts):
        page = {"title": f"{name} {n}", "text": f"## {name} {n}\n\n{text}"}
        data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=page), 201)
    if retrieval:
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"retrieval": retrieval}))
    return str(kb["id"])


async def found(client: httpx.AsyncClient, kb_ids: list[str], question: str = ASK) -> list[dict[str, Any]]:
    body = {"kbIds": kb_ids, "question": question}
    return data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]


def fees(*amounts: int) -> list[str]:
    return [f"An outgoing domestic wire costs {n} dollars." for n in amounts]


async def test_a_strict_bases_floor_still_holds_beside_a_loose_base(client: httpx.AsyncClient) -> None:
    strict = await base(client, "Strict", {"searchMode": "keyword", "threshold": 0.9}, HALF)
    loose = await base(client, "Loose", {"searchMode": "keyword", "threshold": 0.0}, f"{HALF} Loose.")
    assert [p["kbId"] for p in await found(client, [loose])] == [loose]
    assert await found(client, [strict]) == []
    assert {p["kbId"] for p in await found(client, [strict, loose])} == {loose}


async def test_a_base_never_fills_more_places_than_it_returns(client: httpx.AsyncClient) -> None:
    one = await base(client, "One", {"chunkLimit": 1}, *fees(10, 20, 30))
    many = await base(client, "Many", {"chunkLimit": 10}, *fees(40, 50, 60))
    taken = Counter(p["kbId"] for p in await found(client, [one, many]))
    assert taken == {one: 1, many: 3}, taken


@pytest.mark.usefixtures("sections_apart")
async def test_each_bases_document_gives_that_bases_own_number_of_passages(client: httpx.AsyncClient) -> None:
    settings = {"searchMode": "keyword", "rerank": False, "chunkLimit": 10}

    def sections(name: str) -> str:
        return "\n\n".join(f"## Branch {n}\n\nAt {name} branch {n} {text}" for n, text in enumerate(fees(*range(6))))

    one = await base(client, "One", {**settings, "chunksPerDocument": 1}, sections("north"))
    four = await base(client, "Four", {**settings, "chunksPerDocument": 4}, sections("south"))
    taken = Counter(p["kbId"] for p in await found(client, [one, four]))
    assert taken == {one: 1, four: 4}, taken


async def test_a_call_over_ten_bases_is_refused(client: httpx.AsyncClient) -> None:
    ids = [await base(client, f"Base {n}", {}, *fees(n)) for n in range(11)]
    assert await found(client, ids[:10])
    r = await client.post("/v1/knowledge-bases/search", json={"kbIds": ids, "question": ASK})
    assert r.status_code == 400, r.text


async def rewrites_for(engine: AsyncEngine, tenant: str, tmp_path: Path, *instructions: str) -> list[str]:
    """The instructions the model was given when one search covers a base per instruction."""
    model = FakeQuery(rewritten=ASK)
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=model) as client:
        ids: list[str] = []
        for n, words in enumerate(instructions):
            how = {"rewrite": "rewrite", "rewriteInstructions": words, "queryModel": "bank-fast"}
            ids.append(await base(client, f"Base {n}", how, *fees(n)))
        await found(client, ids)
    return [asked[1] for step, asked in model.asked if step == "rewrite"]


async def test_each_bases_question_is_rewritten_with_its_own_instruction(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    sent = await rewrites_for(engine, tenant, tmp_path, "Card terms.", "Wire terms.", "Card terms.")
    assert sorted(sent) == ["Card terms.", "Wire terms."], sent


async def test_one_call_rewrites_at_most_three_times(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    sent = await rewrites_for(engine, tenant, tmp_path, "One.", "Two.", "Three.", "Four.")
    assert len(sent) == 3, sent


async def test_each_base_drops_the_passages_reranked_under_its_own_lowest_score(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """Each base holds a passage scored 9 and one scored 3. `rerankThreshold` is 1 on a new base, so both return;
    saved as 5 on one base, that base alone loses the passage scored 3, also when both are searched together."""
    model = FakeQuery({"dollars": 9, "taken at": 3})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=model) as client:
        settings = {"searchMode": "keyword", "threshold": 0.1, "rerank": True}
        strict = await base(client, "Strict", settings, *fees(10), f"{HALF} Strict.")
        loose = await base(client, "Loose", settings, *fees(20), f"{HALF} Loose.")

        async def scored(*kb_ids: str) -> tuple[list[tuple[str, float]], int]:
            reply = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": kb_ids, "question": ASK}))
            return sorted((p["kbId"], p["reranked"]) for p in reply["passages"]), reply["rerank"]["dropped"]

        assert await scored(strict) == ([(strict, 3), (strict, 9)], 0)
        new = data(await client.get(f"/v1/knowledge-bases/{strict}"))["retrieval"]
        assert new.get("rerankThreshold") == 1, f"a new base's retrieval settings: {new}"
        saved = await client.patch(f"/v1/knowledge-bases/{strict}", json={"retrieval": {"rerankThreshold": 5}})
        assert data(saved)["retrieval"]["rerankThreshold"] == 5
        assert await scored(strict) == ([(strict, 9)], 1)
        assert await scored(strict, loose) == (sorted([(strict, 9), (loose, 3), (loose, 9)]), 1)
