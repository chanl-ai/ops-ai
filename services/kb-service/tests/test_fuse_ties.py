"""Fusing the two search lanes, by failure mode: two pieces whose reciprocal-rank scores differ in the fourth decimal
(the lanes swap their order) are ordered by that rounding error, so the piece holding more of the question's words
loses to one the meaning lane liked slightly better."""

from __future__ import annotations

from typing import Any

from ops_kb.retrieval import Search, fuse


def row(chunk: str, score: float) -> dict[str, Any]:
    return {
        "chunk_id": chunk, "lane_score": score, "item_id": f"itm_{chunk}", "kb_id": "kb_1", "version": 1,
        "title": chunk, "section": "", "page": None, "page_end": None, "position": 0,
        "text": f"text {chunk}", "unit_kind": "chunk", "unit_text": f"text {chunk}",
        "file_id": "", "url": None, "verified": False, "boosted": False,
        "review_overdue": False, "content_digest": None,
    }  # fmt: skip


def test_pieces_the_lanes_rank_alike_are_ordered_by_what_each_lane_scored_them() -> None:
    keyword = [row("holds_the_words", 1.33), row("glossary", 1.17)]
    meaning = [row("glossary", 0.709), row("holds_the_words", 0.684)]
    passages = fuse({"keyword": keyword, "meaning": meaning}, Search(limit=5))  # type: ignore[arg-type]
    assert [p.chunk_id for p in passages] == ["holds_the_words", "glossary"], [(p.chunk_id, p.score) for p in passages]


def test_pieces_a_full_rank_step_apart_keep_the_weighted_order_whatever_the_lanes_scored() -> None:
    fillers = [row(f"f{i}", 0.5) for i in range(5)]
    # `meaning_first` is the meaning lane's top piece and the keyword lane's seventh; `keyword_first` the reverse.
    # The meaning weight (0.6) puts meaning_first ahead by more than one rank step, though keyword_first's lane scores
    # are higher.
    keyword = [row("keyword_first", 1.9), *fillers, row("meaning_first", 0.6)]
    meaning = [row("meaning_first", 0.5), *[row(f"g{i}", 0.45) for i in range(5)], row("keyword_first", 0.45)]
    passages = fuse({"keyword": keyword, "meaning": meaning}, Search(limit=20))  # type: ignore[arg-type]
    order = [p.chunk_id for p in passages]
    assert order.index("meaning_first") < order.index("keyword_first"), order
