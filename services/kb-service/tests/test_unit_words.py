"""The words an index unit is found by (kb_unit_words), on both databases, by failure mode: a way of writing a document
leaves a unit without its words, or keeps those of a unit that went; PostgreSQL, which searches without them, writes
them unasked; units stored before the table are never split, split again at each pass, or keep the words of an earlier
split; a large delete stops another team's write; a word is filed under another team than its unit's, or read by one;
and two texts that differ are split into the same words, or two forms of one word into different ones."""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Sequence
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import ItemWrite, PieceWrite, VersionWrite, kb_chunks, kb_unit_words, kb_units
from ops_kb.store.unit_words import UnitWordStore
from ops_kb.store.words import LONGEST, words
from ops_kb.word_fill import fill_all
from ops_store import isolation
from ops_store.conformance import past_the_policies

from .test_list_routes import AT, item_row, source_row

OPS, LEND = "team_ops", "team_lend"
# The longest word stored as it is, in bytes and not in letters, and two a letter longer that begin alike.
FITS = "é" * (LONGEST // 2)
TEXTS = ["Wire fees are 25 dollars", f"Codes {FITS} {FITS}x {FITS}y", "It is what it is"]


def split(tenant: str, item: str, version: int, texts: Sequence[str]) -> list[PieceWrite]:
    pieces: list[PieceWrite] = []
    for n, text in enumerate(texts):
        piece = f"chk_{uuid4().hex[:16]}"
        pieces.append(
            {
                "tenant_id": tenant, "id": piece, "item_id": item, "version": version, "position": n,
                "title": "The", "section": "", "page": None, "page_end": None, "tokens": 4, "text": text,
                "metadata": None,
                "units": [
                    {
                        "tenant_id": tenant, "id": f"unt_{uuid4().hex[:16]}", "chunk_id": piece, "item_id": item,
                        "kind": "self", "position": 0, "heading": "The" if n == 2 else "Fees", "text": text,
                    }
                ],
            }
        )  # fmt: skip
    return pieces


class Document:
    """One document of a team, the operations team's unless said, written through the store."""

    def __init__(self, engine: AsyncEngine, tenant: str, team: str = OPS) -> None:
        self.tenant, self.team, self.store = tenant, team, KnowledgeStore(engine)
        self.source = source_row(tenant, team, f"Fees of {team}")
        self.row = item_row(self.source["id"], "Fees")
        self.id = str(self.row["id"])

    async def write(self, version: int, texts: Sequence[str]) -> None:
        with isolation.scope(self.tenant, self.team):
            if version == 1:
                await self.store.create_source(self.source, [])
            item: ItemWrite = {**self.row, "tenant_id": self.tenant, "version": version}  # type: ignore[typeddict-item]
            made: VersionWrite = {
                "tenant_id": self.tenant, "item_id": self.id, "version": version, "file_id": "f", "digest": "d",
                "status": "current", "allowed": None, "created_by": "x", "created_at": AT,
            }  # fmt: skip
            pieces = split(self.tenant, self.id, version, texts)
            await self.store.index_version(self.tenant, item, made, pieces, new=version == 1)

    async def units(self) -> dict[str, tuple[str, str, str, str | None]]:
        """Each unit of a live piece: its piece, heading, text and the language its words were split in."""
        u, c = kb_units, kb_chunks
        q = (
            sa.select(u.c.id, u.c.chunk_id, u.c.heading, u.c.text, u.c.word_language)
            .join(c, sa.and_(c.c.tenant_id == u.c.tenant_id, c.c.id == u.c.chunk_id))
            .where(u.c.tenant_id == self.tenant, u.c.item_id == self.id, c.c.withdrawn_at.is_(None))
        )
        with isolation.scope(self.tenant, self.team):
            async with self.store.tx() as conn:
                return {r[0]: (r[1], r[2], r[3], r[4]) for r in await conn.execute(q)}

    async def words(self, team: str | None = None) -> dict[str, dict[str, tuple[int, int]]]:
        """What the table holds of the tenant, by unit: each word with its times in the heading and in the text."""
        w = kb_unit_words
        held: dict[str, dict[str, tuple[int, int]]] = {}
        with isolation.scope(self.tenant, team or self.team):
            async with self.store.tx() as conn:
                for r in await conn.execute(sa.select(w).where(w.c.tenant_id == self.tenant)):
                    held.setdefault(r.unit_id, {})[r.word] = (r.in_heading, r.in_text)
        return held

    async def assert_split(self) -> None:
        """Every live unit has its language, and the words of its own heading and text: from its insert on SQL Server,
        from the fill on PostgreSQL."""
        if self.store.engine.dialect.name == "postgresql":
            with isolation.scope(self.tenant, self.team):
                await UnitWordStore(self.store.engine).fill(self.tenant, limit=200)
        held, units = await self.words(), await self.units()
        for unit, (_, heading, text, language) in units.items():
            h, t = words(heading), words(text)
            assert language == "english", text
            assert held.get(unit, {}) == {w: (h[w], t[w]) for w in h | t}, text


async def test_every_write_of_a_document_stores_the_words_of_its_units(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, TEXTS)
    if engine.dialect.name == "postgresql":
        assert await doc.words() == {}, "words written where nothing reads them"
    await doc.assert_split()
    first = await doc.units()
    # Three words of the last text are common ones: it is split, and has no word to store.
    assert sorted(len(x) for x in (await doc.words()).values()) == [4, 5]

    await doc.write(2, [*TEXTS[:2], "Transfers cost 30 dollars"])
    await doc.assert_split()
    assert len(first.keys() & (await doc.units()).keys()) == 2, "a piece that did not change was written again"

    with isolation.scope(tenant, OPS):
        again = split(tenant, doc.id, 2, ["Rebuilt", "Transfers cost 30 dollars"])
        await doc.store.reindex(tenant, doc.id, {"chunk_count": 2}, again, source_id=doc.source["id"], version=2)
    await doc.assert_split()

    piece = next(iter((await doc.units()).values()))[0]
    for question in ("What does a wire cost?", "How much is a transfer?"):
        with isolation.scope(tenant, OPS):
            pair = {"id": f"unt_{uuid4().hex[:16]}", "chunk_id": piece, "item_id": doc.id, "kind": "faq"}
            await doc.store.replace_faq_units(
                tenant,
                doc.id,
                [{**pair, "position": 1, "heading": "Fees", "text": question}],  # type: ignore[typeddict-item]
            )
        await doc.assert_split()
    held = {word for unit in (await doc.words()).values() for word in unit}
    assert "transfer" in held and "much" in held and "doe" not in held, held


async def test_units_stored_without_words_are_split_once(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, ["Old text that went", *TEXTS])
    await doc.write(2, TEXTS)
    lending = Document(engine, tenant, LEND)
    await lending.write(1, ["Loans run 30 years"])
    async with past_the_policies(engine, kb_units, kb_unit_words) as c:
        await c.execute(sa.delete(kb_unit_words).where(kb_unit_words.c.tenant_id == tenant))
        await c.execute(sa.update(kb_units).where(kb_units.c.tenant_id == tenant).values(word_language=None))
    fill = UnitWordStore(engine)
    # A withdrawn piece is not split, and a team's own pass counts and splits no other team's units.
    with isolation.scope(tenant, LEND):
        assert (await fill.waiting(tenant), await fill.fill(tenant, limit=1)) == (1, 1)
        assert (await fill.waiting(tenant), await fill.fill(tenant, limit=10)) == (0, 0), "another team's units"
    with isolation.scope(tenant, OPS):
        assert await fill.waiting(tenant) == 3
    # Split again as after a change of the splitter: the words of the first split are still there, one of them gone from
    # what the new one finds.
    async with past_the_policies(engine, kb_units, kb_unit_words) as c:
        w = kb_unit_words.c
        await c.execute(sa.update(kb_unit_words).where(w.tenant_id == tenant, w.word == "wire").values(word="wires"))
        await c.execute(sa.update(kb_units).where(kb_units.c.tenant_id == tenant).values(word_language=None))
    held, on_postgresql = await doc.words(), engine.dialect.name == "postgresql"
    if on_postgresql:
        assert (await fill_all(doc.store, fill), await doc.words()) == (0, held), "filled where nothing reads them"
    monkeypatch.setenv("OPS_KB_WORD_TABLE", str(on_postgresql))
    assert await fill_all(doc.store, fill) >= 4
    await doc.assert_split()
    await lending.assert_split()
    assert not (await doc.words()).keys() & (await lending.words()).keys()
    with isolation.scope(tenant, OPS):
        assert (await fill.waiting(tenant), await fill.fill(tenant, limit=10)) == (0, 0)


async def test_a_word_is_of_its_units_team_and_goes_with_the_unit(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, TEXTS)
    assert await doc.words(LEND) == {}
    row = {"tenant_id": tenant, "unit_id": next(iter(await doc.units())), "in_heading": 0, "in_text": 1}
    # Past the row rules, so it is the key that refuses the other team; the same row of the unit's own team is taken.
    async with past_the_policies(engine, kb_unit_words) as c:
        await c.execute(sa.insert(kb_unit_words).values(**row, team_id=OPS, word="own"))
    with pytest.raises(IntegrityError):
        async with past_the_policies(engine, kb_unit_words) as c:
            await c.execute(sa.insert(kb_unit_words).values(**row, team_id=LEND, word="stray"))
    with isolation.scope(tenant, OPS):
        await doc.store.remove_items(tenant, [doc.id])
    async with past_the_policies(engine, kb_unit_words) as c:
        left = sa.select(sa.func.count()).select_from(kb_unit_words).where(kb_unit_words.c.tenant_id == tenant)
        assert await c.scalar(left) == 0


# Each lock waited for in this database, with who holds it and the statement each side ran last.
WAITED_FOR = sa.text(
    "SELECT TOP 5 w.resource_type AS kind, w.request_mode AS wanted, h.request_mode AS held,"
    " w.request_session_id AS waiter, h.request_session_id AS holder, i.name AS index_name,"
    " CASE WHEN w.resource_type = 'OBJECT' THEN object_name(CONVERT(int, w.resource_associated_entity_id))"
    " ELSE object_name(p.object_id) END AS table_name, waits.text AS waiting, holds.text AS holding"
    " FROM sys.dm_tran_locks w"
    " LEFT JOIN sys.partitions p"
    " ON w.resource_type <> 'OBJECT' AND p.hobt_id = w.resource_associated_entity_id"
    " LEFT JOIN sys.indexes i ON i.object_id = p.object_id AND i.index_id = p.index_id"
    " LEFT JOIN sys.dm_tran_locks h ON h.resource_type = w.resource_type"
    " AND h.resource_database_id = w.resource_database_id"
    " AND h.resource_associated_entity_id = w.resource_associated_entity_id"
    " AND h.resource_description = w.resource_description"
    " AND h.request_status = 'GRANTED' AND h.request_session_id <> w.request_session_id"
    " OUTER APPLY (SELECT TOP 1 t.text FROM sys.dm_exec_requests r"
    " CROSS APPLY sys.dm_exec_sql_text(r.sql_handle) t WHERE r.session_id = w.request_session_id) waits"
    " OUTER APPLY (SELECT TOP 1 t.text FROM sys.dm_exec_connections c"
    " CROSS APPLY sys.dm_exec_sql_text(c.most_recent_sql_handle) t WHERE c.session_id = h.request_session_id) holds"
    " WHERE w.resource_database_id = db_id() AND w.request_status IN ('WAIT', 'CONVERT')"
)


def _statement(sql: str | None) -> str:
    """The start of a statement, without the parameter list the driver puts before it."""
    found = re.search(r"\b(SELECT|INSERT|UPDATE|DELETE|MERGE)\b.*", " ".join((sql or "").split()))
    return found.group()[:100] if found else "an unknown statement"


async def waited_for(engine: AsyncEngine) -> str:
    """The locks waited for now, a line each, for the message of a test that waited too long."""
    if engine.dialect.name != "mssql":
        return "the locks are read on SQL Server only"
    try:
        async with engine.connect() as c:
            locks = (await c.execute(WAITED_FOR)).mappings().all()
    except DBAPIError as e:  # the wait is the finding, with or without its lock
        return f"the locks could not be read: {e.orig}"
    lines = [
        f"{x['kind']} lock on {x['table_name']} ({x['index_name'] or 'no index'}): session {x['waiter']} wants"
        f" {x['wanted']} for {_statement(x['waiting'])} | session {x['holder']} holds {x['held']}, last ran"
        f" {_statement(x['holding'])}"
        for x in locks
    ]
    return "\n".join(lines or ["no lock is waited for"])


async def test_a_large_delete_does_not_lock_the_whole_word_table(engine: AsyncEngine, tenant: str) -> None:
    """Held open before its commit, the delete of a source of 9,000 word rows: with too many of them in one statement,
    SQL Server locks the whole word table, and another team's own rows wait until the delete ends. A new row of that
    team can still wait there, when its key falls beside a deleted one: a cascade locks the gaps between keys."""
    many = [" ".join(f"w{n}x{m}" for m in range(150)) for n in range(60)]
    doc, other = Document(engine, tenant), Document(engine, tenant, LEND)
    await doc.write(1, many)
    await other.write(1, TEXTS)
    for each in (doc, other):
        await each.assert_split()
    writes: list[asyncio.Task[None]] = []

    async def count_again() -> None:
        w = kb_unit_words
        mine = (w.c.tenant_id == tenant, w.c.unit_id.in_(theirs))
        with isolation.scope(tenant, LEND):
            async with other.store.tx() as c:
                await c.execute(sa.update(w).where(*mine).values(in_text=w.c.in_text))

    async def beside_it() -> None:
        writes.append(asyncio.create_task(count_again()))
        # Not cancelled when it is late: a cancelled statement waits for its lock all the same, and the delete that
        # holds it would never end. The delete fails first, which frees the row.
        done, _ = await asyncio.wait(writes, timeout=20)
        assert done, (
            "the other team's write waits for the delete\n"
            "OBJECT below: the delete locked the whole table. KEY, PAGE or RID: one of the two read rows not its own.\n"
            f"{await waited_for(engine)}"
        )

    def before_it_commits(_c: object, _cur: object, sql: str, *_: object) -> None:
        if "DELETE FROM kb_sources" in sql:
            await_only(beside_it())

    theirs = list(await other.units())
    event.listen(engine.sync_engine, "after_cursor_execute", before_it_commits)
    try:
        with isolation.scope(tenant, OPS):
            assert await doc.store.remove_source(tenant, str(doc.source["id"]))
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", before_it_commits)
        await asyncio.gather(*writes)
    assert len(writes) == 1
    await other.assert_split()
    assert await doc.words() == {}


def test_a_text_is_split_into_the_words_a_question_would_name() -> None:
    same = {
        "Transfers TRANSFER transferred": {"transfer": 3},
        "The fee is for you": {"fee": 1},
        "ﬁling": {"file": 1},
        "Reg-E covers a 30-day hold": {
            "reg-e": 1,
            "reg": 1,
            "e": 1,
            "cover": 1,
            "30-day": 1,
            "30": 1,
            "day": 1,
            "hold": 1,
        },
        "U.S. rate 4.25": {"u.s": 1, "rate": 1, "4.25": 1},
        "Mail help@bank.example.": {"mail": 1, "help@bank.example": 1},
        "See https://bank.example/fees/wire.": {"see": 1, "bank.example/fees/wire": 1, "bank.example": 1},
        "": {},
    }
    assert {text: dict(words(text)) for text in same} == same
    long = words(f"{FITS} {FITS}x {FITS}y")
    assert len(long) == 3 and FITS in long and all(len(w.encode()) <= LONGEST for w in long), long
    assert words("fee fee") == Counter({"fee": 2})
