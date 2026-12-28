"""The keyword lane of the knowledge search (retrieval.py), on PostgreSQL full-text search. SQL Server searches the word
table instead (word_search.py)."""

from __future__ import annotations

from collections.abc import Sequence
from math import comb
from typing import Any

import sqlalchemy as sa

from ops_store.store import Store

from .knowledge import ROLE
from .scope import UNITS, Narrowing, PieceHit, last_copy, passages, piece_of

# The bases' threshold is the least share of the question's terms a unit holds. At the default, half: "mortgage
# brokers selling travel insurance" shares two of five terms with a rate sheet and is not answered by it. With at least
# two terms in the question, a passage must also share two, so one common word ("mortgage") never carries a passage on
# its own. A long prompt (a workflow agent step with its instructions) is scored against a bounded term set, or the
# answering passage falls under the floor because the extra words drown it. A passage that shares more of a long
# question's terms than the bound holds them all for the score's purpose: the share never reads above 1.
MIN_SHARED_TERMS = 2
TERM_CAP = 6
# A unit's score in SQL, the same number `share` gives a returned row. The order is by the terms shared, so of two
# units at 1 the one holding more of a long question still comes first.
_SHARE = "LEAST(1.0, CAST(shared AS FLOAT) / LEAST(total, :term_cap))"
# A unit the lane returns: enough shared terms, and a score at the floor.
_REACHES = f"shared >= LEAST(:min_shared, total) AND {_SHARE} >= :floor"


def share(shared: int, total: int) -> float:
    """The keyword score: the share of the question's terms a unit holds, of at most TERM_CAP terms, from 0 to 1."""
    return min(1.0, float(shared) / float(min(total, TERM_CAP)))


# Combinations of terms one search names at most in `holding`; a longer question names fewer terms at a time.
MOST_COMBINATIONS = 500


def fewest_shared(total: int, floor: float) -> int | None:
    """The fewest of `total` terms a unit must hold for `_REACHES`; None when holding them all does not reach it."""
    least = range(min(MIN_SHARED_TERMS, total), total + 1)
    return next((n for n in least if n and share(n, total) >= floor), None)


def holding(terms: Sequence[str], least: int) -> str:
    """The text query of the units holding at least `least` of `terms`, each quoted for a tsquery. When that takes
    more than MOST_COMBINATIONS, one that also matches units holding fewer, never one that misses a unit: whoever holds
    `least` of the terms holds one fewer of them with any single term left out."""
    while least > 1 and comb(len(terms), least) > MOST_COMBINATIONS:
        terms, least = terms[:-1], least - 1
    if least == 1:
        return "(" + " | ".join(terms) + ")"
    starts = range(len(terms) - least + 1)
    return "(" + " | ".join(f"{terms[n]} & {holding(terms[n + 1 :], least - 1)}" for n in starts) + ")"


def least_share(total: int) -> float:
    """The share MIN_SHARED_TERMS of `total` terms comes to, under which the lane returns no unit."""
    return min(MIN_SHARED_TERMS, total) / min(total, TERM_CAP) if total else 0.0


# The question's terms, quoted for a text query.
_TERMS = """
    SELECT DISTINCT quote_literal(term) FROM unnest(tsvector_to_array(to_tsvector('english', :question))) term
    ORDER BY 1
"""


