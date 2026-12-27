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
from .scope import UNITS, Narrowing, last_copy, one_team, passages, piece_of

# What a word counts toward the rank of units that share as many: as PostgreSQL weighs a heading and a text.
_HEADING, _TEXT = 1.0, 0.4


def _search(
    tenant: str, kb_ids: list[str], asked: list[str], how: Narrowing, *, least: int, every: bool, limit: int
) -> sa.Select[*tuple[Any, ...]]:
    """The units holding at least `least` of the words `asked`, each with how many. The words of a unit are counted by
    themselves; how many units hold a word is counted nowhere, so no result says that a word exists somewhere the
    caller may not read. `every` leaves the copies' filter out."""
    w = kb_unit_words.alias("w")
    # A word said ten times counts more than one said once, and never as much as two words.
    said = _HEADING * w.c.in_heading + _TEXT * w.c.in_text
    m = (
        sa.select(
            w.c.tenant_id,
            w.c.team_id,
            w.c.unit_id,
            sa.func.count().label("shared"),
            sa.func.sum(said / (said + 1.0)).label("rank"),
        )
        .where(w.c.tenant_id == tenant, one_of_texts(w.c.word, asked), team_visible(w))
        .group_by(w.c.tenant_id, w.c.team_id, w.c.unit_id)
        .having(sa.func.count() >= least)
        .subquery("m")
    )
    u = UNITS
    on = sa.and_(m.c.tenant_id == u.c.tenant_id, m.c.unit_id == u.c.id, one_team(u, m))
    h = passages(tenant, kb_ids, how, u.join(m, on)).add_columns(m.c.shared, m.c.rank).subquery("h")
    found = sa.select(h) if every else sa.select(h).where(last_copy(h, tenant, kb_ids, how))
    return found.order_by(h.c.shared.desc(), h.c.rank.desc(), h.c.chunk_id, h.c.unit_kind).limit(limit)


class WordLane(Store):
    """The keyword lane over the word table. As the tenant role, so the team policy keeps another team's words out."""

    role = ROLE

    async def not_ready(self, tenant: str, kb_ids: list[str], how: Narrowing) -> str | None:
        """Why the lane cannot answer for these bases: a unit this search would read has no words yet. The reason names
        no document and no number, and a unit the caller may not read gives none."""
        unsplit = passages(tenant, kb_ids, how).where(UNITS.c.word_language.is_(None)).subquery("h")
        one = sa.select(unsplit.c.chunk_id).limit(1)
        async with self.tx() as c:
            return None if (await c.execute(one)).first() is None else "words_not_ready"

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
