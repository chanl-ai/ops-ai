"""HybridRetriever: the keyword and meaning lanes behind the Retriever port (retrieval.py), on the service's own
PostgreSQL. The meaning lane runs when this stack has an embedding model and the bases' units have vectors of it; when
it cannot, the result says why and the keyword lane answers alone."""

from __future__ import annotations

import asyncio

from .embedding import Embedder, EmbedFailed, current_model
from .retrieval import Found, Lane, Search, fuse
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
        ran: dict[str, list[KeywordHit] | list[MeaningHit]] = {}
        skipped: dict[str, str] = {}
        tokens = 0
        if not kb_ids or not question.strip():
            return Found([], list(asked), [], {})
        if "keyword" in how.lanes:
            if self.keyword.ready():
                ran["keyword"] = await self._keyword(tenant, kb_ids, question, how)
            else:
                skipped["keyword"] = "no_full_text"
        if "meaning" in how.lanes:
            why, hits, tokens = await self._meaning(tenant, kb_ids, question, how, deadline)
            if why:
                skipped["meaning"] = why
            else:
                ran["meaning"] = hits
        return Found(fuse(ran, how, kb_ids), list(asked), list(ran), skipped, tokens)

    async def _keyword(self, tenant: str, kb_ids: list[str], question: str, how: Search) -> list[KeywordHit]:
        groups = _passes("keyword", kb_ids, question, how)
        hits: list[KeywordHit] = []
        for (asked, floor), ids in groups.items():
            hits += await self.keyword.hits(tenant, ids, asked, threshold=floor, limit=how.limit, how=how)
        if len(groups) > 1:
            hits.sort(key=lambda h: (h["lane_score"], h["rank"]), reverse=True)
        return hits

    async def _meaning(
        self, tenant: str, kb_ids: list[str], question: str, how: Search, deadline: float | None
    ) -> tuple[str | None, list[MeaningHit], int]:
        """(why it did not run, the hits above the threshold, the question's embedding tokens)."""
        embedder = self.embedder
        if embedder is None:
            return "no_embedding_model", [], 0
        if not await self.vectors.ready():
            return "no_vector_store", [], 0
        # No call before the question's own: a process that has not heard from the model for this tenant yet compares
        # with the model of the tenant's stored vectors, so the reason a search gives does not depend on how long the
        # process has run, nor on which other account the process last embedded for.
        before = await current_model(self.vectors, embedder, tenant)
        embedded, _ = await self.vectors.coverage(tenant, kb_ids, model=before, width=embedder.width)
        if embedded == 0:
            refused = embedder.refused.get(tenant)
            return (f"embedding_unavailable: {refused}" if refused else "no_vectors"), [], 0
        groups = _passes("meaning", kb_ids, question, how)
        texts = list(dict.fromkeys(asked for asked, _ in groups))
        try:
            async with asyncio.timeout_at(deadline):
                vectors, tokens = await embedder.embed(texts, tenant=tenant)
        except EmbedFailed as e:
            return f"embedding_unavailable: {e.code}", [], 0
        except TimeoutError:
            return "embedding_unavailable: timeout", [], 0
        served = embedder.model_of_account(tenant)
        if served != before:
            # The alias now serves this tenant another model: its vectors of the old one are never compared with the
            # question.
            embedded, _ = await self.vectors.coverage(tenant, kb_ids, model=served, width=embedder.width)
            if embedded == 0:
                return "no_vectors", [], tokens
        vector_of = dict(zip(texts, vectors, strict=True))
        hits: list[MeaningHit] = []
        candidates = 0
        for (asked, floor), ids in groups.items():
            rows = await self.vectors.nearest(
                tenant, ids, vector_of[asked], model=served, width=embedder.width, limit=how.limit, how=how
            )
            candidates += len(rows)
            hits += [
                MeaningHit(**r, lane_score=float(r["similarity"])) for r in rows if float(r["similarity"]) >= floor
            ]
        if not candidates:
            # The index answered no candidate in these bases at all: the lane did not run in any useful sense.
            return "no_candidates", [], tokens
        if len(groups) > 1:
            hits.sort(key=lambda h: h["lane_score"], reverse=True)
        return None, hits, tokens


def _passes(lane: Lane, kb_ids: list[str], question: str, how: Search) -> dict[tuple[str, float], list[str]]:
    """The bases that run this lane, grouped by the question each is searched with and the floor it sets."""
    groups: dict[tuple[str, float], list[str]] = {}
    for kb_id in kb_ids:
        rule = how.rule(kb_id)
        if lane not in rule.lanes:
            continue
        floor = rule.threshold if lane == "keyword" else rule.meaning_threshold
        groups.setdefault((how.questions.get(kb_id, question), floor), []).append(kb_id)
    return groups


def lanes_for(mode: str) -> tuple[Lane, ...]:
    """A base's searchMode as lanes: keyword, meaning, or hybrid (both)."""
    if mode == "keyword":
        return ("keyword",)
    if mode == "meaning":
        return ("meaning",)
    return ("keyword", "meaning")
