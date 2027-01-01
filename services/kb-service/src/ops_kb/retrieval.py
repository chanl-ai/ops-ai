"""Finding passages for a question: the `Retriever` port, and `HybridRetriever`, the one search every caller uses
(grounding, the search_knowledge tool, the Playground and the query route).

Two lanes run and are fused. The keyword lane (store/fulltext.py) scores a unit by the share of the question's terms it
holds; the meaning lane (store/vectors.py) by the cosine similarity of the question's vector to the unit's. Each lane
drops what falls below the bases' threshold, so a question nothing answers gets no passage rather than a weak one. A
search that reranks reads further down (POOL_FLOORS): a piece under its base's threshold is shown to the reranker and
returned only when that scores it RESCUE_SCORE or more. The rest are fused by reciprocal rank (k = 60), weighted toward
meaning by the bases' hybrid weight; a piece found by one lane only keeps that lane's part. A child, question or FAQ
unit returns the piece it points at, each piece once by its best unit, at most the base's `chunksPerDocument` from one
item: counted in the final order, so a search that reranks is fused with a wider cap (POOL_PER_ITEM) and its caller
applies the base's own to the ranked list (`kept`). Every result says which lanes were asked, which ran and why one did
not (no vectors yet, the embedding model down, no embedding model in this stack), and whether any of its passages
answers the question (`none_answers`)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol, TypedDict, cast

from pydantic import JsonValue

from ops_contracts.chat import StepUsage
from ops_contracts.knowledge_answer import LaneSkipped, cut_short

from .query_steps import RERANK_FLOOR, RerankTrace, RewriteTrace
from .store.fulltext import KeywordHit, least_share
from .store.vectors import MeaningHit

Lane = Literal["keyword", "meaning"]
LANES: tuple[Lane, ...] = ("keyword", "meaning")
# How far a document is trusted (trust.py).
TrustLevel = Literal["high", "normal", "low"]
# Reciprocal rank fusion's constant: rank 1 scores 1/61, so the top few of each lane stay close and neither lane's raw
# scale (a share of terms, a cosine) leaks into the order.
RRF_K = 60
# The reciprocal-rank score one rank at the top is worth.
RANK_STEP = 1 / ((RRF_K + 1) * (RRF_K + 2))
# The pieces one document may have in what a search returns unless its base's `chunksPerDocument` says otherwise. Chosen
# from 83 questions over 72 documents, 16 of them long, keyword lane, 8 passages returned: the answer was among them for
# 69 at 2, 71 at 3, 72 at 4 and at 5, while a reply over the long ones fell from 5.4 documents at 2 to 4.6 at 3 and 4.3
# at 4.
PER_ITEM = 3
# How many passages a query names as left out, and how many of them for being under a floor.
LEFT_OUT = 10
NEAR_FLOOR = 3
# No count at all: everything that was read is ranked.
EVERY = 10**9
# Each lane's hits, best first.
Lanes = Mapping[str, Sequence[KeywordHit] | Sequence[MeaningHit]]
# At most this many pieces of one document in a pool fused for a reranker: enough that a long document's later match is
# scored, few enough that other documents' pieces are scored beside it and the list is not all one document's. It is
# also the most `chunksPerDocument` may be: a reranked search has no more pieces of a document to return.
POOL_PER_ITEM = 5
# The least lane score at which a passage answers the question; one between a lane's own floor and this is a weak match.
# Keyword, over the same questions: 81 of the 83 had a passage at 0.65, and none of 10 on another subject had one.
# Meaning: 0.45 kept 92% of the answering pieces and withheld 92% of the unanswerable questions
# (docs/services/kb-service/experiments/meaning-threshold.md).
ANSWER_FLOOR = 0.65
ANSWER_MEANING_FLOOR = 0.45
# How far under a base's own floors a reranked search reads. A short contact page holds the answer to "what is your
# address" at a similarity of 0.32, under any floor that keeps unrelated pieces out, and the reranker tells them apart.
POOL_FLOORS: Mapping[Lane, float] = {"keyword": 0.2, "meaning": 0.2}
# The rerank score that returns a piece from under its base's floors. Over 262 answers on websites and PDFs, 76 of the
# 97 such pieces that held the fact scored 6 or more, and 757 of the 827 that did not scored less.
RESCUE_SCORE = 6.0


@dataclass(frozen=True)
class Passage:
    kb_id: str
    item_id: str
    version: int
    title: str
    section: str
    page: int | None
    text: str
    snippet: str
    # The fused score the order follows (reciprocal ranks, weighted); 0 to about 1/61.
    score: float
    # The unit that matched: the piece's own text (`self`), a smaller child, or a question written for it.
    matched: str = "self"
    matched_text: str = ""
    # The file this version was built from (an upload, or the snapshot of a fetched page), which a citation opens, and
    # the item's address where it came from.
    file_id: str | None = None
    url: str | None = None
    # Each lane's own score for this piece: keyword, the share of the question's terms; meaning, cosine similarity.
    lanes: dict[str, float] = field(default_factory=dict[str, float])
    chunk_id: str = ""
    # A person marked the item checked (its Verify action).
    verified: bool = False
    boosted: bool = False
    review_overdue: bool = False
    # The reranker's score from 0 to 10 when a rerank ran (query_steps.py).
    reranked: float | None = None
    # The piece's place in the document's reading order (its pieces tab's index); None for a passage made elsewhere.
    position: int | None = None
    # The last page the text reaches, where the split kept it; `page` is the one it starts on.
    page_end: int | None = None
    # Its document's trust under its source's settings when the question was asked.
    trust: TrustLevel = "normal"


# Why a passage that matched is not among those returned: under its base's floor in each lane that found it, past its
# document's or the search's or its base's count, scored too low by the reranker, or the text of a better ranked one.
LeftReason = Literal["below_floor", "document_cap", "limit", "reranked_out", "same_text"]


@dataclass(frozen=True)
class LeftOut:
    passage: Passage
    reason: LeftReason
    # The floor the passage was under, for `below_floor`: that of the lane it came nearest in.
    floor: float | None = None


@dataclass(frozen=True)
class Scope:
    """Which of one base's pieces a search may return (its retrieval settings): empty lists allow everything. An
    excluded tag wins over an included one; `include_untagged` false drops documents whose source has no tag.
    `conditions` are (key, op, value) on each piece's metadata, all or any of them by `match`."""

    collections: tuple[str, ...] = ()
    source_ids: tuple[str, ...] = ()
    tags_include: tuple[str, ...] = ()
    tags_exclude: tuple[str, ...] = ()
    include_untagged: bool = True
    match: str = "all"
    conditions: tuple[tuple[str, str, str], ...] = ()
    # The base turned "Leave out outdated documents" off.
    use_outdated: bool = False

    def narrows(self) -> bool:
        return bool(
            self.collections
            or self.source_ids
            or self.tags_include
            or self.tags_exclude
            or not self.include_untagged
            or self.conditions
        )

    def reads(
        self,
        source_id: str,
        collection: str,
        tags: Sequence[str],
        pieces: Sequence[Mapping[str, JsonValue]],
        *,
        outdated: bool,
    ) -> bool:
        """Whether a search of the base may return a document, for the pages: the terms `scope.in_scope` puts in
        SQL. `pieces` is the metadata of each live piece, read only when the scope has conditions."""
        if outdated and not self.use_outdated:
            return False
        if self.collections and collection not in self.collections:
            return False
        if self.source_ids and source_id not in self.source_ids:
            return False
        if set(tags) & set(self.tags_exclude) or (not tags and not self.include_untagged):
            return False
        if tags and self.tags_include and not set(tags) & set(self.tags_include):
            return False
        if not self.conditions:
            return True
        quantifier = any if self.match == "any" else all
        return any(quantifier(_holds(piece.get(k), op, v) for k, op, v in self.conditions) for piece in pieces)


