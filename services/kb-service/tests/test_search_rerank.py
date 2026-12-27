"""Rerank on the search route, the one agents search through, by failure mode: a base with Rerank on answers agents in
the fused order; a slow reranker outlasts the search's wait, or the wait its caller says it has left; and an agent's
search scores more pieces than the wait allows."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_rerank_and_rewrite import FakeQuery, base_with_pages, reranked, search


class Stuck(FakeQuery):
    """A reranker that answers long after anyone stopped waiting."""

    async def scores(
        self, question: str, pieces: list[str], *, alias: str, tenant: str, deadline: float | None = None
    ) -> list[float | None]:
        await asyncio.sleep(30)
        return [1.0 for _ in pieces]


async def test_a_base_with_rerank_on_reranks_an_agents_search(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    fake = FakeQuery({"25 dollars": 2, "5 pm": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        found = await search(client, await base_with_pages(client, {"rerank": True}), "outgoing domestic wire costs")
    assert [p["title"] for p in found["passages"]] == ["Wire cutoff", "Wire fees"], found["passages"]
    assert found["rerank"]["ran"] is True, found


@pytest.mark.parametrize(
    ("search_wait", "sent"), [("0.5", {}), ("20", {"deadlineMs": 1000})], ids=["own-wait", "callers-wait"]
)
async def test_a_slow_reranker_is_skipped_inside_the_wait(
    *,
    engine: AsyncEngine,
    tenant: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    search_wait: str,
    sent: dict[str, Any],
) -> None:
    monkeypatch.setenv("OPS_KB_SEARCH_WAIT_S", search_wait)
    monkeypatch.setenv("OPS_KB_RERANK_WAIT_S", "20")
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=Stuck()) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        body = {"kbIds": [kb_id], "question": "domestic wire", **sent}
        answered: httpx.Response = await asyncio.wait_for(client.post("/v1/knowledge-bases/search", json=body), 5)
    found = data(answered)
    assert len(found["passages"]) == 2 and found["rerank"]["skipped"] == "timeout", found


async def test_an_agents_search_scores_at_most_twice_the_bases_piece_limit(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery({"25 dollars": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True, "chunkLimit": 1})
        for title in ("Wire limits", "Wire holds"):
            body = {"title": title, "text": f"## {title}\n\nA domestic wire over the limit is held."}
            data(await client.post(f"/v1/knowledge-bases/{kb_id}/pages", json=body), 201)
        await search(client, kb_id, "domestic wire")
    assert [n for _, n, _ in reranked(fake)] == [2], fake.asked
