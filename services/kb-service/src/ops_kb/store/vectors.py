"""The built-in vector store behind the VectorStore port (retrieval.py): vectors in the service's own database,
pgvector on PostgreSQL and the vector type on SQL Server.
Units without a vector of the environment's model and width are listed for embedding; a search compares the question's
vector with each unit's by cosine distance (ops_store.dialect) and returns each piece once by its nearest unit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, TypedDict

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_store.dialect import (
    db_after,
    db_now,
    lock_key,
    upsert,
    vector_distance,
    vector_index_read,
    vector_search_setup,
)
from ops_store.store import Store
from ops_store.team_scope import team_visible

from .deadlock import rerun_as_victim
from .knowledge import ROLE, hold_items, kb_chunks, kb_unit_claims, kb_unit_vectors, kb_units
from .scope import FOUND, UNITS, Narrowing, PieceHit, last_copy, one_team, passages, piece_of

# Units read per piece asked for, as the keyword lane reads them: a piece's text, children and questions can all be
# near, and each piece is returned once.
OVERFETCH = 4
# Nearest units read for each one returned, before the copies that do not answer are dropped: a text's copies are
# equally near. The HNSW index serves a plain nearest-first read with a limit, so the drop happens outside it.
COPY_OVERFETCH = 4
# Pieces `any_embedded` looks up before it reads the vectors.
FIRST_PIECES = 50
# Whether the vector table is there, NULL when it is not; a database without a line here has no vectors.
_HAS_TABLE = {
    "postgresql": "SELECT to_regclass('kb_unit_vectors')",
    "mssql": "SELECT OBJECT_ID('kb_unit_vectors')",
}


def _search(
    tenant: str,
    kb_ids: list[str],
    how: Narrowing,
    query: list[float],
    *,
    model: str,
    width: int,
    limit: int,
    copies: bool,
    exact: bool = False,
) -> sa.Select[*tuple[Any, ...]]:
    v, u = kb_unit_vectors.alias("v"), UNITS
    units = v.join(u, sa.and_(u.c.tenant_id == v.c.tenant_id, u.c.id == v.c.unit_id, one_team(u, v)))
    # Ordered by its name: written out twice, SQL Server works the distance out twice for each unit.
    distance = vector_distance(v.c.embedding, query, width).label("distance")
    h = (
        passages(tenant, kb_ids, how, units)
        .add_columns(distance)
        # The width as a literal, like the distance's: it is the vector index's own condition.
        .where(
            v.c.tenant_id == tenant,
            v.c.model == model,
            v.c.width == sa.literal_column(str(int(width))),
            team_visible(v),
        )
        # The index serves the plain distance only, so an order by a sum reads every unit in scope.
        .order_by(distance + sa.literal_column("0") if exact else distance)
        .limit(limit * OVERFETCH * COPY_OVERFETCH)
        .subquery("h")
    )
    found = sa.select(h, (sa.literal_column("1", sa.Float()) - h.c.distance).label("similarity"))
    if not copies:
        found = found.where(last_copy(h, tenant, kb_ids, how))
    return found.order_by(h.c.distance, h.c.chunk_id).limit(limit * OVERFETCH)


def _embeds() -> sa.ColumnElement[bool]:
    """A document whose pieces are embedded, read or not by a search: a retired one keeps its vectors for a restore."""
    return FOUND.item.c.status.in_(("indexed", "reading", "failed"))


def _coverage(tenant: str, kb_ids: list[str], *, model: str, width: int) -> sa.Select[int, int]:
    """(units, units with a current vector) of the bases' live pieces."""
    link, _, i, c = FOUND
    u, v = UNITS, kb_unit_vectors.alias("v")
    current = (v.c.tenant_id == u.c.tenant_id, v.c.unit_id == u.c.id, v.c.model == model, v.c.width == width)
    return (
        sa.select(
            sa.func.count(sa.distinct(u.c.id)).label("total"), sa.func.count(sa.distinct(v.c.unit_id)).label("embedded")
        )
        .select_from(
            u.join(c, sa.and_(c.c.tenant_id == u.c.tenant_id, c.c.id == u.c.chunk_id, c.c.withdrawn_at.is_(None)))
            .join(i, sa.and_(i.c.tenant_id == c.c.tenant_id, i.c.id == c.c.item_id, _embeds()))
            .join(link, sa.and_(link.c.tenant_id == i.c.tenant_id, link.c.source_id == i.c.source_id))
            .outerjoin(v, sa.and_(*current, one_team(u, v), team_visible(v)))
        )
        .where(
            u.c.tenant_id == tenant,
            link.c.kb_id.in_(kb_ids),
            one_team(u, c, i, link),
            *(team_visible(t) for t in (u, c, i, link)),
        )
    )


