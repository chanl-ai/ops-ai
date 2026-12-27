"""The keyword lane on the word table, on both databases, by failure mode: it returns a passage the access rules leave
out, or loses one they let through; a question finds, scores or declines otherwise than PostgreSQL's own search did; and
a base whose documents wait for their words looks as if it held no answer, or tells of a document the caller may not
read."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.retrieval import Scope, Search
from ops_kb.search import HybridRetriever
from ops_kb.store.fulltext import KeywordLane
from ops_kb.store.knowledge import kb_bases, kb_sources, kb_unit_words
from ops_kb.store.word_search import WordLane, _search
from ops_store import isolation
from ops_store.conformance import past_the_policies
from ops_store.team_scope import acting_as

from .test_list_routes import AT
from .test_search_access_rules import BROKEN, LATER, LEND, OPS, SOUND, TABLES, World, read

# pyright: reportPrivateUsage=false

WAITING = {"unit": {"word_language": None}}


async def test_a_word_search_keeps_to_the_access_rules(engine: AsyncEngine) -> None:
    ids = uuid4().hex[:8]
    async with past_the_policies(engine, *TABLES, kb_unit_words) as c:
        w = World(c, f"t1_{ids}", ids, "", heading="Rulebook")
        await w.fill()
        theirs = World(c, f"t2_{ids}", ids, "theirs: ", heading="Rulebook")
        await theirs.bases()
        for name in (*SOUND, *BROKEN, "here", "last"):
            await theirs.document(name, name.removeprefix("sound "), LATER)
        for how in (Search(scopes={w.kb: Scope()}), Search(scopes={w.kb: Scope(collections=("Rates",))})):
            for team in (OPS, LEND, None):
                for once in (False, True):
                    with acting_as(team):
                        q = _search(w.tenant, [w.kb], ["rulebook"], how, least=1, every=not once, limit=100)
                        found = [r["title"] for r in (await c.execute(q)).mappings()]
                    assert sorted(found) == sorted(await read(c, w, [w.kb], how, once=once, team=team)), (team, once)
        for table in (kb_bases, kb_sources):
            await c.execute(sa.delete(table).where(table.c.tenant_id.in_([w.tenant, theirs.tenant])))


@pytest.fixture
async def fees(engine: AsyncEngine, tenant: str) -> AsyncIterator[World]:
    """A base of four documents, committed, one that was replaced before it had its words, and one of the
    lending team's that waits for them."""
    async with past_the_policies(engine, *TABLES, kb_unit_words) as c:
        w = World(c, tenant, uuid4().hex[:8], "", heading="Fees")
        await w.bases()
        await w.document("wire", "Wire transfers cost 25 dollars in a branch.", AT)
        await w.document("early", "The early-repayment charge is waived for a mortgage in hardship.", AT)
        await w.document("codes", "Codes AC-90 and 4.10 are read at example.com/fees by O'Neil.", AT)
        await w.document("late", "Late mortgage payments.", AT)
        await w.document("replaced", "Wire.", AT, {"piece": {"withdrawn_at": LATER}, **WAITING})
        lend = {part: {"team_id": LEND} for part in ("link", "source", "item", "piece")}
        await w.document("theirs", "Mortgage.", AT, {**lend, "unit": {"team_id": LEND, **WAITING["unit"]}})
    yield w


async def test_a_question_finds_and_declines_what_it_did_on_postgresql(engine: AsyncEngine, fees: World) -> None:
    asked = {
        "How much does a wire transfer cost?": ["wire"],
        "early repayments of mortgages": ["early"],
        "is AC-90 a code": ["codes"],
        "fees at example.com/fees": ["codes"],
        "mortgage": ["early", "late"],
        "mortgage brokers selling travel insurance": [],
        "what is it": [],
        "the wires' costs": ["wire"],
        # Far more words than SQL Server takes parameters.
        " ".join(["wire transfers cost dollars", *(f"w{n}" for n in range(3000))]): ["wire"],
    }
    how, lane, old = Search(scopes={fees.kb: Scope()}), WordLane(engine), KeywordLane(engine)
    with isolation.scope(fees.tenant, OPS):
        for question, titles in asked.items():
            hits = await lane.hits(fees.tenant, [fees.kb], question, threshold=0.5, limit=5, how=how)
            assert [h["title"] for h in hits] == titles, question[:80]
            # A code and an address with a path are split otherwise there: the word table keeps the code whole and in
            # parts, and the address whole and by its host.
            if engine.dialect.name == "postgresql" and titles != ["codes"]:
                was = await old.hits(fees.tenant, [fees.kb], question, threshold=0.5, limit=5, how=how)
                scores = [{h["title"]: (h["shared"], h["total"], h["lane_score"]) for h in x} for x in (hits, was)]
                assert scores[0] == scores[1], question[:80]


async def test_a_base_waiting_for_its_words_says_so_to_whoever_may_read_them(engine: AsyncEngine, fees: World) -> None:
    retriever = HybridRetriever(engine)
    retriever.keyword = WordLane(engine)
    how = Search(lanes=("keyword",), scopes={fees.kb: Scope()})

    async def asks(team: str) -> tuple[list[str], dict[str, str]]:
        with isolation.scope(fees.tenant, team):
            found = await retriever.search(fees.tenant, [fees.kb], "wire transfer cost", how)
        return [p.title for p in found.passages], found.skipped

    assert await asks(OPS) == (["wire"], {})
    assert await asks(LEND) == ([], {"keyword": "words_not_ready"})
