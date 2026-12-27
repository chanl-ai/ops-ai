"""The built-in vector store behind the VectorStore port (retrieval.py): pgvector in the service's own PostgreSQL.
Units without a vector of the environment's model and width are listed for embedding; a search compares the question's
vector with each unit's by cosine distance (ops_store.dialect) and returns each piece once by its nearest unit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TypedDict

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_store.dialect import (
    db_after,
    db_now,
    lock_key,
    upsert,
    vector_distance_sql,
    vector_search_setup,
    vector_text,
)
from ops_store.store import Store
from ops_store.team_scope import team_visible

from .fulltext import Narrowing, PieceHit, last_copy_sql, piece_of, scope_sql
from .knowledge import ANSWERS, ROLE, kb_chunks, kb_unit_claims, kb_unit_vectors, kb_units

# Units read per piece asked for, as the keyword lane reads them: a piece's text, children and questions can all be
# near, and each piece is returned once.
OVERFETCH = 4
# Nearest units read for each one returned, before the copies that do not answer are dropped: a text's copies are
# equally near. The HNSW index serves a plain nearest-first read with a limit, so the drop happens outside it.
COPY_OVERFETCH = 4
# Pieces `any_embedded` looks up before it reads the vectors.
FIRST_PIECES = 50


def _search_sql(width: int, scope: str = "TRUE", last_copy: str = "TRUE") -> sa.TextClause:
    # The width is written into the statement: the vector index holds one width only, and a plan PostgreSQL makes for
    # any value of a parameter cannot use it.
    distance = vector_distance_sql("postgresql", "v.embedding", "query", width)
    return sa.text(
        f"""
        SELECT h.*, 1 - h.distance AS similarity
        FROM (
        SELECT l.kb_id, c.id AS chunk_id, c.item_id, c.version, c.title, c.section, c.page,
               c.page_end, c.position, c.text,
               u.kind AS unit_kind, u.text AS unit_text, i.url, i.verified,
               CASE WHEN cv.file_id = '' THEN NULL WHEN i.status = 'indexed' THEN i.file_id ELSE cv.file_id END
                   AS file_id,
               (i.verified AND (i.review_by IS NULL OR i.review_by >= CURRENT_DATE)) AS boosted,
               (i.review_by IS NOT NULL AND i.review_by < CURRENT_DATE) AS review_overdue,
               i.content_digest, COALESCE(i.processed_at, i.created_at) AS settled_at,
               {distance} AS distance
        FROM kb_unit_vectors v
        JOIN kb_units u ON u.tenant_id = v.tenant_id AND u.id = v.unit_id
        JOIN kb_chunks c ON c.tenant_id = u.tenant_id AND c.id = u.chunk_id AND c.withdrawn_at IS NULL
        JOIN kb_items i ON i.tenant_id = c.tenant_id AND i.id = c.item_id AND {ANSWERS.format(i="i")}
        LEFT JOIN kb_item_versions cv ON cv.tenant_id = i.tenant_id AND cv.item_id = i.id AND cv.status = 'current'
        JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id
        JOIN kb_sources s ON s.tenant_id = i.tenant_id AND s.id = i.source_id
        WHERE v.tenant_id = :tenant AND l.kb_id IN :kb_ids AND v.model = :model AND v.width = {int(width)} AND {scope}
        ORDER BY {distance}
        LIMIT :candidates
        ) h
        WHERE {last_copy}
        ORDER BY h.distance, h.chunk_id
        LIMIT :limit
        """  # noqa: S608
    ).bindparams(sa.bindparam("kb_ids", expanding=True))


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
        """Whether this database has the vector table (pgvector installed when the chain ran). Asked inside a tenant's
        request or pass, on its transaction."""
        if self._ready is None:
            if self.engine.dialect.name != "postgresql":
                self._ready = False
            else:
                async with self.tx() as c:
                    found = await c.scalar(sa.text("SELECT to_regclass('kb_unit_vectors')"))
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
            if not found:
                return []
            until = await conn.scalar(sa.select(db_after(seconds)))
            ids = [r["id"] for r in found]
            await conn.execute(sa.delete(t).where(t.c.tenant_id == tenant, t.c.unit_id.in_(ids), team_visible(t)))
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
        """Whether a running claim holds a unit of the tenant."""
        t = kb_unit_claims
        q = sa.select(t.c.unit_id).where(t.c.tenant_id == tenant, t.c.until > db_now(), team_visible(t)).limit(1)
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
        """Each unit's vector, replacing one of another model or width, and the end of the claim on it."""
        if not rows:
            return
        v = kb_unit_vectors
        now = datetime.now(UTC)
        async with self.tx() as conn:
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
                    "embedding": vector_text(r["vector"]),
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
        q = sa.text(
            """
            SELECT count(DISTINCT u.id) AS total,
                   count(DISTINCT CASE WHEN v.model = :model AND v.width = :width THEN v.unit_id END) AS embedded
            FROM kb_units u
            JOIN kb_chunks c ON c.tenant_id = u.tenant_id AND c.id = u.chunk_id AND c.withdrawn_at IS NULL
            JOIN kb_items i ON i.tenant_id = c.tenant_id AND i.id = c.item_id
                 AND i.status IN ('indexed', 'reading', 'failed')
            JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id
            LEFT JOIN kb_unit_vectors v ON v.tenant_id = u.tenant_id AND v.unit_id = u.id
            WHERE u.tenant_id = :tenant AND l.kb_id IN :kb_ids
            """
        ).bindparams(sa.bindparam("kb_ids", expanding=True))
        params = {"tenant": tenant, "kb_ids": kb_ids, "model": model, "width": width}
        async with self.tx() as conn:
            row = (await conn.execute(q, params)).mappings().one()
        return int(row["embedded"] or 0), int(row["total"] or 0)

    async def any_embedded(self, tenant: str, kb_ids: list[str], *, model: str, width: int) -> bool:
        """Whether `coverage` would count a unit with a current vector. A search asks this before each question, so
        the first few pieces answer for a base that has them. When those have none, every vector of the model is read
        once against the bases' documents: looking up each piece of a large base takes far longer."""
        read = """
                FROM kb_items i
                JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id
                {pieces}
                WHERE i.tenant_id = :tenant AND l.kb_id IN :kb_ids AND i.status IN ('indexed', 'reading', 'failed')
        """
        pieces = "JOIN kb_chunks c ON c.tenant_id = i.tenant_id AND c.item_id = i.id AND c.withdrawn_at IS NULL"
        q = sa.text(
            f"""
            WITH read AS MATERIALIZED (SELECT i.id {read.format(pieces="")})
            SELECT EXISTS (
                SELECT 1
                FROM (SELECT c.id {read.format(pieces=pieces)} LIMIT :first) c
                JOIN kb_unit_vectors v ON v.tenant_id = :tenant AND v.chunk_id = c.id
                WHERE v.model = :model AND v.width = :width
            ) OR EXISTS (
                SELECT 1
                FROM read
                JOIN kb_unit_vectors v ON v.tenant_id = :tenant AND v.item_id = read.id
                JOIN kb_chunks c ON c.tenant_id = v.tenant_id AND c.id = v.chunk_id AND c.withdrawn_at IS NULL
                WHERE v.model = :model AND v.width = :width
            )
            """  # noqa: S608
        ).bindparams(sa.bindparam("kb_ids", expanding=True))
        params = {"tenant": tenant, "kb_ids": kb_ids, "model": model, "width": width, "first": FIRST_PIECES}
        async with self.tx() as conn:
            return bool(await conn.scalar(q, params))

    async def nearest(
        self,
        tenant: str,
        kb_ids: list[str],
        query: list[float],
        *,
        model: str,
        width: int,
        limit: int,
        how: Narrowing | None = None,
        copies: bool = False,
    ) -> list[VectorHit]:
        """The units nearest the question's vector within each base's scope, with their piece and similarity (1 is the
        same direction). The scope is in the query, so the nearest units out of scope never take the places. `copies`
        keeps those of a document whose text another answers with, which a search leaves out."""
        scope, scoped = scope_sql(kb_ids, how)
        last_copy = "TRUE" if copies else last_copy_sql(kb_ids, how)
        params = {
            **scoped,
            "tenant": tenant,
            "kb_ids": kb_ids,
            "query": vector_text(query),
            "model": model,
            "limit": limit * OVERFETCH,
            "candidates": limit * OVERFETCH * COPY_OVERFETCH,
        }
        async with self.tx() as conn:
            for statement in vector_search_setup(conn.dialect.name):
                await conn.execute(sa.text(statement))
            return [
                VectorHit(**piece_of(r), similarity=r["similarity"])
                for r in (await conn.execute(_search_sql(width, scope, last_copy), params)).mappings()
            ]