def _any_embedded(tenant: str, kb_ids: list[str], *, model: str, width: int) -> sa.Select[bool]:
    """Whether `_coverage` would count a unit with a current vector. The first few pieces answer for a base that has
    them. When those have none, every vector of the model is read once against the bases' documents: looking up each
    piece of a large base takes far longer."""
    link, _, i, c = FOUND
    v = kb_unit_vectors.alias("v")
    linked = i.join(link, sa.and_(link.c.tenant_id == i.c.tenant_id, link.c.source_id == i.c.source_id))
    in_bases = (
        i.c.tenant_id == tenant,
        link.c.kb_id.in_(kb_ids),
        _embeds(),
        one_team(i, link),
        *(team_visible(t) for t in (i, link)),
    )
    live = (c.c.withdrawn_at.is_(None), team_visible(c))
    pieces = linked.join(c, sa.and_(c.c.tenant_id == i.c.tenant_id, c.c.item_id == i.c.id, one_team(i, c), *live))
    first = sa.select(c.c.id, c.c.team_id).select_from(pieces).where(*in_bases).limit(FIRST_PIECES).subquery("first")
    read = sa.select(i.c.id, i.c.team_id).select_from(linked).where(*in_bases).cte("documents")
    # Read once, before the vectors: planned into the query, it is looked up again for each vector.
    read = read.prefix_with("MATERIALIZED", dialect="postgresql")
    current = (v.c.tenant_id == tenant, v.c.model == model, v.c.width == width, team_visible(v))
    of_first = sa.select(sa.literal(1)).select_from(
        first.join(v, sa.and_(v.c.chunk_id == first.c.id, v.c.team_id == first.c.team_id, *current))
    )
    of_any = sa.select(sa.literal(1)).select_from(
        read.join(v, sa.and_(v.c.item_id == read.c.id, v.c.team_id == read.c.team_id, *current)).join(
            c, sa.and_(c.c.tenant_id == v.c.tenant_id, c.c.id == v.c.chunk_id, one_team(v, c), *live)
        )
    )
    return sa.select(sa.case((sa.or_(of_first.exists(), of_any.exists()), sa.true()), else_=sa.false()))


class PendingUnit(TypedDict):
    """An index unit waiting for a vector, with what its vector is made from."""

    id: str
    chunk_id: str
    item_id: str
    heading: str | None
    text: str


class UnitVector(TypedDict):
    """A unit's vector to store, with the piece and item the unit belongs to."""

    unit_id: str
    chunk_id: str
    item_id: str
    vector: list[float]


class VectorHit(PieceHit):
    """A unit the meaning lane matched, with its similarity to the question (1 is the same direction)."""

    similarity: float


class MeaningHit(VectorHit):
    """A vector hit above the bases' threshold, scored for the fusion by its similarity."""

    lane_score: float


def _claimed() -> sa.ColumnElement[bool]:
    """Whether a claim that has not run out holds the unit."""
    t = kb_unit_claims
    return sa.and_(t.c.tenant_id == kb_units.c.tenant_id, t.c.unit_id == kb_units.c.id, t.c.until > db_now())


