"""The keyword lane on the word table (kb_unit_words), the same statement on PostgreSQL and SQL Server. The question is
split as the units were (words.py), and a unit's score is the share of the question's words it holds, as in fulltext.py.
SQL Server searches with it; PostgreSQL searches its own text index until the two are measured against each other."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ops_store.dialect import one_of_texts
from ops_store.store import Store
from ops_store.team_scope import team_visible

from ..words import words
from .fulltext import OVERFETCH, KeywordHit, fewest_shared, share
from .knowledge import ROLE, kb_unit_words
from .scope import UNITS, Narrowing, last_copy, one_team, passages, piece_of, places, texts_of

# What a word counts toward the rank of units that share as many: as PostgreSQL weighs a heading and a text.
_HEADING, _TEXT = 1.0, 0.4


def _search(
    tenant: str, kb_ids: list[str], asked: list[str], how: Narrowing, *, least: int, every: bool, limit: int
) -> sa.Select[*tuple[Any, ...]]:
    """The units holding at least `least` of the words `asked`, each with how many. The words of a unit are counted by
    themselves; how many units hold a word is counted nowhere, so no result says that a word exists somewhere the
    caller may not read. The texts are read for the units returned and no others. `every` leaves the copies' filter
    out."""
    w = kb_unit_words.alias("w")
    # A word said ten times counts more than one said once, and never as much as two words.
    said = _HEADING * w.c.in_heading + _TEXT * w.c.in_text
    m = (
        sa.select(
            w.c.tenant_id,
            w.c.team_id,
            w.c.unit_id,
            sa.func.count().label("shared"),
            # Rounded, so the order in which a database adds the parts up never decides between two units.
            sa.cast(sa.func.sum(said / (said + 1.0)), sa.Numeric(18, 6)).label("rank"),
        )
        # The team is named here for speed: `passages` keeps to it as well, after every team's words were counted.
        .where(w.c.tenant_id == tenant, one_of_texts(w.c.word, asked), team_visible(w))
        .group_by(w.c.tenant_id, w.c.team_id, w.c.unit_id)
        .having(sa.func.count() >= least)
        .subquery("m")
    )
    u = UNITS
    # The foreign key keeps a word in its unit's team; compared again, so a search without an acting team does not
    # depend on the key alone.
    on = sa.and_(m.c.tenant_id == u.c.tenant_id, m.c.unit_id == u.c.id, one_team(u, m))
    h = places(tenant, kb_ids, how, u.join(m, on)).add_columns(m.c.shared, m.c.rank).subquery("h")
    found = sa.select(h) if every else sa.select(h).where(last_copy(h, tenant, kb_ids, how))
    best = found.order_by(*_best_first(h)).limit(limit).subquery("b")
    return texts_of(tenant, best).add_columns(best.c.shared, best.c.rank).order_by(*_best_first(best))


def _best_first(h: sa.FromClause) -> tuple[sa.ColumnElement[Any], ...]:
    return h.c.shared.desc(), h.c.rank.desc(), h.c.chunk_id, h.c.unit_kind, h.c.unit_id


class WordLane(Store):
    """The keyword lane over the word table. As the tenant role, so the team policy keeps another team's words out."""

    role = ROLE

    async def not_ready(self, tenant: str, kb_ids: list[str], how: Narrowing) -> dict[str, str]:
        """The bases the lane cannot answer for, each with why: a unit this search would read has no words yet. The
        reason names no document and no number, and a unit the caller may not read gives none."""
        if not kb_ids:
            return {}
        # Asked base by base, since each stops at the first unit it finds.
        waiting = [
            sa.select(sa.literal(kb_id, sa.String()).label("kb_id")).where(
                passages(tenant, [kb_id], how).where(UNITS.c.word_language.is_(None)).exists()
            )
            for kb_id in kb_ids
        ]
        async with self.tx() as c:
            return dict.fromkeys((await c.execute(sa.union_all(*waiting))).scalars(), "words_not_ready")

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
        """As `KeywordLane.hits`."""
        asked = sorted(words(question))
        least = 1 if every else fewest_shared(len(asked), threshold)
        if not kb_ids or not asked or least is None:
            return []
        q = _search(tenant, kb_ids, asked, how, least=least, every=every, limit=limit * OVERFETCH)
        async with self.tx() as c:
            rows = (await c.execute(q)).mappings().all()
        return [
            KeywordHit(
                **piece_of(r),
                shared=r["shared"],
                total=len(asked),
                rank=float(r["rank"]),
                lane_score=share(r["shared"], len(asked)),
            )
            for r in rows
        ]