def _holds(value: JsonValue, op: str, wanted: str) -> bool:
    """One metadata condition on a piece's value, as `scope._condition` compares it: as text, absent as NULL."""
    text = value if isinstance(value, str) or value is None else json.dumps(value, ensure_ascii=False)
    if op == "is_not":
        return (text or "") != wanted
    if text is None:
        return False
    if op == "exists":
        return True
    if op == "one_of":
        return text in [v.strip() for v in wanted.split(",") if v.strip()]
    if op == "before":
        return text < wanted
    if op == "after":
        return text > wanted
    return text == wanted


@dataclass(frozen=True)
class BaseRule:
    """What one base asks of a search: its lanes, each lane's floor, its weight toward meaning, its piece limit, the
    most pieces of one document, the lane scores at which a passage answers and the lowest rerank score it returns."""

    lanes: tuple[Lane, ...]
    threshold: float
    meaning_threshold: float
    weight: float
    limit: int
    per_item: int = PER_ITEM
    answer_threshold: float = ANSWER_FLOOR
    answer_meaning_threshold: float = ANSWER_MEANING_FLOOR
    rerank_threshold: float = RERANK_FLOOR


@dataclass(frozen=True)
class Search:
    """What the bases ask for: the lanes, the threshold each lane's score must reach, the weight toward meaning in
    the fusion, and how many pieces return."""

    lanes: tuple[Lane, ...] = LANES
    # The keyword lane's floor: the share of the question's terms a unit holds.
    threshold: float = 0.5
    # The meaning lane's floor: cosine similarity of the question's vector to the unit's. 0.38 kept 96% of answerable
    # questions' answering pieces and withheld 92% of unanswerable ones on OpenAI's text-embedding-3 models at 1,536
    # (docs/services/kb-service/experiments/meaning-threshold.md); a base on another model sets its own.
    meaning_threshold: float = 0.38
    weight: float = 0.6
    limit: int = 8
    # Each base's own scope by its id, applied in both lanes; a lane refuses a base not named.
    scopes: dict[str, Scope] = field(default_factory=dict[str, Scope])
    # One collection for every base, on top of their own scopes (the Test sheet's filter).
    collection: str | None = None
    # The request's own sources, documents and source tags (any of them), for every base; empty allows everything.
    source_ids: tuple[str, ...] = ()
    item_ids: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    # The request's own metadata conditions for every base, all or any of them by `match`.
    match: str = "all"
    conditions: tuple[tuple[str, str, str], ...] = ()
    # The most pieces of one document from every base, in place of each base's own: a pool fused for a reranker takes
    # POOL_PER_ITEM, and the caller cuts the ranked list to each base's with `kept`.
    per_item: int | None = None
    # Only pieces of documents whose verification has not expired.
    verified_only: bool = False
    # Each base's own rules by its id; a base not named takes the values above.
    rules: dict[str, BaseRule] = field(default_factory=dict[str, BaseRule])
    # The rewritten question of each base that has one; the others are searched with the question as asked.
    questions: dict[str, str] = field(default_factory=dict[str, str])
    # False while a rerank still has to choose: the bases' limits then apply after it.
    capped: bool = True
    # The lanes read down to POOL_FLOORS instead of each base's own floors, which `passes` then judges.
    deep: bool = False
    # The floors the request itself set, which no search reads under.
    asked_floors: Mapping[Lane, float] = field(default_factory=dict[Lane, float])
    # Also find what matched and was left out (`Found.left`): the query route's, which costs one more keyword read.
    explain: bool = False

    def rule(self, kb_id: str) -> BaseRule:
        own = self.rules.get(kb_id)
        return own or BaseRule(self.lanes, self.threshold, self.meaning_threshold, self.weight, self.limit)

    def base_limit(self, kb_id: str) -> int:
        """The most pieces base `kb_id` gives to one search."""
        return self.rule(kb_id).limit

    def base_per_item(self, kb_id: str) -> int:
        """The most pieces of one of base `kb_id`'s documents in one search."""
        return self.rule(kb_id).per_item if self.per_item is None else self.per_item

    def answers(self, p: Passage) -> bool:
        """Whether a lane scored the passage at its base's answer floor or above; a lane that did not find it says
        nothing."""
        own = self.rule(p.kb_id)
        floors: dict[Lane, float] = {"keyword": own.answer_threshold, "meaning": own.answer_meaning_threshold}
        return any(lane in p.lanes and p.lanes[lane] >= floor for lane, floor in floors.items())

    def floor(self, kb_id: str, lane: Lane) -> float:
        """Base `kb_id`'s own floor in the lane."""
        own = self.rule(kb_id)
        return own.threshold if lane == "keyword" else own.meaning_threshold

    def reads_to(self, kb_id: str, lane: Lane) -> float:
        """The least score the lane returns for base `kb_id` in this search."""
        own = self.floor(kb_id, lane)
        return min(own, max(POOL_FLOORS[lane], self.asked_floors.get(lane, 0.0))) if self.deep else own

    def passes(self, p: Passage) -> bool:
        """Whether a lane scored the passage at its base's own floor or above, both to the three places it keeps."""
        return any(p.lanes[lane] >= round(self.floor(p.kb_id, lane), 3) for lane in LANES if lane in p.lanes)

    def under(self, p: Passage) -> float:
        """The floor a passage that does not pass came nearest to."""
        floors = {lane: self.floor(p.kb_id, lane) for lane in LANES if lane in p.lanes}
        return min((floor - p.lanes[lane], floor) for lane, floor in floors.items())[1]

    def pool(self, size: int) -> Search:
        """These settings fused for a reranker: `size` pieces, at most POOL_PER_ITEM of one document, read down to
        POOL_FLOORS, with the bases' own limits and floors left for the ranked list (`kept`, `passes`)."""
        return replace(self, limit=size, per_item=POOL_PER_ITEM, capped=False, deep=True)


