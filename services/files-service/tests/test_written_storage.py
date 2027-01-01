# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written items kept as rows, one per part: what a save writes, what an earlier revision reads, what a delete
leaves, and whose name every statement carries."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
from collections.abc import Generator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from ops_files.store import AsyncEngine, FilesStore, WrittenStore
from ops_files.store import files as files_store
from ops_files.store.files import file_references
from ops_storage.local import LocalObjectStore
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data, sign_in  # pyright: ignore[reportPrivateUsage]
from tests.test_statement_budget import app as settled_app
from tests.test_statement_budget import client as settled_client
from tests.test_written import WRITTEN, by_id, create, edit, edited, listed, memo, picture, read, removed, text
from tests.test_written_export import _keep, _service, _word  # pyright: ignore[reportPrivateUsage]

client = test_api.client
app, settled = settled_app, settled_client

# The statements on written tables that one save of one part costs, in a new version or in an open one.
SAVE_STATEMENTS = 13

TABLES = ("written_items", "written_units", "written_versions", "written_saves", "written_threads", "written_made")


async def _rows(engine: AsyncEngine, tenant: str, table: str, item: str) -> list[dict[str, Any]]:
    column = "id" if table in ("written_items", "files") else "item_id"
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            query = sa.text(f"SELECT * FROM {table} WHERE {column} = :item")  # noqa: S608
            found = await c.execute(query, {"item": item})
            return [dict(row) for row in found.mappings()]


# Deleting one made file knows the file and no person.
_NO_MAKER = "DELETE FROM written_made WHERE written_made.tenant_id"


@contextlib.contextmanager
def _recorded() -> Generator[list[str]]:
    said: list[str] = []

    def record(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        said.append(" ".join(statement.split()))

    event.listen(sa.engine.Engine, "before_cursor_execute", record)
    try:
        yield said
    finally:
        event.remove(sa.engine.Engine, "before_cursor_execute", record)


def _unfiltered(statements: list[str]) -> list[str]:
    """The reads, updates and deletes of a written table that do not compare its maker."""
    return [
        s
        for s in statements
        if not s.startswith(("INSERT", _NO_MAKER))
        and any(re.search(rf"\b(FROM|JOIN|UPDATE) {t}\b", s) and f"{t}.maker_id = " not in s for t in TABLES)
    ]


def _order(item: Mapping[str, Any]) -> list[str]:
    return [p["id"] for p in item["pieces"]]


async def test_a_save_writes_only_what_it_changed_and_an_earlier_revision_reads_as_it_was(
    client: Client, engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with client() as c:
        doc, seen, (cash, education, closing) = await memo(c)
        first = await read(c, doc)
        swapped = await edited(c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}], base=seen)
        parts = [r for r in await _rows(engine, tenant, "written_units", doc) if r["kind"] == "text"]
        assert (len(parts), sum(r["to_rev"] == 0 for r in parts)) == (4, 3), parts
        moves = [{"op": "move", "id": closing, "after": "start"}, {"op": "delete", "id": education}]
        await edited(c, doc, moves, base=swapped["revision"])

        assert (await read(c, doc, revision=seen))["pieces"] == first["pieces"]
        middle = await read(c, doc, revision=swapped["revision"])
        assert (_order(middle), by_id(middle)[cash]["text"]) == ([cash, education, closing], "Cash is 3%.")
        assert _order(await read(c, doc)) == [closing, cash]

    held = (await _rows(engine, tenant, "files", doc))[0]
    assert (held["storage_backend"], held["storage_key"]) == ("rows", "")
    assert [p for p in (tmp_path / "objects").rglob("*") if p.is_file()] == []


