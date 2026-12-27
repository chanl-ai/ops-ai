"""Two processes embedding one team's new chunks, by failure mode: both pay for the same chunks; the chunks a stopped
process had taken are never embedded; and a sync ends while another process still holds the chunks it brought in."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb import embedding
from ops_kb.store.vectors import PgVectorStore
from ops_store import isolation

from .conftest import sync_run
from .test_meaning_search import Stack
from .test_meaning_search import stack as stack  # noqa: PLC0414 - the fixture
from .vectors_fake import ConceptEmbedder


class HeldEmbedder(ConceptEmbedder):
    """The embedding model as another process reaches it: its reply waits until the test lets it through."""

    def __init__(self) -> None:
        super().__init__()
        self.asked, self.reply = asyncio.Event(), asyncio.Event()

    async def embed(self, texts: list[str], *, tenant: str) -> tuple[list[list[float]], int]:
        self.asked.set()
        await self.reply.wait()
        return await super().embed(texts, tenant=tenant)


async def embed(engine: AsyncEngine, tenant: str, embedder: ConceptEmbedder) -> int:
    with isolation.tenant_wide("test: one process's embedding pass", tenant_id=tenant):
        return await embedding.embed_pending(PgVectorStore(engine), embedder, tenant)


async def waiting(engine: AsyncEngine, tenant: str) -> int:
    with isolation.tenant_wide("test: chunks with no vector", tenant_id=tenant):
        return await PgVectorStore(engine).pending_count(tenant, model="concept-embed", width=64)


async def not_embedded(stack: Stack) -> str:
    """A base whose document is in and has no vector yet; the source's id."""
    stack.embedder.down = "provider_unavailable"
    src, _ = await stack.base()
    stack.embedder.down = None
    return src["id"]


async def test_two_processes_share_the_waiting_chunks_and_pay_for_each_once(
    stack: Stack, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding, "BATCH", 2)
    await not_embedded(stack)
    chunks = await waiting(engine, tenant)
    assert chunks > 2, chunks
    first, second = HeldEmbedder(), ConceptEmbedder()
    held = asyncio.create_task(embed(engine, tenant, first))
    await asyncio.wait_for(first.asked.wait(), 10)
    await embed(engine, tenant, second)
    first.reply.set()
    await held
    assert (first.texts > 0, second.texts > 0) == (True, True), "one process did all the work"
    assert (first.texts + second.texts, await waiting(engine, tenant)) == (chunks, 0)


async def test_the_chunks_of_a_process_that_stopped_are_embedded_by_another(
    stack: Stack, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(embedding, "CLAIM_S", 1.0)
    await not_embedded(stack)
    chunks = await waiting(engine, tenant)
    stopped, other = HeldEmbedder(), ConceptEmbedder()
    held = asyncio.create_task(embed(engine, tenant, stopped))
    await asyncio.wait_for(stopped.asked.wait(), 10)
    assert await embed(engine, tenant, other) == 0, "taken while the first process still had them"
    await asyncio.sleep(1.2)
    assert await embed(engine, tenant, other) == chunks
    held.cancel()
    assert await waiting(engine, tenant) == 0


async def test_a_sync_ends_only_when_another_process_has_embedded_the_chunks_it_holds(
    stack: Stack, engine: AsyncEngine, tenant: str
) -> None:
    source = await not_embedded(stack)
    beat = HeldEmbedder()
    held = asyncio.create_task(embed(engine, tenant, beat))
    await asyncio.wait_for(beat.asked.wait(), 10)
    run = asyncio.create_task(sync_run(stack.client, source))
    await asyncio.sleep(1.0)
    assert not run.done(), "the sync ended with chunks no search by meaning can find"
    beat.reply.set()
    assert (await run)["status"] == "success"
    assert await waiting(engine, tenant) == 0
    await held
    assert stack.embedder.texts == 0, "the sync paid for chunks the other process had taken"