class LanesOut(TypedDict):
    """Which lanes a search asked for, which ran, and why each other one did not."""

    asked: list[str]
    ran: list[str]
    skipped: list[LaneSkipped]


@dataclass(frozen=True)
class Found:
    passages: list[Passage]
    asked: list[str]
    ran: list[str]
    # Lane -> why it did not run: no_vectors, no_candidates, embedding_unavailable (with the model's code),
    # no_embedding_model, no_vector_store; the keyword lane's no_full_text (a database it cannot search)
    # and words_not_ready (a document's words are still being filled in). A lane that ran for some of the bases and
    # not for others is here and in `ran`.
    skipped: dict[str, str]
    # Input tokens the question's embedding cost, charged to kb-service's key at models-service.
    embedding_tokens: int = 0
    # The optional steps around the lanes (query_steps.py), as the answer shows them; None when not asked for.
    rewrite: RewriteTrace | None = None
    rerank: RerankTrace | None = None
    # What each of the two spent, None when it asked no model.
    rewrite_cost: StepUsage | None = None
    rerank_cost: StepUsage | None = None
    # None of the passages answers the question (`none_answers`), set once the search's last step has run.
    no_answer: bool = False
    # For a search that read under the bases' floors, what the floors alone let through: its result when no rerank runs.
    over: list[Passage] = field(default_factory=list[Passage])
    # What matched and is not among the passages, best first; only for a search that asked (`Search.explain`).
    left: tuple[LeftOut, ...] = ()

    def cut_short(self) -> bool:
        """Finding nothing does not yet show that the bases hold no answer (`ops_contracts.knowledge_answer`)."""
        return cut_short(self.skipped.values())

    def lanes_out(self) -> LanesOut:
        return {
            "asked": self.asked,
            "ran": self.ran,
            "skipped": [{"lane": k, "reason": v} for k, v in self.skipped.items()],
        }


