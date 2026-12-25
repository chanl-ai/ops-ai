"""HybridRetriever: the keyword and meaning lanes behind the Retriever port (retrieval.py), on the service's own
PostgreSQL. The meaning lane runs when this stack has an embedding model and the bases' units have vectors of it; when
it cannot, the result says why and the keyword lane answers alone."""

from __future__ import annotations

import asyncio

from .embedding import Embedder, EmbedFailed, current_model
from .retrieval import LANES, Found, Lane, Search, fuse, merged
from .store import AsyncEngine
from .store.fulltext import KeywordHit, KeywordLane
from .store.vectors import MeaningHit, PgVectorStore


class HybridRetriever:
    def __init__(self, engine: AsyncEngine, embedder: Embedder | None = None) -> None:
        self.keyword = KeywordLane(engine)
        self.vectors = PgVectorStore(engine)
        self.embedder = embedder

    async def search(
        self, tenant: str, kb_ids: list[str], question: str, how: Search, *, deadline: float | None = None
    ) -> Found:
        asked = list(how.lanes)
        if not kb_ids or not question.strip():
            return Found([], list(asked), [], {})
        # Each base is searched by its own settings (`how.of`): its lanes, floors, weight, limit and scope.
        hits: dict[str, dict[str, list[KeywordHit] | list[MeaningHit]]] = {k: {} for k in kb_ids}
        skipped: dict[str, str] = {}
        tokens = 0
        if by_keyword := [k for k in kb_ids if "keyword" in how.of(k).lanes]:
            if self.keyword.ready():
                for k in by_keyword:
                    own = how.of(k)
                    hits[k]["keyword"] = await self.keyword.hits(
                        tenant, [k], question, threshold=own.threshold, limit=own.limit, how=own
                    )
            else:
                skipped["keyword"] = "no_full_text"
        if by_meaning := [k for k in kb_ids if "meaning" in how.of(k).lanes]:
            why, found, tokens = await self._meaning(tenant, by_meaning, question, how, deadline)
            if why:
                skipped["meaning"] = why
            else:
                for k in by_meaning:
                    hits[k]["meaning"] = found[k]
        ran = [lane for lane in LANES if any(lane in lanes for lanes in hits.values())]
        fused = [fuse(hits[k], how.of(k)) for k in kb_ids]
        return Found(fused[0] if len(fused) == 1 else merged(fused, how), list(asked), ran, skipped, tokens)

    async def _meaning(
        self, tenant: str, kb_ids: list[str], question: str, how: Search, deadline: float | None
    ) -> tuple[str | None, dict[str, list[MeaningHit]], int]:
        """(why it did not run, each base's hits above its own threshold, the question's embedding tokens). The
        question is embedded once for the bases together."""
        embedder = self.embedder
        if embedder is None:
            return "no_embedding_model", {}, 0
        if not await self.vectors.ready():
            return "no_vector_store", {}, 0
        # No call before the question's own: a process that has not heard from the model for this tenant yet compares
        # with the model of the tenant's stored vectors, so the reason a search gives does not depend on how long the
        # process has run, nor on which other account the process last embedded for.
        before = await current_model(self.vectors, embedder, tenant)
        embedded, _ = await self.vectors.coverage(tenant, kb_ids, model=before, width=embedder.width)
        if embedded == 0:
            refused = embedder.refused.get(tenant)
            return (f"embedding_unavailable: {refused}" if refused else "no_vectors"), {}, 0
        try:
            async with asyncio.timeout_at(deadline):
                [vector], tokens = await embedder.embed([question], tenant=tenant)
        except EmbedFailed as e:
            return f"embedding_unavailable: {e.code}", {}, 0
        except TimeoutError:
            return "embedding_unavailable: timeout", {}, 0
        served = embedder.model_of_account(tenant)
        if served != before:
            # The alias now serves this tenant another model: its vectors of the old one are never compared with the
            # question.
            embedded, _ = await self.vectors.coverage(tenant, kb_ids, model=served, width=embedder.width)
            if embedded == 0:
                return "no_vectors", {}, tokens
        hits: dict[str, list[MeaningHit]] = {}
        candidates = 0
        for k in kb_ids:
            own = how.of(k)
            rows = await self.vectors.nearest(
                tenant, [k], vector, model=served, width=embedder.width, limit=own.limit, how=own
            )
            candidates += len(rows)
            floor = own.meaning_threshold
            hits[k] = [
                MeaningHit(**r, lane_score=float(r["similarity"])) for r in rows if float(r["similarity"]) >= floor
            ]
        if not candidates:
            # The index answered no candidate in these bases at all: the lane did not run in any useful sense.
            return "no_candidates", {}, tokens
        return None, hits, tokens


def lanes_for(mode: str) -> tuple[Lane, ...]:
    """A base's searchMode as lanes: keyword, meaning, or hybrid (both)."""
    if mode == "keyword":
        return ("keyword",)
    if mode == "meaning":
        return ("meaning",)
    return ("keyword", "meaning")
