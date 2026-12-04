"""Embeddings through models-service and the one client every non-agent service calls it with. One test per way an
embedding call could go wrong: escape its key or alias kind, lose its spend, come back unreadable, or lose the code a
caller decides on."""

from __future__ import annotations

import asyncio
import math
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ops_service_kit.model_calls import IngestModel, ModelCallError, ModelCalls, Usage

from .conftest import ADMIN, LOCAL, PRICE, Models


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (math.hypot(*a) * math.hypot(*b))


async def test_an_embedding_alias_answers_vectors_at_the_width_asked_and_records_its_spend(models: Models) -> None:
    key_id, secret = await models.key(budget="5")
    calls = ModelCalls(models.client, secret)
    texts = ["How do I report a late home insurance claim?", "Early repayment charges on a personal loan"]
    done = await calls.embed(texts, alias="bank-embed", width=64, tenant="local", step="kb:test")
    assert [len(v) for v in done.vectors] == [64, 64]
    assert done.input_tokens == sum(len(t.split()) for t in texts)
    [row] = await models.calls(key_id)
    assert (row["outcome"], row["alias"], row["inputTokens"], row["outputTokens"]) == ("ok", "bank-embed", 16, 0)
    assert await models.spent(key_id) > 0


async def test_the_answer_names_the_model_serving_the_alias_so_a_new_version_reads_as_a_new_space(
    models: Models,
) -> None:
    """A caller keeping vectors keys them by the model that made them; an alias pointed at another model keeps its
    name, so an answer naming only the alias would let vectors of two models be compared."""
    _, secret = await models.key(budget="5")
    name = f"embed-{uuid4().hex[:6]}"
    # The scripted models carry no catalog price, so each version names its own; an unpriced one is refused.
    version = {"providerId": "prov_scripted", "clearedSensitivity": "internal", **PRICE}
    body = {"name": name, "kind": "embedding", "modelId": "embed-a", **version}
    assert (await models.client.post("/v1/models/aliases", json=body, headers=ADMIN)).status_code == 201
    calls = ModelCalls(models.client, secret)
    first = await calls.embed(["a loan"], alias=name, width=8, tenant="local", step="kb:test")
    again = {**version, "modelId": "embed-b"}
    added = await models.client.post(f"/v1/models/aliases/{name}/versions", json=again, headers=ADMIN)
    assert added.status_code == 201, added.text
    second = await calls.embed(["a loan"], alias=name, width=8, tenant="local", step="kb:test")
    assert (first.model, second.model) == ("scripted/embed-a", "scripted/embed-b")


async def test_a_chat_alias_is_refused_for_embeddings_and_an_embedding_alias_for_chat(models: Models) -> None:
    key_id, secret = await models.key(budget="5")
    with pytest.raises(ModelCallError) as refused:
        await ModelCalls(models.client, secret).embed(
            ["x y"], alias="bank-standard", width=None, tenant="local", step="s"
        )
    assert (refused.value.code, refused.value.status) == ("alias_kind_mismatch", 400)
    chat = await models.complete(secret, alias="bank-embed", **LOCAL)
    assert chat.status_code == 400 and chat.json()["error"]["code"] == "alias_kind_mismatch"
    assert [c["reason"] for c in await models.calls(key_id)] == ["alias_kind_mismatch", "alias_kind_mismatch"]


async def test_a_refusal_keeps_models_service_code_for_the_caller(models: Models) -> None:
    _, secret = await models.key(budget="0")
    with pytest.raises(ModelCallError) as refused:
        await ModelCalls(models.client, secret).embed(["a b"], alias="bank-embed", width=8, tenant="local", step="s")
    assert (refused.value.code, refused.value.status) == ("key_budget_exhausted", 429)