class Retriever(Protocol):
    async def search(
        self, tenant: str, kb_ids: list[str], question: str, how: Search, *, deadline: float | None = None
    ) -> Found:
        """`deadline` (the event loop's clock) bounds the question's embedding; a lane past it is skipped."""
        ...


def snippet(text: str, width: int = 280) -> str:
    return text if len(text) <= width else text[: width - 1].rsplit(" ", 1)[0] + "…"


# A verified piece's fused score is lifted this much before the cut, so it never passes one scoring over 15% higher.
VERIFIED_BOOST = 1.15


def fuse(
    lanes: Mapping[str, Sequence[KeywordHit] | Sequence[MeaningHit]],
    how: Search,
    kb_ids: Sequence[str] = (),
    *,
    left: list[LeftOut] | None = None,
) -> list[Passage]:
    """Each lane's unit hits (best first, already above the threshold) to pieces, fused by weighted reciprocal rank.
    `left`, when given, takes each passage left out and why."""
    place = {kb_id: n for n, kb_id in enumerate(kb_ids)}
    # A piece two bases share is cited from the first of them in the call, and weighed as that base asks.
    cited: dict[str, str] = {}
    for rows in lanes.values():
        for row in rows:
            piece, kb_id = str(row["chunk_id"]), str(row["kb_id"])
            if piece not in cited or place.get(kb_id, 0) < place.get(cited[piece], 0):
                cited[piece] = kb_id

    def weight(piece: str, lane: str) -> float:
        rule = how.rule(cited[piece])
        # One lane for this piece's base: its order is the order, at its full weight.
        if len(lanes) == 1 or len(rule.lanes) == 1:
            return 1.0
        return rule.weight if lane == "meaning" else 1.0 - rule.weight

    best: dict[str, tuple[int, KeywordHit | MeaningHit]] = {}
    scores: dict[str, float] = {}
    lane_scores: dict[str, dict[str, float]] = {}
    for lane, rows in lanes.items():
        rank = 0
        seen: set[str] = set()
        for r in rows:
            piece = str(r["chunk_id"])
            if piece in seen:
                continue
            seen.add(piece)
            rank += 1
            scores[piece] = scores.get(piece, 0.0) + weight(piece, lane) / (RRF_K + rank)
            lane_scores.setdefault(piece, {})[lane] = round(float(r["lane_score"]), 3)
            # The unit named is the best one of the lane that ranked the piece highest.
            if piece not in best or rank < best[piece][0]:
                best[piece] = (rank, r)
    for piece, (_, r) in best.items():
        if r["boosted"]:
            scores[piece] *= VERIFIED_BOOST
    # Two scores closer than one rank step at the top (1/(k+1) - 1/(k+2)) are one position, and the lanes' own scores
    # order them; a bigger gap keeps the weighted order, so the hybrid weight still decides what it should.
    order = sorted(scores, key=lambda k: (int(scores[k] / RANK_STEP), sum(lane_scores[k].values())), reverse=True)
    # Each base answers a text once, and two bases may answer it from different documents: the best ranked one stays.
    speaks: dict[str, str] = {}
    out: list[Passage] = []
    repeats: list[LeftOut] = []
    for piece in order:
        r = best[piece][1]
        kb_id = cited[piece]
        found = passage_of(r, kb_id, score=scores[piece], lanes=lane_scores[piece])
        if (digest := r["content_digest"]) and speaks.setdefault(digest, r["item_id"]) != r["item_id"]:
            repeats.append(LeftOut(found, "same_text"))
            continue
        out.append(found)
    if left is not None:
        left.extend(repeats)
    return kept(out, how, left=left)


