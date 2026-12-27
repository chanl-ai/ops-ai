"""The keyword lane of the knowledge search (retrieval.py), on PostgreSQL full-text search. Another database has no
full-text index on the units yet (kb_0016), so there the lane is not ready and each result names it skipped."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from math import comb
from typing import Protocol, TypedDict

import sqlalchemy as sa
from sqlalchemy import RowMapping

from ops_store.store import Store

from .knowledge import ANSWERS, ROLE


class NarrowedScope(Protocol):
    """What the lanes read of one base's scope (retrieval.Scope)."""

    @property
    def collections(self) -> Sequence[str]: ...

    @property
    def source_ids(self) -> Sequence[str]: ...

    @property
    def tags_include(self) -> Sequence[str]: ...

    @property
    def tags_exclude(self) -> Sequence[str]: ...

    @property
    def include_untagged(self) -> bool: ...

    @property
    def match(self) -> str: ...

    @property
    def conditions(self) -> Sequence[tuple[str, str, str]]: ...

    @property
    def use_outdated(self) -> bool: ...

    def narrows(self) -> bool: ...


class Narrowing(Protocol):
    """What the lanes read of a search (retrieval.Search): each base's scope and what the request narrows to. A
    protocol, so the store never imports the retrieval layer above it."""

    @property
    def scopes(self) -> Mapping[str, NarrowedScope]: ...

    @property
    def collection(self) -> str | None: ...

    @property
    def source_ids(self) -> Sequence[str]: ...

    @property
    def item_ids(self) -> Sequence[str]: ...

    @property
    def tags(self) -> Sequence[str]: ...

    @property
    def verified_only(self) -> bool: ...

    @property
    def match(self) -> str: ...

    @property
    def conditions(self) -> Sequence[tuple[str, str, str]]: ...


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


# A verification that has not expired: a verified document past its review date no longer counts.
CURRENTLY_VERIFIED = "({i}.verified AND ({i}.review_by IS NULL OR {i}.review_by >= CURRENT_DATE))"


def least_share(total: int) -> float:
    """The share MIN_SHARED_TERMS of `total` terms comes to, under which the lane returns no unit."""
    return min(MIN_SHARED_TERMS, total) / min(total, TERM_CAP) if total else 0.0


def last_copy_sql(kb_ids: list[str], how: Narrowing | None) -> str:
    """The SQL each lane adds so that a text answers once per base: of the documents with one `content_digest` that a
    base reads within its scope, only the last one processed answers (`knowledge.copy_order`). Decided at each search,
    so a copy that stays answers as soon as the other is gone. It filters a lane's hits, ranked and aliased `h` with
    their `kb_id`, `item_id`, `content_digest` and `settled_at`; its parameters are those of `scope_sql` for the same
    search."""
    within, _ = scope_sql(kb_ids, how, "2")
    # A filter on the hits, kept one by `IS TRUE`: it is asked of every match the lane reads (all of the keyword
    # lane's, the meaning lane's nearest candidates). Joined into the search instead, the meaning lane reads every
    # vector and not its HNSW index.
    return f"""(NOT EXISTS (
        SELECT 1 FROM kb_items i2
        JOIN kb_base_sources l2 ON l2.tenant_id = i2.tenant_id AND l2.source_id = i2.source_id AND l2.kb_id = h.kb_id
        JOIN kb_sources s2 ON s2.tenant_id = i2.tenant_id AND s2.id = i2.source_id
        JOIN kb_chunks c2 ON c2.tenant_id = i2.tenant_id AND c2.item_id = i2.id AND c2.withdrawn_at IS NULL
        WHERE i2.tenant_id = :tenant AND i2.content_digest = h.content_digest AND {ANSWERS.format(i="i2")}
          AND (COALESCE(i2.processed_at, i2.created_at), i2.id) > (h.settled_at, h.item_id)
          AND {within})) IS TRUE"""  # noqa: S608


