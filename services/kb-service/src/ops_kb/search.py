"""HybridRetriever: the keyword and meaning lanes behind the Retriever port (retrieval.py), on the service's own
database. The meaning lane runs when this stack has an embedding model and the bases' units have vectors of it; when
it cannot, the result says why and the keyword lane answers alone."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from .embedding import Embedder, EmbedFailed, current_model
from .retrieval import LEFT_OUT, Found, Lane, LeftOut, Search, beside, fuse, within_floors
from .store import AsyncEngine
from .store.fulltext import KeywordHit, KeywordLane
from .store.vectors import MeaningHit, PgVectorStore
from .store.word_search import WordLane


class HybridRetriever:
    def __init__(self, engine: AsyncEngine, embedder: Embedder | None = None) -> None:
        self.keyword = WordLane(engine) if engine.dialect.name == "mssql" else KeywordLane(engine)
        self.vectors = PgVectorStore(engine)
        self.embedder = embedder

    async def search(
        self, tenant: str, kb_ids: list[str], question: str, how: Search, *, deadline: float | None = None
    ) -> Found:
        asked = list(how.lanes)
        ran: dict[str, list[KeywordHit] | list[MeaningHit]] = {}
        skipped: dict[str, str] = {}
        every: dict[str, Sequence[KeywordHit] | Sequence[MeaningHit]] = {}
        tokens = 0
        if not kb_ids or not question.strip():
            return Found([], list(asked), [], {})
        if "keyword" in how.lanes:
            asks = [kb_id for kb_id in kb_ids if "keyword" in how.rule(kb_id).lanes]
            waiting = await self.keyword.not_ready(tenant, asks, how)
            # A base that waits is left out by itself: the lane is then both run, for the others, and skipped.
            ready = [kb_id for kb_id in kb_ids if kb_id not in waiting]
            if waiting:
                skipped["keyword"] = next(iter(waiting.values()))
            if len(waiting) < len(asks) or not asks:
                ran["keyword"] = await self._keyword(tenant, ready, question, how)
                if how.explain:
                    every["keyword"] = await self._keyword(tenant, ready, question, how, every=True)
        if "meaning" in how.lanes:
            passed: list[MeaningHit] = []
            why, hits, tokens = await self._meaning(tenant, kb_ids, question, how, deadline, passed=passed)
            if why:
                skipped["meaning"] = why
            else:
                ran["meaning"] = hits
                every["meaning"] = passed
        over = fuse(within_floors(ran, how), how, kb_ids) if how.deep else []
        if not how.explain:
            return Found(fuse(ran, how, kb_ids), list(asked), list(ran), skipped, tokens, over=over)
        left: list[LeftOut] = []
        passages = fuse(ran, how, kb_ids, left=left)
        left += beside(every, ran, passages, how, kb_ids)
        return Found(passages, list(asked), list(ran), skipped, tokens, over=over, left=tuple(left))

    async def _keyword(
        self, tenant: str, kb_ids: list[str], question: str, how: Search, *, every: bool = False
    ) -> list[KeywordHit]:
        groups = _passes("keyword", kb_ids, question, how)
        hits: list[KeywordHit] = []
        for (asked, _), ids in groups.items():
            hits += await self.keyword.hits(
                tenant,
                ids,
                asked,
                threshold=how.reads_to(ids[0], "keyword"),
                limit=_read_to(how, every),
                how=how,
                every=every,
            )
        if len(groups) > 1:
            hits.sort(key=lambda h: (h["lane_score"], h["rank"]), reverse=True)
        return hits

    async def _meaning(
        self,
        tenant: str,
        kb_ids: list[str],
        question: str,
        how: Search,
        deadline: float | None,
        *,
        passed: list[MeaningHit],
    ) -> tuple[str | None, list[MeaningHit], int]:
        """(why it did not run, the hits above the threshold, the question's embedding tokens). For a search that asks
        what was left out (`how.explain`), `passed` takes the nearest units read with the copies and without the
        floor."""
        embedder = self.embedder
        if embedder is None:
            return "no_embedding_model", [], 0
        if not await self.vectors.ready():
            return "no_vector_store", [], 0
        # No call before the question's own: a process that has not heard from the model for this tenant yet compares
        # with the model of the tenant's stored vectors, so the reason a search gives does not depend on how long the
        # process has run, nor on which other account the process last embedded for.
        before = await current_model(self.vectors, embedder, tenant)
        if not await self.vectors.any_embedded(tenant, kb_ids, model=before, width=embedder.width):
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
        # When the alias now serves this tenant another model, its vectors of the old one are never compared with the
        # question.
        if served != before and not await self.vectors.any_embedded(tenant, kb_ids, model=served, width=embedder.width):
            return "no_vectors", [], tokens
        vector_of = dict(zip(texts, vectors, strict=True))
        hits: list[MeaningHit] = []
        candidates = 0
        for (asked, _), ids in groups.items():
            floor = how.reads_to(ids[0], "meaning")
            rows = await self.vectors.nearest(
                tenant, ids, vector_of[asked], model=served, width=embedder.width, limit=how.limit, how=how
            )
            candidates += len(rows)
            hits += [
                MeaningHit(**r, lane_score=float(r["similarity"])) for r in rows if float(r["similarity"]) >= floor
            ]
            if how.explain:
                further = await self.vectors.nearest(
                    tenant, ids, vector_of[asked], model=served, width=embedder.width, limit=_read_to(how, True),
                    how=how, copies=True,
                )  # fmt: skip
                passed += [MeaningHit(**r, lane_score=float(r["similarity"])) for r in further]
        if not candidates:
            # The index answered no candidate in these bases at all: the lane did not run in any useful sense.
            return "no_candidates", [], tokens
        if len(groups) > 1:
            hits.sort(key=lambda h: h["lane_score"], reverse=True)
        return None, hits, tokens


def _read_to(how: Search, every: bool) -> int:
    """How many pieces a lane reads for: what the search returns, and what it names as left out when asked."""
    return how.limit + LEFT_OUT if every else how.limit


def _passes(lane: Lane, kb_ids: list[str], question: str, how: Search) -> dict[tuple[str, float], list[str]]:
    """The bases that run this lane, grouped by the question each is searched with and the floor it sets, so each floor
    has its own count of pieces read."""
    groups: dict[tuple[str, float], list[str]] = {}
    for kb_id in kb_ids:
        rule = how.rule(kb_id)
        if lane not in rule.lanes:
            continue
        floor = how.floor(kb_id, lane)
        groups.setdefault((how.questions.get(kb_id, question), floor), []).append(kb_id)
    return groups


def lanes_for(mode: str) -> tuple[Lane, ...]:
    """A base's searchMode as lanes: keyword, meaning, or hybrid (both)."""
    if mode == "keyword":
        return ("keyword",)
    if mode == "meaning":
        return ("meaning",)
    return ("keyword", "meaning")
