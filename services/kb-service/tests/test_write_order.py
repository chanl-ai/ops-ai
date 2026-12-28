"""Two writes of one document at once, on both databases, by failure mode: vectors stored while the document is deleted
fail on a unit that went; a source deleted while a document is written into it, a claim made while its units are
deleted, an approval beside a rule that leaves the document out, approved questions saved while their document is
deleted, old pieces cleaned up while a document is rewritten, and a retirement beside a search that marks the same
documents used, and words filled in while their document is deleted each hold what the other waits for; a source
deleted before its turn or its reading's ends the whole pass, or leaves a drawn PDF held in Files; one deleted while a
person changes it answers as a fault of ours; a deleted source leaves its documents' cards behind; a delete of more
documents than one statement takes is refused; and a write the database stopped to break a deadlock fails for good, or
is sent again inside a transaction that lost what came before it."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from ops_identity.fastapi import DEV_TEAM
from ops_kb import cleanup
from ops_kb.agents import StaticAgents
from ops_kb.files import KnowledgeFiles
from ops_kb.schedule import finish_readings, run_due
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import (
    FaqUnitWrite,
    RunWrite,
    SourceRow,
    hold_items,
    kb_chunks,
    kb_item_cards,
    kb_items,
    kb_unit_claims,
    kb_unit_vectors,
    kb_unit_words,
    kb_units,
)
from ops_kb.store.unit_words import UnitWordStore
from ops_kb.store.vectors import PendingUnit, PgVectorStore, UnitVector
from ops_store import isolation
from ops_store.conformance import past_the_policies

from .conftest import kb_client, sync_run
from .pdfs import RATES
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_list_routes import AT, base_row, item_row, run_row
from .test_meaning_search import HELP, needs_vectors
from .test_sync import file_source, upload
from .test_unit_words import OPS, Document

FIRST = ["Wire fees are 25 dollars", "Codes are six digits", "Transfers settle at noon"]
SECOND = ["Wire fees are 30 dollars", "Codes are eight digits"]


@pytest.fixture
async def vectors(engine: AsyncEngine, tenant: str) -> PgVectorStore:
    await needs_vectors(engine, tenant)
    return PgVectorStore(engine)


@contextlib.contextmanager
def held_after(engine: AsyncEngine, first: str, until: str, limit: float = 2) -> Generator[asyncio.Event]:
    """Holds the first statement matching `first`, once sent, until the other side sends one matching `until` and has
    had half a second to take its rows or wait for them. `limit` is reached when the other side waits before that."""
    held, met = asyncio.Event(), asyncio.Event()

    def sending(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if held.is_set() and re.match(until, statement):
            met.set()

    def sent(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if held.is_set() or not re.match(first, statement):
            return
        held.set()
        with contextlib.suppress(TimeoutError):
            await_only(asyncio.wait_for(met.wait(), limit))
            await_only(asyncio.sleep(0.5))

    event.listen(engine.sync_engine, "before_cursor_execute", sending)
    event.listen(engine.sync_engine, "after_cursor_execute", sent)
    try:
        yield held
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", sending)
        event.remove(engine.sync_engine, "after_cursor_execute", sent)


async def both(held: asyncio.Event, one: Awaitable[Any], other: Awaitable[Any]) -> list[Any]:
    """`one`, and `other` from where `one` is held; what each returned, with no error from either."""

    async def after() -> Any:
        await asyncio.wait_for(held.wait(), 30)
        return await other

    done = list(await asyncio.gather(one, after(), return_exceptions=True))
    assert [str(e) for e in done if isinstance(e, BaseException)] == []
    return done


VICTIM = ("40001", "[40001] [SQL Server]Transaction was deadlocked on lock resources. Rerun the transaction. (1205)")


@contextlib.contextmanager
def stopped(engine: AsyncEngine, at: str, times: int, error: tuple[str, str] = VICTIM) -> Generator[list[str]]:
    """The driver's `error` in answer to the first `times` statements matching `at`; every such statement sent."""
    sent: list[str] = []
    driver: Any = engine.dialect

    def answer(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if re.match(at, statement):
            sent.append(statement)
            if len(sent) <= times:
                failure = driver.loaded_dbapi.Error(error[0])
                failure.args = error  # asyncpg's keeps one argument of its own
                raise failure

    event.listen(engine.sync_engine, "after_cursor_execute", answer)
    try:
        yield sent
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", answer)


async def count(doc: Document, table: sa.Table) -> int:
    async with doc.store.tx() as c:
        return int(await c.scalar(sa.select(sa.func.count()).where(table.c.tenant_id == doc.tenant)) or 0)


async def take(vectors: PgVectorStore, tenant: str, *, seconds: float) -> list[PendingUnit]:
    return await vectors.take(tenant, model="m", width=64, limit=50, owner=uuid4().hex, seconds=seconds)


@pytest.mark.parametrize("deleted", ["document", "source"])
async def test_vectors_stored_while_their_document_is_deleted(
    engine: AsyncEngine, tenant: str, vectors: PgVectorStore, deleted: str
) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    with isolation.scope(tenant, OPS):
        batch: list[UnitVector] = [
            {"unit_id": u["id"], "chunk_id": u["chunk_id"], "item_id": u["item_id"], "vector": [0.1] * 64}
            for u in await take(vectors, tenant, seconds=60)
        ]
        assert len(batch) == len(FIRST)
        gone = (
            doc.store.remove_items(tenant, [doc.id])
            if deleted == "document"
            else doc.store.remove_source(tenant, str(doc.source["id"]))
        )
        reads = r"SELECT kb_units\.id, kb_units\.team_id\s+FROM"
        with held_after(engine, reads, r"DELETE FROM kb_(items|sources)\b") as held:
            done = await both(held, vectors.put(tenant, batch, model="m", width=64), gone)
        assert done[1] == 1
        assert (await count(doc, kb_items), await count(doc, kb_unit_vectors)) == (0, 0)


async def test_a_source_deleted_while_a_document_is_written_into_it(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    with isolation.scope(tenant, OPS):
        with held_after(engine, r"UPDATE kb_items SET", r"DELETE FROM kb_sources\b") as held:
            done = await both(held, doc.write(2, SECOND), doc.store.remove_source(tenant, str(doc.source["id"])))
        assert done[1] is True
        assert await count(doc, kb_items) == 0


async def test_units_claimed_while_their_document_is_deleted(
    engine: AsyncEngine, tenant: str, vectors: PgVectorStore
) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    with isolation.scope(tenant, OPS):
        # The claims of a pass that stopped: run out, and still there for the next one to clear.
        assert len(await take(vectors, tenant, seconds=0)) == len(FIRST)
        with held_after(engine, r"DELETE FROM kb_unit_claims\b", r"DELETE FROM kb_chunks\b") as held:
            await both(held, take(vectors, tenant, seconds=4), doc.store.remove_items(tenant, [doc.id]))
        assert not await vectors.being_embedded(tenant), "a sync would wait for units that went"
        await asyncio.sleep(4.1)
        assert await take(vectors, tenant, seconds=1) == []
        assert await count(doc, kb_unit_claims) == 0, "the claims of units that went are kept"


async def test_a_version_approved_while_a_rule_leaves_the_document_out(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    run: RunWrite = {**run_row(str(doc.source["id"])), "tenant_id": tenant}  # type: ignore[typeddict-item]
    doc.row["reading_run"] = run["id"]
    await doc.write(1, FIRST)
    change = f"chg_{uuid4().hex[:12]}"

    async def approve() -> None:
        async with isolation.request_transaction():
            decided = {"status": "approved", "decided_by": "james@harborpine.example", "decided_at": datetime.now(UTC)}
            assert await doc.store.update_change(tenant, change, decided)  # type: ignore[arg-type]
            await doc.write(2, SECOND)

    with isolation.scope(tenant, OPS):
        await doc.store.add_run(run)
        assert await doc.store.hold_change(
            tenant,
            {
                "id": change, "item_id": doc.id, "source_id": str(doc.source["id"]), "title": "Fees", "section": "",
                "from_version": 1, "to_version": 2, "before": "", "after": "", "changed_by": "sync",
                "changed_at": AT, "origin": "sync", "status": "pending",
            },
        )  # fmt: skip
        with held_after(engine, r"UPDATE kb_changes SET", r"UPDATE kb_changes SET") as held:
            done = await both(held, approve(), doc.store.leave_out(tenant, doc.id, "left out by a rule"))
        assert done[1] is True
        assert await count(doc, kb_items) == 0


async def test_a_reading_whose_source_is_deleted_ends_no_other_reading(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = KnowledgeFiles(tmp_path)
    readings = LocalReadings(files)
    async with kb_client(engine, tenant, files=files, readings=readings) as client:
        readings.down = True
        waiting: dict[str, str] = {}
        for name, pdf in (("rates.pdf", RATES), ("help.pdf", HELP)):
            src = await file_source(client)
            await upload(client, src["id"], name, pdf)
            assert (await sync_run(client, src["id"]))["counts"]["reading"] == 1
            [file_id] = data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]
            waiting[file_id] = src["id"]
        readings.down = False
        store = KnowledgeStore(engine)
        service = KnowledgeService(store, files, HybridRetriever(engine), StaticAgents(), readings=readings)
        # The pass takes the files in order, so the deleted source is the one it comes to first.
        gone, stays = (waiting[f] for f in sorted(waiting))
        writes = r"SELECT kb_sources\.\w+ \S*\s*FROM"
        gone_first = held_after(engine, r"DELETE FROM kb_sources\b", writes, limit=20)
        with isolation.scope(tenant, DEV_TEAM), gone_first as held:
            await both(held, store.remove_source(tenant, gone), finish_readings(service))
        [item] = data(await client.get(f"/v1/sources/{stays}/items"))["data"]
        assert item["status"] == "indexed", item


async def test_approved_questions_saved_while_their_document_is_deleted(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    piece = next(iter((await doc.units()).values()))[0]

    def pair(question: str) -> FaqUnitWrite:
        return {
            "id": f"unt_{uuid4().hex[:16]}", "chunk_id": piece, "item_id": doc.id, "kind": "faq", "position": 1,
            "heading": "Fees", "text": question,
        }  # fmt: skip

    with isolation.scope(tenant, OPS):
        await doc.store.replace_faq_units(tenant, doc.id, [pair("What does a wire cost?")])
        with held_after(engine, r"DELETE FROM kb_units\b", r"DELETE FROM kb_items\b") as held:
            saved = doc.store.replace_faq_units(tenant, doc.id, [pair("How much is a wire?")])
            await both(held, saved, doc.store.remove_items(tenant, [doc.id]))
        assert await count(doc, kb_items) == 0


async def test_old_pieces_are_cleaned_up_while_their_document_is_rewritten(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    await doc.write(2, ["Nothing of the first version"])
    old = sa.select(kb_chunks.c.id).where(kb_chunks.c.tenant_id == tenant, kb_chunks.c.withdrawn_at.is_not(None))

    async def rewrite() -> None:
        """A write of the document's pieces that holds the document, as every one does, and takes the last first."""
        async with doc.store.tx() as c:
            pieces = sorted((await c.execute(old)).scalars().all())
            assert len(pieces) == len(FIRST)
            await hold_items(c, tenant, [doc.id])
            for piece in (pieces[-1], pieces[0]):
                here = (kb_chunks.c.tenant_id == tenant, kb_chunks.c.id == piece)
                await c.execute(sa.update(kb_chunks).where(*here).values(title="Fees"))

    with isolation.scope(tenant, OPS):
        with held_after(engine, r"UPDATE kb_chunks SET", r"DELETE FROM kb_chunks\b") as held:
            later = datetime.now(UTC) + timedelta(days=1)
            done = await both(held, rewrite(), doc.store.purge_withdrawn(tenant, before=later))
        assert (done[1], await count(doc, kb_chunks)) == (len(FIRST), 1)


async def test_a_document_retired_while_a_search_marks_it_and_its_attachment_used(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    doc = Document(engine, tenant)
    # The attachment's id is the lower one, so a retirement that writes the document first takes the two out of order.
    doc.id = doc.row["id"] = f"item_b{uuid4().hex[:11]}"
    await doc.write(1, FIRST)
    attached = f"item_a{uuid4().hex[:11]}"
    service = KnowledgeService(doc.store, KnowledgeFiles(tmp_path), HybridRetriever(engine), StaticAgents())
    with isolation.scope(tenant, OPS):
        row = {**item_row(str(doc.source["id"]), "Schedule"), "id": attached, "tenant_id": tenant, "parent_id": doc.id}
        await doc.store.add_item(tenant, row)  # type: ignore[arg-type]
        with held_after(engine, r"UPDATE kb_items SET", r"UPDATE kb_items SET") as held:
            retired = cleanup.retire(service, Who(tenant, "james@harborpine.example", OPS), doc.id)
            await both(held, retired, doc.store.stamp_used(tenant, [doc.id, attached]))
        found = await doc.store.items(tenant, source_ids=[str(doc.source["id"])])
        assert [(i.retired_at is not None, i.last_used_at is not None) for i in found] == [(True, True)] * 2


class Held(KnowledgeFiles):
    """The files a source took a hold on, by id."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.held: list[str] = []

    async def use(self, tenant: str, team: str, file_id: str, *, source_id: str, source_name: str) -> str:
        self.held.append(file_id)
        return await super().use(tenant, team, file_id, source_id=source_id, source_name=source_name)


class Drawn(LocalReadings):
    """Every reading names one PDF its file was drawn into, once there is one."""

    drawing: str | None = None

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        got = await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)
        return {**got, "renditionId": self.drawing} if self.drawing else got


async def test_a_document_split_again_while_its_source_is_deleted_holds_no_pdf(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = Held(tmp_path)
    readings = Drawn(files)
    async with kb_client(engine, tenant, files=files, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "rates.pdf", RATES)
        assert (await sync_run(client, src["id"]))["counts"]["upserted"] == 1
        store = KnowledgeStore(engine)
        service = KnowledgeService(store, files, HybridRetriever(engine), StaticAgents(), readings=readings)
        pdf = await files.put(tenant, DEV_TEAM, HELP, name="drawn.pdf", mime="application/pdf", actor="documents")
        readings.drawing = pdf.file_id
        writes = r"SELECT kb_sources\.\w+ \S*\s*FROM"
        with isolation.scope(tenant, DEV_TEAM):
            [item] = await store.items(tenant, source_ids=[src["id"]])
            await store.update_item(tenant, item.id, {"status": "reading"})
            with held_after(engine, r"DELETE FROM kb_sources\b", writes, limit=20) as held:
                await both(held, store.remove_source(tenant, src["id"]), finish_readings(service))
        assert pdf.file_id not in files.held, "a source that is gone holds the PDF, so nobody can delete it"


async def test_a_source_deleted_before_its_turn_leaves_the_other_sources_syncing(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    ours = tenant

    class DeletesFirst(KnowledgeStore):
        """Deletes the first source in the list between the pass reading the list and working through it."""

        gone: str | None = None

        async def running_sources(self, tenant: str) -> set[str]:
            running = await super().running_sources(tenant)
            if tenant == ours and self.gone is None:
                self.gone = str((await self.sources(tenant))[0].id)
                with isolation.scope(tenant, DEV_TEAM):
                    assert await self.remove_source(tenant, self.gone)
            return running

    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files)) as client:
        made = [await file_source(client) for _ in range(2)]
        for src in made:
            data(await client.patch(f"/v1/sources/{src['id']}", json={"schedule": {"kind": "hourly", "every": 1}}))
        store = DeletesFirst(engine)
        service = KnowledgeService(store, files, HybridRetriever(engine), StaticAgents(), readings=LocalReadings(files))
        ran = await run_due(service, datetime.now(UTC))
        assert [src["id"] for src in made if src["id"] in ran] == [s["id"] for s in made if s["id"] != store.gone]


async def test_a_source_deleted_while_its_base_is_refreshed_leaves_the_others_syncing(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    class DeletesFirst(KnowledgeStore):
        """Deletes the first source of the base between Refresh reading the list and working through it."""

        async def sources(self, tenant: str, ids: list[str] | None = None) -> list[SourceRow]:
            found = await super().sources(tenant, ids)
            assert await self.remove_source(tenant, found[0].id)
            return found

    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files)) as client:
        made = [(await file_source(client))["id"] for _ in range(3)]
        with isolation.scope(tenant, DEV_TEAM):
            base = base_row(tenant, DEV_TEAM, "Lending desk")
            await KnowledgeStore(engine).create_base(base, made)
            retriever = HybridRetriever(engine)
            service = KnowledgeService(DeletesFirst(engine), files, retriever, StaticAgents())
            runs, skipped = await service.refresh(Who(tenant, "james@harborpine.example", DEV_TEAM), base["id"])
        assert len(skipped) == 1 and {r["sourceId"] for r in runs} | {skipped[0].source_id} == set(made)
        assert len(runs) == 2


async def test_a_deleted_source_takes_its_documents_cards(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    with isolation.scope(tenant, OPS):
        await doc.store.put_card(
            tenant, OPS, doc.id, version=1, digest="d",
            card={"type": "Fee schedule", "author": "", "doc_date": "", "summary": "Wire fees", "claims": []},
        )  # fmt: skip
        assert await count(doc, kb_item_cards) == 1
        assert await doc.store.remove_source(tenant, str(doc.source["id"]))
        assert await count(doc, kb_item_cards) == 0


@pytest.mark.parametrize("units", [1, 50])
async def test_words_filled_in_while_their_document_is_deleted(engine: AsyncEngine, tenant: str, units: int) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    # As units stored before their words were: none has any.
    async with past_the_policies(engine, kb_units, kb_unit_words) as c:
        await c.execute(sa.delete(kb_unit_words).where(kb_unit_words.c.tenant_id == tenant))
        await c.execute(sa.update(kb_units).where(kb_units.c.tenant_id == tenant).values(word_language=None))
    claimed = r"SELECT .*kb_units\.heading"
    with isolation.scope(tenant, OPS):
        with held_after(engine, claimed, r"DELETE FROM kb_chunks\b") as held:
            filled = UnitWordStore(engine).fill(tenant, limit=units)
            await both(held, filled, doc.store.remove_items(tenant, [doc.id]))
        assert (await count(doc, kb_items), await count(doc, kb_unit_words)) == (0, 0)


async def test_a_source_deleted_while_a_person_changes_it_answers_not_found(engine: AsyncEngine, tenant: str) -> None:
    async with kb_client(engine, tenant) as client:
        src = await file_source(client)
        gone_first = held_after(engine, r"DELETE FROM kb_sources\b", r"UPDATE kb_sources SET", limit=20)
        with isolation.scope(tenant, DEV_TEAM), gone_first as held:
            changed = client.patch(f"/v1/sources/{src['id']}", json={"name": "Renamed"})
            done = await both(held, KnowledgeStore(engine).remove_source(tenant, src["id"]), changed)
        assert (done[1].status_code, done[1].json()["error"]["code"]) == (404, "not_found"), done[1].text


async def test_more_documents_are_deleted_at_once_than_one_statement_takes(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    with isolation.scope(tenant, OPS):
        gone = [f"item_{n:012}" for n in range(2_200)]
        assert await doc.store.remove_items(tenant, [*gone, doc.id]) == 1
        assert (await count(doc, kb_items), await count(doc, kb_chunks)) == (0, 0)


@pytest.mark.parametrize(
    ("write", "at"),
    [("a rewrite", r"INSERT INTO kb_units\b"), ("the document", r"DELETE FROM kb_items\b"),
     ("its source", r"DELETE FROM kb_sources\b")],
)  # fmt: skip
async def test_a_write_stopped_to_break_a_deadlock_is_sent_again(
    engine: AsyncEngine, tenant: str, write: str, at: str
) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    with isolation.scope(tenant, OPS), stopped(engine, at, times=2) as sent:
        if write == "a rewrite":
            await doc.write(2, SECOND)
        elif write == "the document":
            assert await doc.store.remove_items(tenant, [doc.id]) == 1
        else:
            assert await doc.store.remove_source(tenant, str(doc.source["id"]))
    assert len(sent) == 3, sent
    assert sorted(text for _, _, text, _ in (await doc.units()).values()) == (
        sorted(SECOND) if write == "a rewrite" else []
    )


@pytest.mark.parametrize(
    ("error", "tries"), [(VICTIM, 3), (("23000", "[23000] [SQL Server]The statement conflicted. (547)"), 1)]
)
async def test_a_write_is_sent_three_times_at_most_and_only_for_a_deadlock(
    engine: AsyncEngine, tenant: str, error: tuple[str, str], tries: int
) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    failing = stopped(engine, r"DELETE FROM kb_items\b", times=9, error=error)
    with isolation.scope(tenant, OPS), failing as sent, pytest.raises(DBAPIError):
        await doc.store.remove_items(tenant, [doc.id])
    assert len(sent) == tries
    assert len(await doc.units()) == len(FIRST)


async def test_a_deadlock_in_a_callers_transaction_undoes_all_of_it(engine: AsyncEngine, tenant: str) -> None:
    doc = Document(engine, tenant)
    await doc.write(1, FIRST)
    failing, refused = stopped(engine, r"DELETE FROM kb_items\b", times=1), isolation.RequestTransactionFailed
    with isolation.scope(tenant, OPS), failing as sent, pytest.raises(refused):
        async with isolation.request_transaction():
            await doc.write(2, SECOND)
            await doc.store.remove_items(tenant, [doc.id])
    assert len(sent) == 1
    assert sorted(text for _, _, text, _ in (await doc.units()).values()) == sorted(FIRST)
