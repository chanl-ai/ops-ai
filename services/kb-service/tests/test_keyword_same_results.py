"""The keyword lane's answer, by failure mode: a passage lost, gained, scored or ordered otherwise than by the statement
below, which read every passage sharing one word of the question and counted its words before it applied the floor."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Callable, Sequence
from itertools import product
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.retrieval import Scope, Search
from ops_kb.store.fulltext import KeywordLane
from ops_kb.store.knowledge import ROLE
from ops_kb.store.scope import Narrowing
from ops_store import isolation

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_search_filters import base, pushed

# The statement as it was, never edited with the lane's own: `{filter}` and `{last_copy}` are off when every match is
# asked for.
FROZEN = """
    WITH q AS (
        SELECT array(SELECT DISTINCT unnest(tsvector_to_array(to_tsvector('english', :question)))) AS terms
    ),
    hits AS (
        SELECT l.kb_id, c.id AS chunk_id, c.item_id, c.version, c.title, c.section, c.page,
               c.page_end, c.position, c.text,
               u.kind AS unit_kind, u.text AS unit_text, i.url, i.verified,
               CASE WHEN cv.file_id = '' THEN NULL WHEN i.status = 'indexed' THEN i.file_id ELSE cv.file_id END
                   AS file_id,
               (i.verified AND (i.review_by IS NULL OR i.review_by >= CURRENT_DATE)) AS boosted,
               (i.review_by IS NOT NULL AND i.review_by < CURRENT_DATE) AS review_overdue,
               i.content_digest, COALESCE(i.processed_at, i.created_at) AS settled_at,
               (SELECT count(*) FROM unnest(q.terms) t WHERE u.tsv @@ CAST(quote_literal(t) AS tsquery))
                   AS shared,
               cardinality(q.terms) AS total,
               ts_rank_cd(u.tsv, CAST(array_to_string(
                   array(SELECT quote_literal(t) FROM unnest(q.terms) t), ' | ') AS tsquery)) AS rank
        FROM q, kb_units u
        JOIN kb_chunks c ON c.tenant_id = u.tenant_id AND c.id = u.chunk_id AND c.withdrawn_at IS NULL
        JOIN kb_items i ON i.tenant_id = c.tenant_id AND i.id = c.item_id AND {answers}
        LEFT JOIN kb_item_versions cv ON cv.tenant_id = i.tenant_id AND cv.item_id = i.id AND cv.status = 'current'
        JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id
        JOIN kb_sources s ON s.tenant_id = i.tenant_id AND s.id = i.source_id
        WHERE u.tenant_id = :tenant AND l.kb_id IN :kb_ids AND {scope}
          AND cardinality(q.terms) > 0
          AND u.tsv @@ CAST(array_to_string(
              array(SELECT quote_literal(t) FROM unnest(q.terms) t), ' | ') AS tsquery)
    )
    SELECT * FROM (
        SELECT * FROM hits
{filter}        ORDER BY shared DESC, rank DESC, chunk_id, unit_kind
    ) h
    WHERE {last_copy}
    ORDER BY shared DESC, rank DESC, chunk_id, unit_kind
    LIMIT :limit
"""
REACHES = """WHERE shared >= LEAST(2, total)
              AND LEAST(1.0, CAST(shared AS FLOAT) / LEAST(total, 6)) >= :floor"""
FIELDS = (
    "content_digest", "kb_id", "chunk_id", "item_id", "version", "title", "section", "page", "page_end", "position",
    "text", "unit_kind", "unit_text", "file_id", "url", "verified", "boosted", "review_overdue", "shared", "total",
    "rank",
)  # fmt: skip

# The first are English words, some of which stem again to another word ("early" to `earli`, that to `ear`); the rest
# are read as they stand.
ENGLISH = [
    "early", "repayment", "charge", "loan", "branch", "deposit",
    "customer", "transfer", "statement", "interest", "account", "holiday",
]  # fmt: skip
WORDS = [*ENGLISH, *(f"w{n}" for n in range(len(ENGLISH), 600))]
ODD = "The o'neil branch-office form is at /etc/desk/rates.conf, example.com/it's or help@harborpine.example."
COPIED = "An early repayment charge on a loan is waived at the branch for a customer in hardship."


# The filters of that statement, as they were with it.
CURRENTLY_VERIFIED = "({i}.verified AND ({i}.review_by IS NULL OR {i}.review_by >= CURRENT_DATE))"
ANSWERS = (
    "{i}.status IN ('indexed', 'reading', 'failed') AND {i}.chunk_count > 0 AND {i}.retired_at IS NULL"
    " AND ({i}.duplicate_of IS NULL OR {i}.duplicate_of <> '')"
)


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


class Case(NamedTuple):
    question: str
    floor: float
    kb_ids: list[str]
    limit: int = 8
    how: Search | None = None
    every: bool = False


async def replaced(engine: AsyncEngine, tenant: str, case: Case) -> list[dict[str, Any]]:
    """The hits the statement above gives, as the lane returns them."""
    scope, scoped = scope_sql(case.kb_ids, case.how)
    sql = FROZEN.replace("{filter}", "" if case.every else REACHES)
    sql = sql.replace("{last_copy}", "TRUE" if case.every else last_copy_sql(case.kb_ids, case.how))
    sql = sql.replace("{answers}", ANSWERS.format(i="i")).replace("{scope}", scope)
    asked = {"tenant": tenant, "kb_ids": case.kb_ids, "question": case.question, "limit": case.limit * 4}
    asked |= scoped if case.every else {**scoped, "floor": case.floor}
    async with isolation.isolated_tx(engine, role=ROLE) as c:
        search = sa.text(sql).bindparams(sa.bindparam("kb_ids", expanding=True))
        rows = (await c.execute(search, asked)).mappings().all()
    return [{**{f: r[f] for f in FIELDS}, "lane_score": min(1.0, r["shared"] / min(r["total"], 6))} for r in rows]


@pytest.fixture
async def client(engine: AsyncEngine, tenant: str, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path)) as c:
        yield c


async def filled(client: httpx.AsyncClient, kb_ids: Sequence[str], name: str, texts: list[str]) -> str:
    """A source of the bases holding one page for each text; the source's id."""
    first = await pushed(client, list(kb_ids), f"{name} 0", texts[0])
    for n, text in enumerate(texts[1:], 1):
        body = {"name": f"{name} {n}", "title": f"{name} {n}", "text": text}
        put = data(await client.post(f"/v1/sources/{first['sourceId']}/items", json=body))
        assert put["item"]["status"] == "indexed", put
    return str(first["sourceId"])