def _search(tenant: str, kb_ids: list[str], how: Narrowing, every: bool) -> sa.Select[*tuple[Any, ...]]:
    """Every index unit that holds enough of the question's terms (`:holding`), scored against the question's lexemes. A
    piece is returned by its best unit (its own text, a child, a question). `every` leaves the floor and the copies'
    filter out."""
    q = (
        sa.text("SELECT array(SELECT DISTINCT unnest(tsvector_to_array(to_tsvector('english', :question)))) AS terms")
        .columns(sa.column("terms"))
        .cte("q")
    )
    # `q.terms` are already stems, as the units' words are, so each is cast to a query as it stands: to_tsquery would
    # stem it again ("early" is `earli`, then `ear`) or split it at a hyphen, and match no unit. `shared` is the unit's
    # distinct words less those left once the terms are taken out: one pass over the unit, whatever the question's
    # length. `OFFSET 0` keeps the count in this step: moved into the filter, the score and the order around it,
    # PostgreSQL would run it again for each.
    hits = (
        passages(tenant, kb_ids, how, UNITS.join(q, sa.true()))
        .add_columns(
            sa.literal_column("length(u.tsv) - length(ts_delete(u.tsv, q.terms))", sa.Integer).label("shared"),
            sa.literal_column("cardinality(q.terms)", sa.Integer).label("total"),
            UNITS.c.tsv,
        )
        .where(sa.text("u.tsv @@ CAST(:holding AS tsquery)"))
        .offset(sa.literal_column("0"))
        .cte("hits")
    )
    # A hit's rank among those that share as many terms, worked out only for those that reach the floor.
    rank: sa.ColumnElement[float] = sa.literal_column(
        "ts_rank_cd(tsv, CAST(array_to_string(array(SELECT quote_literal(t) FROM q, unnest(q.terms) t), ' | ')"
        " AS tsquery))",
        sa.Float(),
    )
    ranked = sa.select(hits, rank.label("rank"))
    if not every:
        ranked = ranked.where(sa.text(_REACHES))
    best = ("shared DESC", "rank DESC", "chunk_id", "unit_kind")
    h = ranked.order_by(*map(sa.text, best)).subquery("h")
    found = sa.select(h) if every else sa.select(h).where(last_copy(h, tenant, kb_ids, how))
    return found.order_by(*map(sa.text, best)).limit(sa.bindparam("limit", type_=sa.Integer))


# Units read per piece asked for: a piece's own text, a child and a question can all match, and each piece is
# returned once.
OVERFETCH = 4


class KeywordHit(PieceHit):
    """A unit the keyword lane matched: the terms it shares of the question's `total`, its rank, and `lane_score`, the
    share of the terms it holds."""

    shared: int
    total: int
    rank: float
    lane_score: float


class KeywordLane(Store):
    """The keyword lane: units holding at least `threshold` of the question's terms, best first, each with its share as
    `lane_score`. As the tenant role, so the team policy keeps another team's chunks out of the search."""

    role = ROLE

    async def not_ready(self, tenant: str, kb_ids: list[str], how: Narrowing) -> dict[str, str]:
        """The bases the lane cannot answer for, each with why: PostgreSQL alone carries the units' tsv column."""
        return {} if self.engine.dialect.name == "postgresql" else dict.fromkeys(kb_ids, "no_full_text")

    async def hits(
        self,
        tenant: str,
        kb_ids: list[str],
        question: str,
        *,
        threshold: float,
        limit: int,
        how: Narrowing,
        every: bool = False,
    ) -> list[KeywordHit]:
        """`every` also reads the units under the floor and the copies of a document that answers in their place, in
        the same bases, scope and teams."""
        if not kb_ids or not question.strip():
            return []
        params = {
            "question": question,
            "limit": limit * OVERFETCH,
        }
        if not every:
            params |= {"floor": threshold, "min_shared": MIN_SHARED_TERMS, "term_cap": TERM_CAP}
        async with self.tx() as c:
            terms = (await c.execute(sa.text(_TERMS), {"question": question})).scalars().all()
            # Counting a unit's terms is the slow part, so the units that cannot reach the floor are left out by the
            # text query, before any is counted.
            least = 1 if every else fewest_shared(len(terms), threshold)
            if not terms or least is None:
                return []
            rows = (
                (await c.execute(_search(tenant, kb_ids, how, every), {**params, "holding": holding(terms, least)}))
                .mappings()
                .all()
            )
        return [
            KeywordHit(
                **piece_of(r),
                shared=r["shared"],
                total=r["total"],
                rank=r["rank"],
                lane_score=share(r["shared"], r["total"]),
            )
            for r in rows
        ]