async def test_many_parts_put_at_one_place_keep_their_order_with_short_keys(
    client: Client, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client() as c:
        doc, seen, (cash, education, closing) = await memo(c)
        ops = [{"op": "insert", "after": cash, "piece": text(f"{n}")} for n in range(400)]
        saved = await edited(c, doc, ops, base=seen)
        now = await read(c, doc)
        assert [p.get("text") for p in now["pieces"][1:401]] == [f"{n}" for n in reversed(range(400))]
        assert _order(now) == saved["ids"]
        assert _order(await read(c, doc, revision=seen)) == [cash, education, closing]
        # Keys past the limit are spread out again, which changes no order at any revision.
        monkeypatch.setattr("ops_files.store.written.POS_MAX", 1, raising=False)
        more = await edited(c, doc, [{"op": "insert", "after": cash, "piece": text("x")}], base=saved["revision"])
        assert _order(await read(c, doc)) == more["ids"]
        assert (await read(c, doc, revision=saved["revision"]))["pieces"] == now["pieces"]
    keys = [r["pos"] for r in await _rows(engine, tenant, "written_units", doc)]
    assert keys and max(map(len, keys)) <= 48


async def _show_pictures(engine: AsyncEngine, tenant: str, doc: str, count: int) -> None:
    """Says `doc` shows `count` pictures it no longer holds, which its next save lets go."""
    row = {"ref_type": "written", "ref_id": doc, "tenant_id": tenant, "team": "team_ops", "owner_service": "files"}
    shared = {**row, "name": "A document", "added_at": datetime(2026, 1, 1, tzinfo=UTC)}
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            await c.execute(sa.insert(file_references), [{**shared, "file_id": f"fil_gone{n}"} for n in range(count)])


async def test_more_parts_than_one_statement_takes_are_saved_and_read(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    """SQL Server takes about 2,100 parameters in a statement."""
    async with client() as c:
        made = await create(c, [text(f"{n}") for n in range(2300)])
        doc, held = made["id"], _order(made)
        gone = [{"op": "delete", "id": i} for i in held[::2]] + [{"op": "delete", "id": i} for i in held[1:2201:2]]
        await edited(c, doc, gone, base=made["revision"])
        assert _order(await read(c, doc)) == held[2201::2]
        assert _order(await read(c, doc, revision=made["revision"])) == held

        long = "Cash is 18% of the portfolio, Zoë 🌱. " * 400
        await _show_pictures(engine, tenant, doc, 2200)
        newest = (await read(c, doc))["revision"]
        saved = await edited(c, doc, [{"op": "insert", "after": held[-1], "piece": text(long)}], base=newest)
        assert by_id(await read(c, doc))[saved["ids"][-1]]["text"] == long
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as db:
            shown = sa.select(sa.func.count()).select_from(file_references).where(file_references.c.ref_id == doc)
            assert (await db.execute(shown)).scalar_one() == 0
    rows = await _rows(engine, tenant, "written_units", doc)
    assert sum(r["to_rev"] == 0 and r["kind"] == "text" for r in rows) == len(held[2201::2]) + 1


async def test_a_slides_element_is_a_row_of_its_own(client: Client, engine: AsyncEngine, tenant: str) -> None:
    elements = [{"kind": "heading", "level": 1, "text": "Plan"}, text("Save monthly.")]
    async with client() as c:
        made = await create(c, [{"kind": "slide", "layout": "content", "elements": elements}], kind="deck")
        doc, slide = made["id"], made["pieces"][0]
        body = slide["elements"][1]["id"]
        swap = [{"op": "replace", "id": body, "piece": text("Save weekly.")}]
        await edited(c, doc, swap, base=made["revision"])
        now = (await read(c, doc))["pieces"][0]
        assert [e.get("text") for e in now["elements"]] == ["Plan", "Save weekly."]
        assert (await read(c, doc, revision=made["revision"]))["pieces"] == made["pieces"]
    rows = await _rows(engine, tenant, "written_units", doc)
    written = sorted((r["kind"], r["parent_id"] == slide["id"]) for r in rows if r["from_rev"] == 2)
    assert written == [("text", True)], rows


class _Recording(LocalObjectStore):
    deleted: list[str]

    def delete(self, key: str) -> None:
        self.deleted.append(key)
        super().delete(key)


async def test_a_deleted_document_leaves_no_row_and_sends_no_empty_key(
    client: Client, engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    store = _Recording(tmp_path / "objects", signing_key=b"k" * 32)
    store.deleted = []
    async with client(store=store) as c:
        logo = await picture(c)
        made = _data(
            await c.post(
                WRITTEN,
                json={
                    "kind": "document",
                    "title": "Letter",
                    "pieces": [text("Cash."), {"kind": "image", "fileId": logo, "alt": "Logo"}],
                    "threadId": "th_1",
                },
                headers=OPS,
            )
        )
        doc = made["id"]
        await edited(c, doc, [{"op": "delete", "id": made["pieces"][0]["id"]}], base=1)
        kept = await _keep(c, await _service(tenant, email="james@harborpine.example"), doc, "exp_1", _word())
        assert kept.status_code == 201, kept.text
        before = {t: len(await _rows(engine, tenant, t, doc)) for t in TABLES}
        assert all(before.values()), before

        # A writer that sees more than one team counts a chat's items in the new item's team alone.
        maker = (await _rows(engine, tenant, "written_threads", doc))[0]["maker_id"]
        theirs: Any = SimpleNamespace(
            team="team_loans", thread_id="th_1", maker_id=maker, file_id="fil_other", at=datetime.now(UTC)
        )
        rows = WrittenStore(engine)
        with isolation.tenant_wide("a test writer who sees both teams", tenant_id=tenant):
            async with rows.tx() as tx:
                await rows._number(tx, theirs)  # pyright: ignore[reportPrivateUsage]
                number = sa.text("SELECT number FROM written_threads WHERE item_id = 'fil_other'")
                assert (await tx.execute(number)).scalar() == 1

        with _recorded() as said:
            await removed(c, tenant, doc)
        assert [s for s in said if "written_" in s] and _unfiltered(said) == []
        assert {t: len(await _rows(engine, tenant, t, doc)) for t in TABLES} == dict.fromkeys(TABLES, 0)
        # The picture was let go and can be deleted.
        assert (await c.delete(f"/v1/files/{logo}", headers=OPS)).status_code == 204
    assert store.deleted and "" not in store.deleted


async def test_a_document_with_no_stored_object_takes_a_hold_and_blocks_no_storage_save(
    app: Any, settled: Any, engine: AsyncEngine, tenant: str
) -> None:
    sign_in(app, tenant, "admin")
    doc = (await create(settled, [text("Cash.")]))["id"]
    assert (await _rows(engine, tenant, "files", doc))[0]["storage_backend"] == "rows"
    view = _data(await settled.get("/v1/settings/storage", headers=OPS))
    body = {"version": view["version"], "document": view["document"]}
    saved = await settled.put("/v1/settings/storage", json=body, headers=OPS)
    assert saved.status_code == 200, saved.text

    hold = {"ids": [doc], "hold": True, "reason": "a complaint"}
    with _recorded() as said:
        assert _data(await settled.post("/v1/files/legal-hold", json=hold, headers=OPS))["updated"] == [doc]
    assert [s for s in said if "written_made" in s] and _unfiltered(said) == []
    try:
        await removed(settled, tenant, doc)
    except Exception as e:
        assert type(e).__name__ == "FileHeldError", e
    else:
        raise AssertionError("a held document was deleted")
    assert await _rows(engine, tenant, "written_units", doc)
    off = {**hold, "hold": False, "reason": "closed"}
    assert _data(await settled.post("/v1/files/legal-hold", json=off, headers=OPS))["updated"] == [doc]
    await removed(settled, tenant, doc)
    assert await _rows(engine, tenant, "written_units", doc) == []


def _writtens(statements: list[str]) -> int:
    return sum(any(t in s for t in TABLES) for s in statements)


async def test_every_statement_on_a_written_table_names_its_maker(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        with _recorded() as said:
            body = {"kind": "document", "title": "Letter", "pieces": [text("Cash."), text("Rent.")], "threadId": "th_1"}
            made = _data(await c.post(WRITTEN, json=body, headers=OPS))
            doc, (cash, rent) = made["id"], [p["id"] for p in made["pieces"]]
            swap = [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}]
            one = len(said)
            await edited(c, doc, swap, base=1, sitting="s1")
            first_edit = _writtens(said[one:])
            await edited(c, doc, swap, base=1, sitting="s1")  # sent again
            assert (await edit(c, doc, swap, base=1)).status_code == 409
            await read(c, doc)
            await read(c, doc, revision=1)
            for since in (1, 2):
                changes = await c.get(f"{WRITTEN}/{doc}/changes", params={"since": since}, headers=OPS)
                assert changes.status_code == 200
            assert (await c.get(f"{WRITTEN}/{doc}", params={"version": 1}, headers=OPS)).status_code == 200
            assert (await c.get(WRITTEN, headers=OPS)).status_code == 200
            service = await _service(tenant, email="james@harborpine.example")
            assert (await _keep(c, service, doc, "exp_1", _word())).status_code == 201
            assert (await c.get(f"{WRITTEN}/{doc}/exports", headers=service)).status_code == 200
            revision = 2
            for n in range(12):
                revision = (
                    await edited(c, doc, [{"op": "replace", "id": rent, "piece": text(f"{n}")}], base=revision)
                )["revision"]
            revision = (
                await edited(c, doc, [{"op": "replace", "id": rent, "piece": text("Mine.")}], base=revision, turn="t9")
            )["revision"]
            for url in (f"{WRITTEN}/turns?ids=t9", f"{WRITTEN}/{doc}/turns/t9/changes"):
                assert (await c.get(url, headers=OPS)).status_code == 200
            late = len(said)
            await edited(c, doc, [{"op": "replace", "id": rent, "piece": text("Last.")}], base=revision, sitting="s2")
            last_edit = _writtens(said[late:])
            large = await create(c, [text(f"{n}") for n in range(2000)])
            big = len(said)
            one_of_many = [{"op": "replace", "id": large["pieces"][1000]["id"], "piece": text("One.")}]
            await edited(c, large["id"], one_of_many, base=1, sitting="s3")
            large_edit = _writtens(said[big:])
            undo = await c.post(f"{WRITTEN}/{doc}/turns/t9/undo", json={"baseRevision": 1}, headers=OPS)
            assert undo.status_code == 409, undo.text
            _data(await c.delete(f"{WRITTEN}/{doc}", headers=OPS))
            _data(await c.get(WRITTEN, params={"deleted": True}, headers=OPS))
            _data(await c.post(f"{WRITTEN}/{doc}/undelete", headers=OPS))

    kinds = {r["number"]: r["author_kind"] for r in await _rows(engine, tenant, "written_versions", doc)}
    assert (kinds[2], kinds[max(kinds)]) == ("person", "person") and "assistant" in kinds.values(), kinds
    written = [s for s in said if any(t in s for t in TABLES)]
    assert {t for t in TABLES if any(t in s for s in written)} == set(TABLES)
    assert _unfiltered(said) == []
    # A save costs a fixed number of statements however long the history is.
    assert (first_edit, last_edit, large_edit) == (SAVE_STATEMENTS,) * 3
    # Every writer takes the file's row before the item's, so a save and a delete cannot wait on each other.
    locks = [s for s in said[one:] if "FOR UPDATE" in s or "UPDLOCK" in s]
    assert "FROM files" in locks[0] and "written_items" in locks[1], locks


def _meet(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
    """The first two calls of `owner.name` both arrive before either goes on."""
    original = getattr(owner, name)
    both, calls = asyncio.Event(), 0

    async def held(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            both.set()
        if calls <= 2:
            await asyncio.wait_for(both.wait(), timeout=10)
        return await original(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)


def _linger(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
    """The first call of `owner.name`, made inside its transaction, stays there until a second call gets as far, or
    for two seconds. A second writer the database does not hold back overlaps it."""
    original = getattr(owner, name)
    second, calls = asyncio.Event(), 0

    async def held(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(second.wait(), timeout=2)
        else:
            second.set()
        return await original(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)


def _swapped(piece: str, words: str) -> list[dict[str, Any]]:
    return [{"op": "replace", "id": piece, "piece": text(words)}]


async def test_two_saves_at_the_same_instant_both_land(
    client: Client, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person and an agent compose from one revision and store at once, the second let in while the first is still
    writing if nothing holds it. It is applied again on the first: neither is refused and neither is lost."""
    async with client() as c:
        doc, seen, (cash, _, closing) = await memo(c)
        _meet(monkeypatch, WrittenStore, "append")
        _linger(monkeypatch, WrittenStore, "_write")
        both = await asyncio.gather(
            edit(c, doc, _swapped(cash, "One."), base=seen),
            edit(c, doc, _swapped(closing, "Two."), base=seen, turn="turn_2"),
        )
        assert [r.status_code for r in both] == [200, 200], [r.text[:120] for r in both]
        assert sorted(_data(r)["revision"] for r in both) == [seen + 1, seen + 2]
        final = await read(c, doc)
        assert (by_id(final)[cash]["text"], by_id(final)[closing]["text"]) == ("One.", "Two.")
    now = [r["unit_id"] for r in await _rows(engine, tenant, "written_units", doc) if r["to_rev"] == 0]
    assert sorted(now) == sorted(_order(final))


async def test_two_starts_at_once_with_one_key_make_one_document(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client() as c:
        _meet(monkeypatch, WrittenStore, "create")
        key = {**OPS, "Idempotency-Key": "letter-once"}
        body = {"kind": "document", "title": "Letter"}
        answers = await asyncio.gather(*(c.post(WRITTEN, json=body, headers=key) for _ in range(2)))
        assert [r.status_code for r in answers] == [201, 201], [r.text[:120] for r in answers]
        one, two = (_data(r)["id"] for r in answers)
        assert one == two
        assert await listed(c) == [one]


async def test_a_delete_that_overlaps_an_edit_leaves_no_row(
    client: Client, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """First the delete arrives while the edit is inside its transaction, then the edit while the delete is inside
    its own. No row of either item stays, and the late edit finds nothing rather than failing."""

    async def left(doc: str) -> dict[str, int]:
        return {t: len(await _rows(engine, tenant, t, doc)) for t in TABLES}

    inside = asyncio.Event()

    def pause(owner: Any, name: str) -> None:
        original = getattr(owner, name)

        async def held(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(owner, name, original)
            inside.set()
            await asyncio.sleep(1.5)
            return await original(*args, **kwargs)

        monkeypatch.setattr(owner, name, held)

    async with client() as c:
        doc, seen, (cash, _, _) = await memo(c)
        pause(WrittenStore, "_write")
        writing = asyncio.create_task(edit(c, doc, _swapped(cash, "One."), base=seen))
        await asyncio.wait_for(inside.wait(), timeout=10)
        await removed(c, tenant, doc)
        first = await writing

        fresh, _, (piece, _, _) = await memo(c)
        inside.clear()
        pause(files_store, "_remove_written")
        deleting = asyncio.create_task(removed(c, tenant, fresh))
        await asyncio.wait_for(inside.wait(), timeout=10)
        late = await edit(c, fresh, _swapped(piece, "Two."), base=1)
        await deleting

    assert (first.status_code, late.status_code) == (200, 404), (first.text[:120], late.text[:120])
    for gone in (doc, fresh):
        assert await left(gone) == dict.fromkeys(TABLES, 0)


def _stop(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> tuple[asyncio.Event, asyncio.Event]:
    """The next call of `owner.name` waits to be let go; answers (it has arrived, let it go)."""
    raw, original = inspect.getattr_static(owner, name), getattr(owner, name)
    arrived, go = asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(owner, name, raw)
        arrived.set()
        await go.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(owner, name, staticmethod(held) if isinstance(raw, staticmethod) else held)
    return arrived, go


async def test_a_version_closed_while_a_save_is_on_its_way_takes_no_more_of_it(
    client: Client, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A close that lands before the save takes the rows makes that save a version of its own. A close that arrives
    while the save writes waits for it, and neither waits on the other for ever."""
    async with client() as c:
        doc, seen, (cash, _, closing) = await memo(c)
        service = await _service(tenant)
        one = await edited(c, doc, _swapped(cash, "One."), base=seen, sitting="s1")

        def close(number: int) -> Any:
            return c.post(f"{WRITTEN}/{doc}/versions/{number}/close", headers=service)

        arrived, go = _stop(monkeypatch, WrittenStore, "append")
        saving = asyncio.create_task(edit(c, doc, _swapped(closing, "Two."), base=one["revision"], sitting="s1"))
        await asyncio.wait_for(arrived.wait(), timeout=10)
        assert (await close(one["version"])).status_code == 200
        go.set()
        two = _data(await saving)
        assert two["version"] == one["version"] + 1

        arrived, go = _stop(monkeypatch, WrittenStore, "_show")
        saving = asyncio.create_task(edit(c, doc, _swapped(cash, "Three."), base=two["revision"], sitting="s1"))
        await asyncio.wait_for(arrived.wait(), timeout=10)
        closer = asyncio.create_task(close(two["version"]))
        await asyncio.wait({closer}, timeout=1.5)
        assert not closer.done(), "the close did not wait for the save"
        go.set()
        three, closed = _data(await saving), await closer
        assert (closed.status_code, three["version"]) == (200, two["version"])
        four = await edited(c, doc, _swapped(cash, "Four."), base=three["revision"], sitting="s1")
        assert four["version"] == two["version"] + 1


async def test_a_save_of_the_most_parts_an_item_takes_holds_up_no_other_document(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQL Server takes a whole table once one statement holds thousands of its rows."""
    async with client() as c:
        doc, seen, (cash, _, _) = await memo(c)
        arrived, go = _stop(monkeypatch, WrittenStore, "_show")
        large = asyncio.create_task(create(c, [text(f"{n}") for n in range(5000)]))
        await asyncio.wait_for(arrived.wait(), timeout=120)
        other = asyncio.create_task(edit(c, doc, _swapped(cash, "One."), base=seen))
        done, _ = await asyncio.wait({other}, timeout=15)
        go.set()
        await large
        saved = await other
    assert other in done and saved.status_code == 200, saved.text[:200]
