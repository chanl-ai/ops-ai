"""Meaning search for one account after another account's call: kb-service builds one embedder per process, and
models-service resolves the embedding alias per account, so two accounts can be served by different models. A search
for account A, made after account B's call, must still be a meaning search with A's own model; so must A's base page,
the beat that embeds what is pending, and a process that has heard from no model but B's."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.embedding import Backlog, ModelsEmbedder, embed_all
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_kb.store.vectors import PgVectorStore
from ops_service_kit.model_calls import ModelCalls

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_meaning_search import (
    PARAPHRASE,
    Stack,
    _with_vectors,  # pyright: ignore[reportPrivateUsage]
    sections,
)
from .vectors_fake import concept_vector

MODEL_A, MODEL_B = "scripted/embed-a", "scripted/embed-b"


class PerAccountModels:
    """models-service's embeddings route: the same alias name answers with the model of the calling account."""

    def __init__(self, serving: dict[str, str]) -> None:
        self.serving = serving
        self.callers: list[str] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        tenant = request.headers["x-tenant-id"]
        self.callers.append(tenant)
        body = json.loads(request.content)
        texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
        rows = [{"object": "embedding", "index": i, "embedding": concept_vector(t, 64)} for i, t in enumerate(texts)]
        usage = {"prompt_tokens": sum(len(t.split()) for t in texts)}
        # A beat reads every tenant of the database, so a test run beside other tests also reaches accounts of theirs.
        model = self.serving.get(tenant, "scripted/embed-other")
        return httpx.Response(200, json={"object": "list", "model": model, "data": rows, "usage": usage})


@dataclass
class Accounts:
    """Accounts A and B of one deployment, whose models-service serves them different models."""

    a: str
    b: str
    models: PerAccountModels
    http: httpx.AsyncClient
    engine: AsyncEngine
    tmp_path: Path

    @asynccontextmanager
    async def process(self) -> AsyncGenerator[tuple[ModelsEmbedder, Stack, Stack]]:
        """One kb-service process serving both accounts, with an embedder that has heard from no model yet. Opening it
        again is a restart: the vectors and files stay, what the embedder remembered does not."""
        embedder = ModelsEmbedder(ModelCalls(self.http, "kb-key"), "bank-embed", 64)
        files_a, files_b = KnowledgeFiles(self.tmp_path / "a"), KnowledgeFiles(self.tmp_path / "b")
        readings_a, readings_b = LocalReadings(files_a), LocalReadings(files_b)
        async with (
            kb_client(self.engine, self.a, files=files_a, readings=readings_a, embedder=embedder) as client_a,
            kb_client(self.engine, self.b, files=files_b, readings=readings_b, embedder=embedder) as client_b,
        ):
            stack_a = Stack(client_a, embedder, readings_a)  # pyright: ignore[reportArgumentType]
            stack_b = Stack(client_b, embedder, readings_b)  # pyright: ignore[reportArgumentType]
            yield embedder, stack_a, stack_b


@asynccontextmanager
async def accounts(engine: AsyncEngine, tmp_path: Path) -> AsyncGenerator[Accounts]:
    a, b = (f"t_{uuid4().hex[:10]}" for _ in range(2))
    await _with_vectors(engine, a)
    models = PerAccountModels({a: MODEL_A, b: MODEL_B})
    async with httpx.AsyncClient(transport=httpx.MockTransport(models.answer), base_url="http://models") as http:
        yield Accounts(a, b, models, http, engine, tmp_path)


async def test_account_a_still_searches_by_meaning_with_its_own_model_after_account_b_called(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    async with accounts(engine, tmp_path) as acc, acc.process() as (_, stack_a, stack_b):
        _, kb_a = await stack_a.base()
        alone = await stack_a.search(kb_a["id"], PARAPHRASE)
        assert alone["lanes"]["ran"] == ["keyword", "meaning"], alone["lanes"]  # control: A alone is fine
        await stack_b.base()  # the one call as account B: it syncs its own document and embeds it
        assert acc.models.callers[-1] == acc.b, acc.models.callers  # the models-service last answered B
        after = await stack_a.search(kb_a["id"], PARAPHRASE)
        assert after["lanes"]["ran"] == ["keyword", "meaning"], after["lanes"]
        assert sections(after)[:1] == ["Early repayment"], after


async def test_account_a_base_page_names_its_own_model_after_account_b_called(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    async with accounts(engine, tmp_path) as acc, acc.process() as (_, stack_a, stack_b):
        _, kb_a = await stack_a.base()
        _, kb_b = await stack_b.base()
        calls = len(acc.models.callers)
        page_a = data(await stack_a.client.get(f"/v1/knowledge-bases/{kb_a['id']}"))["embedding"]
        page_b = data(await stack_b.client.get(f"/v1/knowledge-bases/{kb_b['id']}"))["embedding"]
        assert (page_a["model"], page_b["model"]) == (MODEL_A, MODEL_B), (page_a, page_b)
        assert page_a["embedded"] == page_a["units"] > 0, page_a
        assert len(acc.models.callers) == calls, "a base's page is read with no model call"


async def test_a_beat_over_accounts_on_different_models_embeds_nothing_again_and_leaves_no_backlog(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    async with accounts(engine, tmp_path) as acc, acc.process() as (embedder, stack_a, stack_b):
        await stack_a.base()
        await stack_b.base()  # each sync embedded its own units under its own account's model
        calls, backlog = len(acc.models.callers), Backlog()
        await embed_all(KnowledgeStore(engine), PgVectorStore(engine), embedder, backlog)
        again = [t for t in acc.models.callers[calls:] if t in (acc.a, acc.b)]
        assert again == [], f"the beat embedded units that already have a vector of their account's model: {again}"
        assert backlog.pending == 0, "units of one account were counted as pending under the other account's model"


async def test_a_restarted_process_whose_first_reply_is_account_bs_still_searches_a_by_meaning(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    async with accounts(engine, tmp_path) as acc:
        async with acc.process() as (_, stack_a, stack_b):
            _, kb_a = await stack_a.base()
            _, kb_b = await stack_b.base()
        async with acc.process() as (_, stack_a, stack_b):
            calls = len(acc.models.callers)
            await stack_b.search(kb_b["id"], PARAPHRASE)  # the first reply this process hears is B's
            assert acc.models.callers[calls:] == [acc.b], acc.models.callers[calls:]
            found = await stack_a.search(kb_a["id"], PARAPHRASE)
            assert found["lanes"] == {"asked": ["keyword", "meaning"], "ran": ["keyword", "meaning"], "skipped": []}
            assert sections(found)[:1] == ["Early repayment"], found
            assert acc.models.callers[calls:] == [acc.b, acc.a], "one model call per search: the question's"