def scope_sql(kb_ids: list[str], how: Narrowing | None, n: str = "") -> tuple[str, dict[str, str]]:
    """The SQL each lane adds to keep a base's pieces within its own scope (`Search.scopes`) and to what the
    request narrows to, with its parameters. It reads the aliases both lanes use: `l` the base's link to a source, `s`
    the source, `i` the item and `c` the piece, each with the suffix `n`. Tags are the source's; metadata is the
    piece's, compared as text."""
    params: dict[str, str] = {}

    def bind(value: str) -> str:
        name = f"sc{len(params)}"
        params[name] = value
        return f":{name}"

    def listed(values: Sequence[str]) -> str:
        return ", ".join(bind(v) for v in values)

    tags, meta = f"CAST(s{n}.tags AS jsonb)", f"CAST(c{n}.metadata AS jsonb)"
    untagged = f"jsonb_array_length({tags}) = 0"

    def held(match: str, asked: Sequence[tuple[str, str, str]]) -> str:
        each = [_condition(f"({meta} ->> {bind(k)})", op, v, bind, listed) for k, op, v in asked]
        return "(" + (" OR " if match == "any" else " AND ").join(each) + ")"

    parts: list[str] = []
    for kb_id in kb_ids:
        sc = how.scopes.get(kb_id) if how is not None else None
        rule = [f"l{n}.kb_id = {bind(kb_id)}"]
        if sc is None or not sc.use_outdated:
            rule.append(f"i{n}.outdated_at IS NULL")
        if sc is not None and sc.narrows():
            if sc.collections:
                rule.append(f"s{n}.collection IN ({listed(sc.collections)})")
            if sc.source_ids:
                rule.append(f"i{n}.source_id IN ({listed(sc.source_ids)})")
            if sc.tags_exclude:
                rule.append(f"NOT jsonb_exists_any({tags}, CAST(ARRAY[{listed(sc.tags_exclude)}] AS text[]))")
            if sc.tags_include:
                given = f"jsonb_exists_any({tags}, CAST(ARRAY[{listed(sc.tags_include)}] AS text[]))"
                rule.append(f"({given} OR {untagged})" if sc.include_untagged else given)
            elif not sc.include_untagged:
                rule.append(f"NOT {untagged}")
            if sc.conditions:
                rule.append(held(sc.match, sc.conditions))
        parts.append("(" + " AND ".join(rule) + ")")
    clause = "(" + " OR ".join(parts) + ")" if parts else "TRUE"
    if how is not None and how.collection:
        clause += f" AND s{n}.collection = {bind(how.collection)}"
    if how is not None and how.source_ids:
        clause += f" AND i{n}.source_id IN ({listed(how.source_ids)})"
    if how is not None and how.item_ids:
        clause += f" AND i{n}.id IN ({listed(how.item_ids)})"
    if how is not None and how.tags:
        clause += f" AND jsonb_exists_any({tags}, CAST(ARRAY[{listed(how.tags)}] AS text[]))"
    if how is not None and how.conditions:
        clause += f" AND {held(how.match, how.conditions)}"
    if how is not None and how.verified_only:
        clause += f" AND {CURRENTLY_VERIFIED.format(i=f'i{n}')}"
    return clause, params


def _condition(field: str, op: str, value: str, bind: Callable[[str], str], listed: Callable[[list[str]], str]) -> str:
    """One metadata condition, exact and typed as text: a date compares as its ISO text."""
    if op == "exists":
        return f"{field} IS NOT NULL"
    if op == "is_not":
        return f"COALESCE({field}, '') <> {bind(value)}"
    if op == "one_of":
        values = [v.strip() for v in value.split(",") if v.strip()]
        return f"{field} IN ({listed(values)})" if values else "FALSE"
    if op in ("before", "after"):
        # By code point, as `retrieval._holds` orders text: a database's own collation ignores case and accents.
        return f'{field} COLLATE "C" {"<" if op == "before" else ">"} {bind(value)}'
    return f"{field} = {bind(value)}"


# What a hit carries: the piece, its document and the file of the version that answers. `q.terms` are already stems, as
# the units' words are, so each is cast to a query as it stands: to_tsquery would stem it again ("early" is `earli`,
# then `ear`) or split it at a hyphen, and match no unit. `shared` is the unit's distinct words less those left once the
# terms are taken out: one pass over the unit, whatever the question's length.
_COLUMNS = """\
        SELECT l.kb_id, c.id AS chunk_id, c.item_id, c.version, c.title, c.section, c.page,
               c.page_end, c.position, c.text,
               u.kind AS unit_kind, u.text AS unit_text, i.url, i.verified,
               CASE WHEN cv.file_id = '' THEN NULL WHEN i.status = 'indexed' THEN i.file_id ELSE cv.file_id END
                   AS file_id,
               (i.verified AND (i.review_by IS NULL OR i.review_by >= CURRENT_DATE)) AS boosted,
               (i.review_by IS NOT NULL AND i.review_by < CURRENT_DATE) AS review_overdue,
               i.content_digest, COALESCE(i.processed_at, i.created_at) AS settled_at,
               length(u.tsv) - length(ts_delete(u.tsv, q.terms)) AS shared,
               cardinality(q.terms) AS total, u.tsv
"""
# A hit's rank among those that share as many terms, worked out only for those that reach the floor.
_RANK = """ts_rank_cd(tsv, CAST(array_to_string(
            array(SELECT quote_literal(t) FROM q, unnest(q.terms) t), ' | ') AS tsquery)) AS rank"""