async def test_an_answer_with_too_few_vectors_is_an_error_not_a_short_list() -> None:
    def short(request: httpx.Request) -> httpx.Response:
        one = {"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}
        return httpx.Response(200, json={"object": "list", "model": "m", "data": [one], "usage": {"prompt_tokens": 2}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(short), base_url="http://models") as http:
        with pytest.raises(ModelCallError) as unread:
            await ModelCalls(http, "mk").embed(["a", "b"], alias="bank-embed", width=2, tenant="t", step="s")
    assert unread.value.code == "models_answer_unreadable"


async def test_scripted_embeddings_score_a_passage_that_answers_the_question_above_the_meaning_floor(
    models: Models,
) -> None:
    """Staging, CI and the local stack embed with the scripted model; a meaning search there finds a passage only if
    the question's vector is at least as close as a base's floor (0.3 to 0.5), and unrelated text must stay under it.
    The passage is a page-sized piece, as kb embeds it: one answering rule among sentences repeated on every page."""
    _, secret = await models.key(budget="5")
    question = "What is the conference lodging cap outside the United States?"
    answer = (
        "Section 30. Travel and expense policy\n\n30.3 Conference lodging. For an approved industry conference "
        "outside the United States the nightly lodging cap is 265 euros, including taxes, and a stay longer than five "
        "nights needs written approval from the Chief Financial Officer. "
        + "Employees keep itemised receipts for every claim and submit claims within thirty days of the trip. "
        * 3
    )
    unrelated = "Staff parking\n\nThe staff parking garage door code is 4471."
    done = await ModelCalls(models.client, secret).embed(
        [question, answer, unrelated], alias="bank-embed", width=None, tenant="local", step="kb:test"
    )
    q, a, u = done.vectors
    assert _cosine(q, a) >= 0.5
    assert _cosine(q, u) < 0.3


class Bridge(httpx.BaseTransport):
    """A blocking transport that hands each request to the async app on the test's own event loop, so the ingestion
    client, which runs in a worker thread, reaches the real models-service app."""

    def __init__(self, inner: httpx.AsyncBaseTransport, loop: asyncio.AbstractEventLoop) -> None:
        self.inner, self.loop = inner, loop

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def send() -> httpx.Response:
            body = await self.inner.handle_async_request(request)
            content = await body.aread()
            return httpx.Response(body.status_code, headers=body.headers, content=content)

        return asyncio.run_coroutine_threadsafe(send(), self.loop).result(timeout=30)


async def test_the_ingestion_client_answers_text_and_counts_its_calls_and_tokens(models: Models) -> None:
    key_id, secret = await models.key(budget="5")
    transport = httpx.ASGITransport(app=models.app)
    sync = httpx.Client(transport=Bridge(transport, asyncio.get_running_loop()), base_url="http://models")
    ingest = IngestModel(sync, secret, tenant="local", step="kb:questions")
    answer: Any = await asyncio.to_thread(
        ingest.complete, "Write three questions this passage answers.", alias="bank-standard", max_tokens=200
    )
    assert answer == "scripted reply from scripted-standard"
    assert (ingest.calls, ingest.input_tokens, ingest.output_tokens) == (1, 6, 4)
    [row] = await models.calls(key_id)
    assert (row["outcome"], row["stepId"]) == ("ok", "kb:questions")


async def test_a_structured_call_adds_its_tokens_to_the_callers_usage_and_is_logged_under_its_run(
    models: Models,
) -> None:
    key_id, secret = await models.key(budget="5")
    spent = Usage()
    calls = ModelCalls(models.client, secret, alias="bank-standard")
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    for step in ("extract", "extract:reask"):
        await calls.structured("Read the notice.", "Invoice INV-2207", schema, tenant="local", step=step, run="ext_1",
                               usage=spent)  # fmt: skip
    rows = await models.calls(key_id)
    assert {(r["runId"], r["stepId"]) for r in rows} == {("ext_1", "extract"), ("ext_1", "extract:reask")}
    tokens = (sum(r["inputTokens"] for r in rows), sum(r["outputTokens"] for r in rows))
    assert spent == Usage(2, *tokens, alias="bank-standard", reply=spent.reply) and tokens[0] > 0, (spent, tokens)


async def test_a_structured_answer_in_another_shape_is_a_named_error_not_a_crash() -> None:
    def odd(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(odd), base_url="http://models") as http:
        with pytest.raises(ModelCallError) as unread:
            await ModelCalls(http, "mk").structured("s", "u", {}, tenant="t", step="s")
    assert unread.value.code == "models_answer_unreadable"
