"""Rerank on the search route, the one agents search through, by failure mode: a base with Rerank on answers agents in
the fused order; a slow reranker outlasts the search's wait, or the wait its caller says it has left; an agent's
search scores more pieces than the wait allows; a query asked for an agent scores the larger pool all the same; and
one long document fills the pool the reranker scores, so the reply holds its passages and none of the other
documents that answer."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import StepSpend

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_rerank_and_rewrite import FakeQuery, base_with_pages, query, reranked, search


class Stuck(FakeQuery):
    """A reranker that answers long after anyone stopped waiting."""

    async def scores(
        self,
        question: str,
        pieces: list[str],
        *,
        alias: str,
        tenant: str,
        deadline: float | None = None,
        spend: StepSpend | None = None,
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


async def test_a_query_asked_with_the_agents_limits_scores_at_most_twice_the_bases_piece_limit(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """Ten matches and a limit of 3: a query scores them all, and the same query under the agent's limits scores 6.
    The two questions differ so neither reads the other's cached scores."""
    fake = FakeQuery({"25 dollars": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True, "chunkLimit": 3})
        for n in range(8):
            body = {"title": f"Wire rule {n}", "text": f"## Rule {n}\n\nA domestic wire follows rule number {n}."}
            data(await client.post(f"/v1/knowledge-bases/{kb_id}/pages", json=body), 201)
        asks = {"a domestic wire": {}, "domestic wire": {"agentLimits": True}}
        replies = {
            q: await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": q, **sent})
            for q, sent in asks.items()
        }
    assert [r.status_code for r in replies.values()] == [200, 200], [r.text for r in replies.values()]
    shown = {q: n for q, n, _ in reranked(fake)}
    assert shown["a domestic wire"] > 6 >= shown["domestic wire"] > 0, fake.asked
    traces = {q: r.json()["data"]["rerank"] for q, r in replies.items()}
    assert {q: t["scored"] for q, t in traces.items()} == shown, traces
    assert {q: t.get("limits") for q, t in traces.items()} == {"a domestic wire": "query", "domestic wire": "agent"}


async def test_a_long_document_leaves_room_in_the_rerank_pool_for_the_other_documents_that_answer(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """One page of 24 sections, each holding every word of the question, and five short pages holding three of the
    five: the long page's sections come first in the fused order, and the reranker scores every passage the same."""
    sections = "\n\n".join(
        f"## Corridor {n}\n\nLedger note {n}: the domestic wire transfer fee limit for corridor {n} is {n * 100} "
        f"dollars. A domestic wire transfer over that fee limit is sent back to the branch that took it."
        for n in range(1, 25)
    )
    short = (
        ("Wire holds", "A domestic wire over the daily limit is held."),
        ("Wire recalls", "A domestic wire transfer is recalled through the branch."),
        ("Wire forms", "A domestic wire with a fee waiver needs a signed form."),
        ("Wire hours", "A domestic wire transfer is taken at the counter on weekdays."),
        ("Wire desks", "A domestic wire limit is raised at the payments desk."),
    )
    fake = FakeQuery({"wire": 5})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True, "chunkLimit": 8})
        long_page = {"title": "Wire corridors", "text": sections}
        long_id = data(await client.post(f"/v1/knowledge-bases/{kb_id}/pages", json=long_page), 201)["id"]
        for title, rule in short:
            page = {"title": title, "text": f"## {title}\n\n{rule}"}
            data(await client.post(f"/v1/knowledge-bases/{kb_id}/pages", json=page), 201)
        found = await query(client, kb_id, "domestic wire transfer fee limit")
    of_the_long_one = sum("Ledger note" in p for p in fake.pieces)
    documents = [p["itemId"] for p in found["passages"]]
    assert 0 < of_the_long_one <= 5, (
        f"the reranker scored {len(fake.pieces)} passages, {of_the_long_one} of them the long document's"
    )
    assert len(set(documents)) >= 4 and documents.count(long_id) <= 3, (
        f"{len(documents)} passages of {len(set(documents))} documents, {documents.count(long_id)} of the long one: "
        f"{[p['title'] for p in found['passages']]}"
    )
