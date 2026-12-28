"""The keyword lane on the word table, on both databases, by failure mode: it returns a passage the access rules leave
out, or loses one they let through; a document the caller may not read changes the score or order of one they may; a
question finds, scores or declines otherwise than PostgreSQL's own search did; and a base whose documents wait for their
words looks as if it held no answer, keeps the other bases from answering, or tells of a document the caller may not
read."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb import app, search
from ops_kb.retrieval import Scope, Search
from ops_kb.search import HybridRetriever
from ops_kb.store.fulltext import KeywordHit, KeywordLane
from ops_kb.store.knowledge import kb_bases, kb_sources, kb_unit_words, kb_units
from ops_kb.store.word_search import WordLane, _search
from ops_store import isolation
from ops_store.team_scope import acting_as

from .conftest import _idle, kb_client, written
from .test_doc_trust import FEES, base_with
from .test_fix_list import MISS, ask, listed
from .test_list_routes import AT
from .test_search_access_rules import BROKEN, LATER, LEND, OPS, SOUND, TABLES, World, read, rules_alone

# pyright: reportPrivateUsage=false

WAITING = {"unit": {"word_language": None}}
THEIRS = {part: {"team_id": LEND} for part in ("link", "source", "item", "piece", "unit")}


async def test_a_word_search_keeps_to_the_access_rules(engine: AsyncEngine) -> None:
    ids = uuid4().hex[:8]
    async with rules_alone(engine, *TABLES, kb_unit_words) as c:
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
    lending team's that waits for them. The other base holds one that waits."""
    async with rules_alone(engine, *TABLES, kb_unit_words) as c:
        w = World(c, tenant, uuid4().hex[:8], "", heading="Fees")
        await w.bases()
        await w.document("wire", "Wire transfers cost 25 dollars in a branch.", AT)
        await w.document("early", "The early-repayment charge is waived for a mortgage in hardship.", AT)
        await w.document("codes", "Codes AC-90 and 4.10 are read at example.com/fees by O'Neil.", AT)
        await w.document("late", "Late mortgage payments.", AT)
        await w.document("replaced", "Wire.", AT, {"piece": {"withdrawn_at": LATER}, **WAITING})
        await w.document("theirs", "Mortgage.", AT, {**THEIRS, "unit": {"team_id": LEND, **WAITING["unit"]}})
        await w.document("waits", "Wire transfers wait.", AT, WAITING, kb=w.other_kb)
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


async def test_a_document_the_caller_may_not_read_changes_no_score_and_no_order(
    engine: AsyncEngine, fees: World
) -> None:
    lane, how = WordLane(engine), Search(scopes={fees.kb: Scope()})

    async def asked() -> list[list[KeywordHit]]:
        with isolation.scope(fees.tenant, OPS):
            return [
                await lane.hits(fees.tenant, [fees.kb], question, threshold=0.2, limit=5, how=how)
                for question in ("late mortgage payments", "wire transfer cost dollars", "waived mortgage charge")
            ]

    before = await asked()
    assert all(before), before
    async with rules_alone(engine, *TABLES, kb_unit_words) as c:
        w = World(c, fees.tenant, fees.ids, "", heading="Late mortgage payments, wire transfer cost")
        for n in range(3):
            await w.document(f"lending {n}", "A waived mortgage charge. Late payments cost dollars.", LATER, THEIRS)
        retired = {"item": {"retired_at": LATER}}
        await w.document("retired", "A waived mortgage charge. Late payments cost dollars.", LATER, retired)
    assert await asked() == before


async def test_a_word_filed_under_another_team_finds_nothing(engine: AsyncEngine, fees: World) -> None:
    """The key refuses such a row, so it is dropped here; the search names no team, as an agent's does."""
    async with rules_alone(engine, *TABLES, kb_unit_words) as c:
        await c.execute(sa.text("ALTER TABLE kb_unit_words DROP CONSTRAINT fk_kb_word_unit"))
        stray = {"tenant_id": fees.tenant, "unit_id": fees.id("u", "wire"), "in_heading": 0, "in_text": 1}
        await c.execute(sa.insert(kb_unit_words), [{**stray, "team_id": OPS, "word": "own"}])
        await c.execute(sa.insert(kb_unit_words), [{**stray, "team_id": LEND, "word": "stray"}])
        how, found = Search(scopes={fees.kb: Scope()}), dict[str, list[str]]()
        for word in ("own", "stray"):
            q = _search(fees.tenant, [fees.kb], [word], how, least=1, every=True, limit=5)
            found[word] = [r["title"] for r in (await c.execute(q)).mappings()]
        await c.rollback()
    assert found == {"own": ["wire"], "stray": []}


async def test_a_base_waiting_for_its_words_says_so_and_the_others_answer(engine: AsyncEngine, fees: World) -> None:
    retriever = HybridRetriever(engine)
    retriever.keyword = WordLane(engine)
    how = Search(lanes=("keyword",), scopes={fees.kb: Scope(), fees.other_kb: Scope()})

    async def asks(team: str, *kb_ids: str) -> tuple[list[str], list[str], dict[str, str]]:
        with isolation.scope(fees.tenant, team):
            found = await retriever.search(fees.tenant, [*kb_ids], "wire transfer cost", how)
        return [p.title for p in found.passages], found.ran, found.skipped

    waits = {"keyword": "words_not_ready"}
    assert await asks(OPS, fees.kb) == (["wire"], ["keyword"], {})
    assert await asks(OPS, fees.kb, fees.other_kb) == (["wire"], ["keyword"], waits)
    assert await asks(OPS, fees.other_kb) == ([], [], waits)
    # The document that waits in the first base is the lending team's, which alone is told of it.
    assert await asks(LEND, fees.kb) == ([], [], waits)


async def test_a_question_asked_while_words_are_filled_in_is_not_listed_as_unanswered(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "KeywordLane", WordLane)
    monkeypatch.setattr(app, "keep_filling", _idle)
    units = sa.update(kb_units).where(kb_units.c.tenant_id == tenant)
    async with kb_client(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        await written(engine, tenant, "test: words not filled in yet", units.values(word_language=None))
        await ask(james, kb_id, MISS)
        waiting = await listed(james, kb_id)
        await written(engine, tenant, "test: words filled in", units.values(word_language="english"))
        await ask(james, kb_id, MISS)
        ready = await listed(james, kb_id)
    assert (waiting, [row["count"] for row in ready]) == ([], [1])