# The question's terms, quoted for a text query.
_TERMS = """
    SELECT DISTINCT quote_literal(term) FROM unnest(tsvector_to_array(to_tsvector('english', :question))) term
    ORDER BY 1
"""
# Every index unit that holds enough of the question's terms (`:holding`), of a live piece of a document that answers
# (`knowledge.ANSWERS`) in a source the knowledge base reads, scored against the question's lexemes. A piece is returned
# by its best unit (its own text, a child, a question). `OFFSET 0` keeps the count in this step: moved into the filter,
# the score and the order around it, PostgreSQL would run it again for each.
_HITS = """
    WITH q AS (
        SELECT array(SELECT DISTINCT unnest(tsvector_to_array(to_tsvector('english', :question)))) AS terms
    ),
    hits AS (
{columns}        FROM q, kb_units u
        JOIN kb_chunks c ON c.tenant_id = u.tenant_id AND c.id = u.chunk_id AND c.withdrawn_at IS NULL
        JOIN kb_items i ON i.tenant_id = c.tenant_id AND i.id = c.item_id AND {answers}
        LEFT JOIN kb_item_versions cv ON cv.tenant_id = i.tenant_id AND cv.item_id = i.id AND cv.status = 'current'
        JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id
        JOIN kb_sources s ON s.tenant_id = i.tenant_id AND s.id = i.source_id
        WHERE u.tenant_id = :tenant AND l.kb_id IN :kb_ids AND {scope}
          AND u.tsv @@ CAST(:holding AS tsquery)
        OFFSET 0
    )
    SELECT * FROM (
        SELECT hits.*, {rank}
        FROM hits
{filter}        ORDER BY shared DESC, rank DESC, chunk_id, unit_kind
    ) h
    WHERE {last_copy}
    ORDER BY shared DESC, rank DESC, chunk_id, unit_kind
    LIMIT :limit
    """.replace("{columns}", _COLUMNS).replace("{rank}", _RANK)
# The same search without its filters: also what is under the floor or repeats a document that answers in its place.
_EVERY = _HITS.replace("{filter}", "").replace("WHERE {last_copy}", "WHERE TRUE")
_SEARCH = _HITS.replace("{filter}", f"        WHERE {_REACHES}\n")
# Units read per piece asked for: a piece's own text, a child and a question can all match, and each piece is
# returned once.
OVERFETCH = 4


class PieceHit(TypedDict):
    """The columns both lanes read for a matching unit: its base, its piece and the item and file it comes from."""

    content_digest: str | None

    kb_id: str
    chunk_id: str
    item_id: str
    version: int
    title: str
    section: str
    page: int | None
    page_end: int | None
    # The piece's place in the document's reading order, as its pieces tab numbers it.
    position: int
    text: str
    unit_kind: str
    unit_text: str
    file_id: str | None
    url: str | None
    verified: bool
    # Verified and not past its review date: what ranks it higher.
    boosted: bool
    review_overdue: bool


class KeywordHit(PieceHit):
    """A unit the keyword lane matched: the terms it shares of the question's `total`, its rank, and `lane_score`, the
    share of the terms it holds."""

    shared: int
    total: int
    rank: float
    lane_score: float


def piece_of(r: RowMapping) -> PieceHit:
    """The piece columns of a result row."""
    return PieceHit(
        content_digest=r["content_digest"],
        kb_id=r["kb_id"],
        chunk_id=r["chunk_id"],
        item_id=r["item_id"],
        version=r["version"],
        title=r["title"],
        section=r["section"],
        page=r["page"],
        page_end=r["page_end"],
        position=r["position"],
        text=r["text"],
        unit_kind=r["unit_kind"],
        unit_text=r["unit_text"],
        file_id=r["file_id"],
        url=r["url"],
        verified=r["verified"],
        boosted=r["boosted"],
        review_overdue=r["review_overdue"],
    )


class KeywordLane(Store):
    """The keyword lane: units holding at least `threshold` of the question's terms, best first, each with its share as
    `lane_score`. As the tenant role, so the team policy keeps another team's chunks out of the search."""

    role = ROLE

    def ready(self) -> bool:
        """Whether this database searches the units' text: PostgreSQL alone carries their tsv column."""
        return self.engine.dialect.name == "postgresql"

    async def hits(
        self,
        tenant: str,
        kb_ids: list[str],
        question: str,
        *,
        threshold: float,
        limit: int,
        how: Narrowing | None = None,
        every: bool = False,
    ) -> list[KeywordHit]:
        """`every` also reads the units under the floor and the copies of a document that answers in their place, in
        the same bases, scope and teams."""
        if not kb_ids or not question.strip():
            return []
        scope, scoped = scope_sql(kb_ids, how)
        sql = (_EVERY if every else _SEARCH).replace("{answers}", ANSWERS.format(i="i")).replace("{scope}", scope)
        sql = sql.replace("{last_copy}", last_copy_sql(kb_ids, how))
        search = sa.text(sql).bindparams(sa.bindparam("kb_ids", expanding=True))
        params = {
            **scoped,
            "tenant": tenant,
            "kb_ids": kb_ids,
            "question": question,
            "limit": limit * OVERFETCH,
            "floor": threshold,
            "min_shared": MIN_SHARED_TERMS,
            "term_cap": TERM_CAP,
        }
        async with self.tx() as c:
            terms = (await c.execute(sa.text(_TERMS), {"question": question})).scalars().all()
            # Counting a unit's terms is the slow part, so the units that cannot reach the floor are left out by the
            # text query, before any is counted.
            least = 1 if every else fewest_shared(len(terms), threshold)
            if not terms or least is None:
                return []
            rows = (await c.execute(search, {**params, "holding": holding(terms, least)})).mappings().all()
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