async def test_the_keyword_lane_returns_what_the_statement_it_replaced_returned(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    one, other = await base(client, "Lending", {}), await base(client, "Cards", {})
    # One to eight of a question's words, from the first, to the last of the shorter questions, and to the last of the
    # longest as text sorts them (w99), so a floor has pages at it and one word under it. Each pair of pages differs
    # in a word no question asks, so their scores are equal.
    held = [WORDS[end - n : end] for n in range(1, 9) for end in (n, 10, 12, 20, 40, 100)]
    texts = [f"{' '.join(words)} page{n}x{pair}" for n, words in enumerate(held) for pair in range(2)]
    lending = await filled(client, [one], "Lending", texts)
    await filled(client, [other], "Cards", [*texts[:16], ODD])
    await filled(client, [one, other], "Shared", [COPIED, ODD])
    await filled(client, [one], "Copy", [COPIED])

    def first(n: int) -> str:
        return " ".join(WORDS[:n])

    floors, both = (0, 0.1, 0.34, 0.5, 0.67, 1.0), [one, other]
    # The limits of 40 and 100 read every page a question of up to 12 words matches, those of 8 and 2 cut them.
    cases = [Case(first(n), floor, [one], 40) for n, floor in product((1, 2, 3, 6, 7, 12, 20, 40), floors)]
    cases += [Case(first(n), 0.34, [one], limit) for n, limit in product((1, 2, 6, 12, 40), (2, 8))]
    # Far more words than a search can name every combination of; one case, since the replaced statement is slow here.
    cases.append(Case(first(600), 0.5, [one]))
    cases += [Case(first(n), floor, both, 100) for n, floor in product((3, 6, 12), (0.34, 0.67))]
    cases += [Case(first(n), floor, [other]) for n, floor in product((3, 6, 12), (0.34, 0.67))]
    cases += [Case(first(n), 0.5, both, 100, every=True) for n in (1, 6, 12)]
    cases += [Case(first(6), 0.5, [one], every=True)]
    narrowed = [Search(source_ids=(lending,)), Search(scopes={one: Scope(source_ids=(lending,))})]
    # Every base's limits are given to the lane, which reads no base without them.
    unlimited = {kb_id: Scope() for kb_id in both}
    cases += [Case(first(n), 0.5, [one], 40, how) for n, how in product((2, 6, 12), narrowed)]
    odd = [
        "early early repayment early loan",
        "what is the early repayment charge",
        "the branch-office form",
        "it's o'neil's form",
        r"C:\desk\rates 'form' \ early",
        "/etc/desk/rates.conf form",
        "example.com/it's form",
        "help@harborpine.example form",
    ]
    cases += [Case(question, floor, both) for question, floor in product(odd, (0, 0.5, 1.0))]
    nothing = ["the of and", "?! ... --", "' \\ '", " ", "nowhere", "nowhere nothing never"]
    cases += [Case(question, 0, both, every=every) for question, every in product(nothing, (False, True))]

    lane, counts = KeywordLane(engine), list[int]()
    with isolation.tenant_wide("test: the lane and the statement it replaced", tenant_id=tenant):
        for asked in cases:
            how = asked.how or Search()
            how = dataclasses.replace(how, scopes={**unlimited, **how.scopes})
            case = asked._replace(how=how)
            expected = await replaced(engine, tenant, case)
            hits = await lane.hits(
                tenant, case.kb_ids, case.question, threshold=case.floor, limit=case.limit, how=how,
                every=case.every,
            )  # fmt: skip
            named = case._replace(question=case.question[:80])
            # A page two bases read comes back once for each, and neither statement orders the two.
            order = [[{**r, "kb_id": ""} for r in rows] for rows in (hits, expected)]
            assert order[0] == order[1], named
            pairs = [sorted((r["chunk_id"], r["kb_id"]) for r in rows) for rows in (hits, expected)]
            assert pairs[0] == pairs[1], named
            counts.append(len(hits))
    cut = sum(count == case.limit * 4 for count, case in zip(counts, cases, strict=True))
    assert cut >= 5 and counts.count(0) >= len(nothing) and len(counts) - counts.count(0) >= 80, (cut, counts)
