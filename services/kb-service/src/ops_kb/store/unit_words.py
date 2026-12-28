"""Filling in the words (kb_unit_words) of units stored without them."""

from __future__ import annotations

import sqlalchemy as sa

from ops_store.dialect import claim, in_one_trip
from ops_store.store import Store
from ops_store.team_scope import team_visible

from ..words import ENGLISH
from .deadlock import rerun_as_victim
from .knowledge import ROLE, UnitToSplit, kb_chunks, kb_unit_words, kb_units, write_words


def _unsplit(tenant: str) -> list[sa.ColumnElement[bool]]:
    """Units of live pieces with no words yet. A withdrawn piece is never searched again."""
    u, c = kb_units, kb_chunks
    live = sa.exists().where(
        c.c.tenant_id == u.c.tenant_id, c.c.id == u.c.chunk_id, c.c.withdrawn_at.is_(None), team_visible(c)
    )
    return [u.c.tenant_id == tenant, u.c.word_language.is_(None), live]


class UnitWordStore(Store):
    role = ROLE

    @rerun_as_victim
    async def fill(self, tenant: str, *, limit: int) -> int:
        """Splits up to `limit` units; how many, 0 when none is left that no other pass holds. A unit's words and its
        language are stored together, so a pass that ends early leaves it for the next one. Words a unit has from an
        earlier split go first."""
        u, w = kb_units, kb_unit_words
        q = sa.select(u.c.tenant_id, u.c.team_id, u.c.id, u.c.heading, u.c.text)
        q = q.where(*_unsplit(tenant), team_visible(u))
        async with self.tx() as c:
            taken = [UnitToSplit(*r) for r in await c.execute(claim(q.order_by(u.c.id).limit(limit), u))]
            if not taken:
                return 0
            old = sa.delete(w).where(w.c.tenant_id == tenant, w.c.unit_id == sa.bindparam("split_id"))
            await c.execute(in_one_trip(old), [{"split_id": x.id} for x in taken])
            await write_words(c, taken)
            split = sa.update(u).where(u.c.tenant_id == tenant, u.c.id == sa.bindparam("split_id"))
            split = in_one_trip(split.values(word_language=ENGLISH))
            await c.execute(split, [{"split_id": x.id} for x in taken])
            return len(taken)

    async def waiting(self, tenant: str) -> int:
        """How many units of live pieces have no words yet."""
        q = sa.select(sa.func.count()).select_from(kb_units).where(*_unsplit(tenant), team_visible(kb_units))
        async with self.tx() as c:
            return int(await c.scalar(q) or 0)
