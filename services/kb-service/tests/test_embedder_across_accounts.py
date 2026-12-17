"""Meaning search for one account after another account's call: kb-service builds one embedder per process, and
models-service resolves the embedding alias per account, so two accounts can be served by different models. A search
for account A, made after account B's call, must still be a meaning search with A's own model."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.embedding import ModelsEmbedder
from ops_kb.files import KnowledgeFiles
from ops_service_kit.model_calls import ModelCalls

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_meaning_search import (
    PARAPHRASE,
    Stack,
    _with_vectors,  # pyright: ignore[reportPrivateUsage]
    sections,
)
from .vectors_fake import concept_vector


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
        return httpx.Response(200, json={"object": "list", "model": self.serving[tenant], "data": rows, "usage": usage})


async def test_account_a_still_searches_by_meaning_with_its_own_model_after_account_b_called(
    engine: AsyncEngine, tmp_path: Path
) -> None:
    a, b = (f"t_{uuid4().hex[:10]}" for _ in range(2))
    await _with_vectors(engine, a)
    models = PerAccountModels({a: "scripted/embed-a", b: "scripted/embed-b"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(models.answer), base_url="http://models") as http:
        embedder = ModelsEmbedder(ModelCalls(http, "kb-key"), "bank-embed", 64)
        files_a, files_b = KnowledgeFiles(tmp_path / "a"), KnowledgeFiles(tmp_path / "b")
        readings_a, readings_b = LocalReadings(files_a), LocalReadings(files_b)
        async with (
            kb_client(engine, a, files=files_a, readings=readings_a, embedder=embedder) as client_a,
            kb_client(engine, b, files=files_b, readings=readings_b, embedder=embedder) as client_b,
        ):
            stack_a = Stack(client_a, embedder, readings_a)  # pyright: ignore[reportArgumentType]
            stack_b = Stack(client_b, embedder, readings_b)  # pyright: ignore[reportArgumentType]
            _, kb_a = await stack_a.base()
            alone = await stack_a.search(kb_a["id"], PARAPHRASE)
            assert alone["lanes"]["ran"] == ["keyword", "meaning"], alone["lanes"]  # control: A alone is fine
            await stack_b.base()  # the one call as account B: it syncs its own document and embeds it
            assert embedder.model == "scripted/embed-b", embedder.model  # the process now remembers B's model
            after = await stack_a.search(kb_a["id"], PARAPHRASE)
            assert after["lanes"]["ran"] == ["keyword", "meaning"], after["lanes"]
            assert sections(after)[:1] == ["Early repayment"], after