def within_floors(lanes: Lanes, how: Search) -> Lanes:
    """Each lane's hits at their base's own floor or above: what a search that read no further finds."""
    own: dict[str, list[KeywordHit | MeaningHit]] = {
        lane: [r for r in rows if r["lane_score"] >= how.floor(str(r["kb_id"]), cast(Lane, lane))]
        for lane, rows in lanes.items()
    }
    return cast(Lanes, own)


def passage_of(r: KeywordHit | MeaningHit, kb_id: str, *, score: float, lanes: dict[str, float]) -> Passage:
    return Passage(
        kb_id=kb_id,
        item_id=r["item_id"],
        version=r["version"],
        title=r["title"],
        section=r["section"],
        page=r["page"],
        page_end=r["page_end"],
        position=r["position"],
        text=r["text"],
        snippet=snippet(r["text"]),
        score=round(score, 5),
        matched=r["unit_kind"],
        matched_text=r["unit_text"],
        file_id=r["file_id"] or None,
        url=r["url"],
        lanes=lanes,
        chunk_id=str(r["chunk_id"]),
        verified=bool(r["verified"]),
        boosted=bool(r["boosted"]),
        review_overdue=bool(r["review_overdue"]),
    )


def beside(every: Lanes, ran: Lanes, returned: Sequence[Passage], how: Search, kb_ids: Sequence[str]) -> list[LeftOut]:
    """Why each piece of `every` that no lane returned (`ran`) is not in the search: a copy of a document that
    answers in its place, a match past the hits a lane reads, or one of the NEAR_FLOOR that came nearest a floor
    of their base. `every` holds each lane's hits read further, without its floor and with the copies."""
    read = {str(r["chunk_id"]) for rows in ran.values() for r in rows}
    speaks = {digest: r["item_id"] for rows in ran.values() for r in rows if (digest := r["content_digest"])}
    over: dict[str, list[KeywordHit | MeaningHit]] = {lane: [] for lane in every}
    copies: dict[str, KeywordHit | MeaningHit] = {}
    under: dict[str, KeywordHit | MeaningHit] = {}
    scores: dict[str, dict[str, float]] = {}
    gaps: dict[str, list[tuple[float, float]]] = {}
    for lane, rows in every.items():
        for r in rows:
            piece = str(r["chunk_id"])
            held = scores.setdefault(piece, {})
            held[lane] = max(held.get(lane, 0.0), round(float(r["lane_score"]), 3))
            floor = floor_of(r, how.rule(str(r["kb_id"])))
            if speaks.get(r["content_digest"] or "", r["item_id"]) != r["item_id"]:
                copies.setdefault(piece, r)
            elif float(r["lane_score"]) >= floor:
                over[lane].append(r)
            elif piece not in read:
                under.setdefault(piece, r)
                gaps.setdefault(piece, []).append((floor - float(r["lane_score"]), floor))
    left: list[LeftOut] = []
    # Every match over a floor in the fused order, so one past what a search reads keeps its place and score.
    ranked = fuse(cast(Lanes, over), replace(how, limit=EVERY, per_item=EVERY, capped=False), kb_ids, left=left)
    given = Counter(p.item_id for p in returned)
    for p in ranked:
        if p.chunk_id not in read:
            capped = given[p.item_id] >= how.base_per_item(p.kb_id)
            left.append(LeftOut(p, "document_cap" if capped else "limit"))
    twins = {(r["content_digest"], r["position"]): str(r["chunk_id"]) for rows in ran.values() for r in rows}
    fused = {p.chunk_id: p.score for p in ranked}
    for piece, r in copies.items():
        score = fused.get(twins.get((r["content_digest"], r["position"]), ""), 0.0)
        left.append(LeftOut(passage_of(r, str(r["kb_id"]), score=score, lanes=scores[piece]), "same_text"))
    matched = {p.chunk_id for p in ranked}
    near = sorted((*min(gaps[piece]), piece) for piece in under if piece not in matched)[:NEAR_FLOOR]
    for _, floor, piece in near:
        r = under[piece]
        passage = passage_of(r, str(r["kb_id"]), score=0.0, lanes=scores[piece])
        left.append(LeftOut(passage, "below_floor", floor))
    return left


