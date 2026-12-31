"""Embedding index units with the environment's one embedding model (settings.embedding_alias at embedding_width),
through models-service with kb-service's own key (`kb:index` spends there), so the meaning lane can compare a question
with each unit.

Each vector records the model that served it, as models-service names it in each reply, not the alias: an admin can
point the alias at another model (Settings, Model aliases), and vectors of two models are not comparable. The alias
resolves per account, so two accounts of one process can be served by different models: the embedder keeps the model
of each account's own last reply, and the first search or pass after a move sees that account's stored vectors as stale
and the beat embeds every unit again under the new model, with no file read again. Until a reply has named the
account's model, its own stored vectors say which model it was: nothing calls the model just to ask.

After a sync or rebuild settles, its tenant's units without a vector of the current model are embedded at once; a
background beat embeds whatever is left (a model that was down, a model or width changed). Each batch is one request;
a refusal stops the pass and the beat tries again."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol
from uuid import uuid4

from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import ModelCallError, ModelCalls
from ops_store import background, isolation

from .store import KnowledgeStore
from .store.vectors import PgVectorStore, UnitVector

log = get_logger(__name__)

# Units per request: well inside models-service's 2,048 inputs, and small enough that one slow batch holds nothing up.
BATCH = 64
# Units one pass embeds for one tenant before giving the next tenant a turn.
PASS_LIMIT = 2_000
EMBED_STEP = "kb:index"
# Seconds a pass keeps the units of one batch from other passes: longer than the 120 s a call to models-service may
# take by default.
CLAIM_S = 150.0
# Seconds between two looks at whether another pass has stored the units it holds.
CLAIM_POLL_S = 0.25
FIND_PENDING = "background process: the knowledge embedder reads each tenant's units that have no vector yet"


class Embedder(Protocol):
    """The environment's embedding model: its width, which every stored vector records, and the model serving each
    account, which models-service names in that account's replies."""

    width: int
    # Each tenant's last refusal code (alias_not_found, budget_exceeded, ...), cleared when its next call answers: the
    # reason search and the base's page give while nothing is embedded, rather than that nothing is embedded yet.
    refused: dict[str, str]

    def model_of_account(self, tenant: str) -> str:
        """The model that served the tenant's last answered call; "" until one has. Read it through `current_model`,
        which falls back to the model of the tenant's stored vectors."""
        ...

    async def embed(self, texts: list[str], *, tenant: str) -> tuple[list[list[float]], int]:
        """One vector per text and the input tokens charged; raises EmbedFailed when the model cannot answer."""
        ...


class EmbedFailed(Exception):
    """The embedding model did not answer (down, out of budget, refused); `code` says which, for a lane's reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ModelsEmbedder:
    """The environment's alias through models-service. models-service resolves the alias for the calling account, so
    `served` holds, per tenant, the model that tenant's last reply said served it; until a call of its own has answered,
    a tenant has none, which no stored vector records."""

    calls: ModelCalls
    alias: str
    width: int
    served: dict[str, str] = field(default_factory=dict[str, str])
    refused: dict[str, str] = field(default_factory=dict[str, str])

    def model_of_account(self, tenant: str) -> str:
        return self.served.get(tenant, "")

    async def embed(self, texts: list[str], *, tenant: str) -> tuple[list[list[float]], int]:
        try:
            done = await self.calls.embed(texts, alias=self.alias, width=self.width, tenant=tenant, step=EMBED_STEP)
        except ModelCallError as e:
            self.refused[tenant] = e.code
            raise EmbedFailed(e.code, str(e)) from e
        self.refused.pop(tenant, None)
        self.served[tenant] = done.model
        return done.vectors, done.input_tokens


async def current_model(vectors: PgVectorStore, embedder: Embedder, tenant: str) -> str:
    """The model that last answered for this tenant, else the model of one of its stored vectors ("" with none)."""
    return embedder.model_of_account(tenant) or await vectors.stored_model(tenant, width=embedder.width)


def unit_text(heading: str | None, text: str) -> str:
    """What a unit's vector is made from: its heading path and its text, as the keyword lane weighs them."""
    return f"{heading}\n\n{text}" if heading else text


async def embed_pending(
    vectors: PgVectorStore, embedder: Embedder, tenant: str, *, limit: int = PASS_LIMIT, wait_s: float = 0.0
) -> int:
    """Embeds the tenant's units with no vector of the current model that no other pass is embedding, up to `limit`;
    the number embedded. With `wait_s`, it then waits up to that long for the units other passes hold, and embeds those
    they give back. Raises EmbedFailed when the model refuses, keeping what earlier batches stored."""
    if not await vectors.ready():
        return 0
    owner = uuid4().hex
    until = asyncio.get_running_loop().time() + wait_s
    done = 0
    while done < limit:
        try:
            stored = await _embed_batch(vectors, embedder, tenant, owner)
        except BaseException:
            await vectors.give_back(tenant, owner=owner)
            raise
        done += stored
        if stored:
            continue
        if asyncio.get_running_loop().time() >= until or not await vectors.being_embedded(tenant):
            break
        await asyncio.sleep(CLAIM_POLL_S)
    return done


async def _embed_batch(vectors: PgVectorStore, embedder: Embedder, tenant: str, owner: str) -> int:
    """Claims one batch of units, embeds and stores it; how many, 0 when every unit has a vector or is claimed."""
    model = await current_model(vectors, embedder, tenant)
    units = await vectors.take(tenant, model=model, width=embedder.width, limit=BATCH, owner=owner, seconds=CLAIM_S)
    if not units:
        return 0
    # A reply from another model than the one the units were listed for is stored under the model it names; the next
    # listing then holds every unit that model has not embedded.
    found, _ = await embedder.embed([unit_text(u["heading"], u["text"]) for u in units], tenant=tenant)
    rows = [
        UnitVector(unit_id=u["id"], chunk_id=u["chunk_id"], item_id=u["item_id"], vector=v)
        for u, v in zip(units, found, strict=True)
    ]
    await vectors.put(tenant, rows, model=embedder.model_of_account(tenant), width=embedder.width)
    return len(units)


class Backlog:
    """Units not yet embedded at the last beat, across tenants, for /health."""

    def __init__(self) -> None:
        self.pending: int | None = None
        self.last_error: str | None = None


async def embed_all(store: KnowledgeStore, vectors: PgVectorStore, embedder: Embedder, backlog: Backlog) -> int:
    """One beat: every tenant's pending units, tenant by tenant; the number embedded. A tenant the model refuses (its
    budget spent, the model down) is tried again at the next beat and holds no other tenant back."""
    total, left = 0, 0
    backlog.last_error = None
    for tenant in await store.tenants():
        with isolation.tenant_wide(FIND_PENDING, tenant_id=tenant):
            try:
                total += await embed_pending(vectors, embedder, tenant)
            except EmbedFailed as e:
                backlog.last_error = e.code
                log.warning("kb_embed_failed", tenant=tenant, code=e.code)
            if await vectors.ready():
                model = await current_model(vectors, embedder, tenant)
                left += await vectors.pending_count(tenant, model=model, width=embedder.width)
    backlog.pending = left
    return total


async def keep_embedding(
    store: KnowledgeStore, vectors: PgVectorStore, embedder: Embedder, backlog: Backlog, stop: asyncio.Event
) -> None:
    """Until `stop`; a failed beat shows in /health/background and is tried again at the next."""

    async def once() -> int:
        return await embed_all(store, vectors, embedder, backlog)

    await background.run("kb_embed", once, stop=stop, store=background.LOCAL)
