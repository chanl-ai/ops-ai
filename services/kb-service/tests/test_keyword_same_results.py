"""The keyword lane's answer, by failure mode: a passage lost, gained, scored or ordered otherwise than by the statement
below, which read every passage sharing one word of the question and counted its words before it applied the floor."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from itertools import product
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.retrieval import Scope, Search
from ops_kb.store.fulltext import KeywordLane, last_copy_sql, scope_sql
from ops_kb.store.knowledge import ANSWERS, ROLE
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
        for case in cases:
            expected = await replaced(engine, tenant, case)
            hits = await lane.hits(
                tenant, case.kb_ids, case.question, threshold=case.floor, limit=case.limit, how=case.how,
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