def floor_of(r: KeywordHit | MeaningHit, rule: BaseRule) -> float:
    """The least score the hit's lane returns: for keyword, also the share its least number of shared terms comes to."""
    if "similarity" in r:
        return rule.meaning_threshold
    return max(rule.threshold, least_share(r["total"]))


def left_out(left: Sequence[LeftOut], returned: Sequence[Passage]) -> tuple[LeftOut, ...]:
    """The LEFT_OUT best of what was left out, each piece once and none that was returned: by the reranker's score where
    one ran, then the fused score; the NEAR_FLOOR best of those under a floor come last."""
    seen = {p.chunk_id for p in returned}
    once: list[LeftOut] = []
    for entry in left:
        if entry.passage.chunk_id not in seen:
            seen.add(entry.passage.chunk_id)
            once.append(entry)

    def rank(entry: LeftOut) -> tuple[bool, float, float]:
        judged = entry.passage.reranked
        return entry.reason != "below_floor", -1.0 if judged is None else judged, entry.passage.score

    ranked = sorted(once, key=rank, reverse=True)
    near = [entry for entry in ranked if entry.reason == "below_floor"][:NEAR_FLOOR]
    return tuple([*(entry for entry in ranked if entry.reason != "below_floor"), *near][:LEFT_OUT])


def kept(passages: Sequence[Passage], how: Search, *, left: list[LeftOut] | None = None) -> list[Passage]:
    """The first of `passages` in their order up to the search's limit, passing over a document's pieces past its base's
    `per_item` and, unless a rerank still has to choose (`capped`), a base's pieces past its own limit. `left`, when
    given, takes each one passed over and why."""
    held: dict[str, int] = {}
    given: dict[str, int] = {}
    out: list[Passage] = []

    def passed_over(p: Passage) -> LeftReason | None:
        if held.get(p.item_id, 0) >= how.base_per_item(p.kb_id):
            return "document_cap"
        if len(out) == how.limit or (how.capped and given.get(p.kb_id, 0) >= how.base_limit(p.kb_id)):
            return "limit"
        return None

    for p in passages:
        if len(out) == how.limit and left is None:
            break
        if (why := passed_over(p)) is not None:
            if left is not None:
                under = how.deep and not how.passes(p)
                left.append(LeftOut(p, "below_floor", how.under(p)) if under else LeftOut(p, why))
            continue
        held[p.item_id] = held.get(p.item_id, 0) + 1
        given[p.kb_id] = given.get(p.kb_id, 0) + 1
        out.append(p)
    return out


def none_answers(found: Found, how: Search) -> bool:
    """Whether none of the passages found answers the question. A passage answers when the reranker scored it its base's
    lowest rank score or more. The lanes decide (`Search.answers`) without a rerank, for a passage its reply left out,
    and for one scored lower: that one is returned only when it is longer than the reranker was shown, so its score
    says nothing of the rest."""
    judged = found.rerank is not None and found.rerank["ran"]

    def answers(p: Passage) -> bool:
        if judged and p.reranked is not None and p.reranked >= how.rule(p.kb_id).rerank_threshold:
            return True
        return how.answers(p)

    return not any(answers(p) for p in found.passages)