class PgVectorStore(Store):
    role = ROLE

    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__(engine)
        self._ready: bool | None = None

    async def ready(self) -> bool:
        """Whether this database has the vector table (on PostgreSQL, pgvector installed when the chain ran). Asked
        inside a tenant's request or pass, on its transaction."""
        if self._ready is None:
            asked = _HAS_TABLE.get(self.engine.dialect.name)
            if asked is None:
                self._ready = False
            else:
                async with self.tx() as c:
                    found = await c.scalar(sa.text(asked))
                self._ready = found is not None
        return self._ready

    async def take(
        self, tenant: str, *, model: str, width: int, limit: int, owner: str, seconds: float
    ) -> list[PendingUnit]:
        """Units of live pieces with no vector of `model` at `width`, oldest piece first, claimed for `owner` for
        `seconds` by the database's clock. Units another owner's running claim holds are left out."""
        u, c, v = kb_units, kb_chunks, kb_unit_vectors
        current = sa.and_(v.c.tenant_id == u.c.tenant_id, v.c.unit_id == u.c.id, v.c.model == model, v.c.width == width)
        q = (
            sa.select(u.c.id, u.c.team_id, u.c.chunk_id, u.c.item_id, u.c.heading, u.c.text)
            .join(c, (c.c.tenant_id == u.c.tenant_id) & (c.c.id == u.c.chunk_id))
            .where(
                u.c.tenant_id == tenant,
                c.c.withdrawn_at.is_(None),
                ~sa.exists().where(current),
                ~sa.exists().where(_claimed()),
                team_visible(u),
                team_visible(c),
            )
            .order_by(u.c.chunk_id, u.c.position)
            .limit(limit)
        )
        t = kb_unit_claims
        async with self.tx() as conn:
            # One pass of the tenant claims at a time, so none waits on another's rows or reads them half written.
            await lock_key(conn, f"kb_unit_claims:{tenant}")
            found = (await conn.execute(q)).mappings().all()
            # Every claim that ran out goes, a found unit's own and those of units that went.
            await conn.execute(sa.delete(t).where(t.c.tenant_id == tenant, t.c.until <= db_now(), team_visible(t)))
            if not found:
                return []
            until = await conn.scalar(sa.select(db_after(seconds)))
            claims = [
                {"tenant_id": tenant, "team_id": r["team_id"], "unit_id": r["id"], "owner": owner, "until": until}
                for r in found
            ]
            await conn.execute(sa.insert(t), claims)
        return [
            PendingUnit(id=r["id"], chunk_id=r["chunk_id"], item_id=r["item_id"], heading=r["heading"], text=r["text"])
            for r in found
        ]

    async def give_back(self, tenant: str, *, owner: str) -> None:
        """Frees the units `owner` claimed and did not embed."""
        t = kb_unit_claims
        async with self.tx() as conn:
            await conn.execute(sa.delete(t).where(t.c.tenant_id == tenant, t.c.owner == owner, team_visible(t)))

    async def being_embedded(self, tenant: str) -> bool:
        """Whether a running claim holds a unit of the tenant; the claim of a unit that went does not count."""
        u = kb_units
        q = sa.select(u.c.id).where(u.c.tenant_id == tenant, sa.exists().where(_claimed()), team_visible(u)).limit(1)
        async with self.tx() as conn:
            return await conn.scalar(q) is not None

    async def pending_count(self, tenant: str, *, model: str, width: int) -> int:
        """How many units of live pieces have no vector of `model` at `width`."""
        u, c, v = kb_units, kb_chunks, kb_unit_vectors
        current = sa.and_(v.c.tenant_id == u.c.tenant_id, v.c.unit_id == u.c.id, v.c.model == model, v.c.width == width)
        q = (
            sa.select(sa.func.count())
            .select_from(u.join(c, (c.c.tenant_id == u.c.tenant_id) & (c.c.id == u.c.chunk_id)))
            .where(
                u.c.tenant_id == tenant,
                c.c.withdrawn_at.is_(None),
                ~sa.exists().where(current),
                team_visible(u),
                team_visible(c),
            )
        )
        async with self.tx() as conn:
            return int(await conn.scalar(q) or 0)

    async def put(self, tenant: str, rows: list[UnitVector], *, model: str, width: int) -> None:
        """Each unit's vector, replacing one of another model or width, and the end of the claim on it. One document
        in each transaction, so a pass never holds one document while it waits for another."""
        of: dict[str, list[UnitVector]] = {}
        for r in sorted(rows, key=lambda r: (r["item_id"], r["unit_id"])):
            of.setdefault(r["item_id"], []).append(r)
        for item_id, mine in of.items():
            await self._put_of(tenant, item_id, mine, model=model, width=width)

    @rerun_as_victim
    async def _put_of(self, tenant: str, item_id: str, rows: list[UnitVector], *, model: str, width: int) -> None:
        """`put` for one document, its row held before its units are read: a delete of the document waits for the
        vectors, and vectors that come after the delete find no unit and are not written."""
        v = kb_unit_vectors
        now = datetime.now(UTC)
        async with self.tx() as conn:
            await hold_items(conn, tenant, [item_id])
            ids = [str(r["unit_id"]) for r in rows]
            teams = {
                str(r[0]): str(r[1])
                for r in await conn.execute(
                    sa.select(kb_units.c.id, kb_units.c.team_id).where(
                        kb_units.c.tenant_id == tenant, kb_units.c.id.in_(ids), team_visible(kb_units)
                    )
                )
            }
            # An upsert: a pass that outlived its claim may store a unit another pass has stored since, and an insert
            # would hit the primary key. The last writer's vector stands.
            for r in rows:
                if str(r["unit_id"]) not in teams:
                    continue
                row = {
                    "tenant_id": tenant,
                    "team_id": teams[str(r["unit_id"])],
                    "unit_id": r["unit_id"],
                    "chunk_id": r["chunk_id"],
                    "item_id": r["item_id"],
                    "model": model,
                    "width": width,
                    "embedding": r["vector"],
                    "embedded_at": now,
                }
                await conn.execute(upsert(conn, v, row, keys=("tenant_id", "unit_id")))
            t = kb_unit_claims
            await conn.execute(sa.delete(t).where(t.c.tenant_id == tenant, t.c.unit_id.in_(ids), team_visible(t)))

    async def stored_model(self, tenant: str, *, width: int) -> str:
        """The model of one of the tenant's vectors at `width`, "" with none: what a process that has not heard from
        the embedding model yet lists and compares under. One row on the (tenant, unit) key, so no sort; during a
        re-embed it may name the old model, and the next reply names the new one."""
        v = kb_unit_vectors
        q = sa.select(v.c.model).where(v.c.tenant_id == tenant, v.c.width == width, team_visible(v)).limit(1)
        async with self.tx() as conn:
            return str(await conn.scalar(q) or "")

    async def coverage(self, tenant: str, kb_ids: list[str], *, model: str, width: int) -> tuple[int, int]:
        """(units with a current vector, units of live pieces) in the bases. It measures embedding, so it does not apply
        the answering rule: a retired document keeps its pieces and vectors for a restore and is counted."""
        async with self.tx() as conn:
            row = (await conn.execute(_coverage(tenant, kb_ids, model=model, width=width))).one()
        return row.embedded, row.total

    async def any_embedded(self, tenant: str, kb_ids: list[str], *, model: str, width: int) -> bool:
        """Whether `coverage` would count a unit with a current vector; a search asks before each question."""
        async with self.tx() as conn:
            return bool(await conn.scalar(_any_embedded(tenant, kb_ids, model=model, width=width)))

    async def nearest(
        self,
        tenant: str,
        kb_ids: list[str],
        query: list[float],
        *,
        model: str,
        width: int,
        limit: int,
        how: Narrowing,
        copies: bool = False,
    ) -> list[VectorHit]:
        """The units nearest the question's vector within each base's scope, with their piece and similarity (1 is the
        same direction). The scope is in the query, so the nearest units out of scope never take the places. `copies`
        keeps those of a document whose text another answers with, which a search leaves out. The index can end before
        it reaches a small base's units, so a search it leaves short is read again without it."""

        def search(*, exact: bool) -> sa.Select[*tuple[Any, ...]]:
            return _search(
                tenant, kb_ids, how, query, model=model, width=width, limit=limit, copies=copies, exact=exact
            )

        async with self.tx() as conn:
            for statement in vector_search_setup(conn.dialect.name):
                await conn.execute(sa.text(statement))
            rows = (await conn.execute(search(exact=False))).mappings().all()
            index_read = vector_index_read(conn.dialect.name, kb_unit_vectors.name, width)
            if len(rows) < limit * OVERFETCH and index_read and await conn.scalar(sa.text(index_read)):
                rows = (await conn.execute(search(exact=True))).mappings().all()
            return [VectorHit(**piece_of(r), similarity=r["similarity"]) for r in rows]
