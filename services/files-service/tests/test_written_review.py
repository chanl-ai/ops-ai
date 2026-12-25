# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written documents, by review finding, through the routes: a source's file read only when its kind says `file`;
a write racing a delete leaving stored text; a failed database step leaving a stored object; a retried start making
a second document; a value the database refuses answering 500; a typed title changed; an image kept in the text;
a lost commit reply leaving a revision with no text.
Also guards: no upload makes a written document, a by-id read for a person asks files.view, an API key starts none,
and two starts at once with one key make one."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from ops_files.store import AsyncEngine
from ops_files_client import FileInfo, readable_by
from ops_identity import Principal
from ops_identity.fastapi import current_caller
from ops_service_kit.errors import Forbidden
from ops_storage.local import LocalObjectStore
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, PDF, SECURITY, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, letter, read, start, texts, write
from tests.test_written_guards import _Together  # pyright: ignore[reportPrivateUsage]

client = test_api.client


def _objects(tmp_path: Path, doc: str = "") -> list[str]:
    """Every file the local store holds, those of one document when named."""
    root = tmp_path / "objects"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and doc in str(p))


def _answering(c: httpx.AsyncClient) -> httpx.AsyncClient:
    """An unhandled error is read as the 500 a caller gets, not raised into the test."""
    cast(httpx.ASGITransport, c._transport).raise_app_exceptions = False  # pyright: ignore[reportPrivateUsage]
    return c


async def _restricted_file(c: httpx.AsyncClient, headers: dict[str, str]) -> str:
    body = {
        "name": "s.pdf",
        "size": len(PDF),
        "mime": "application/pdf",
        "purpose": "chat_attachment",
        "sensitivity": "restricted",
    }
    ticket = _data(await c.post("/v1/files/uploads", json=body, headers=headers))
    put = await c.put(ticket["uploadUrl"], content=PDF, headers={**headers, **ticket["headers"]})
    assert put.status_code == 204, put.text
    done = await c.post(f"/v1/files/uploads/{ticket['fileId']}/complete", headers=headers)
    return str(_data(done)["file"]["id"])


async def _write_from(c: httpx.AsyncClient, doc: str, kind: str, file_id: str) -> httpx.Response:
    body = {"baseRevision": 1, "text": "Fees are 1%.", "sources": [{"id": "s1", "kind": kind, "fileId": file_id}]}
    return await c.put(f"{WRITTEN}/{doc}/sections/cash", json=body, headers=OPS)


async def test_a_sources_file_counts_whatever_the_sources_kind(client: Client, tmp_path: Path) -> None:
    async with client() as c:
        ours = await _restricted_file(c, OPS)
        theirs = await _restricted_file(c, SECURITY)
        levels: dict[str, str] = {}
        for kind in ("file", "app"):
            doc = (await start(c))["id"]
            assert (await _write_from(c, doc, kind, ours)).status_code == 200
            levels[kind] = _data(await c.get(f"/v1/files/{doc}", headers=OPS))["sensitivity"]
        refused: dict[str, tuple[int, int, int]] = {}
        for kind in ("file", "app", "knowledge"):
            doc = (await start(c))["id"]
            held = len(_objects(tmp_path, doc))
            answer = await _write_from(c, doc, kind, theirs)
            now = await read(c, doc)
            refused[kind] = (answer.status_code, now["revision"], len(_objects(tmp_path, doc)) - held)
    assert (levels, refused) == (
        {"file": "restricted", "app": "restricted"},
        {"file": (404, 1, 0), "app": (404, 1, 0), "knowledge": (404, 1, 0)},
    )


class _Paused(LocalObjectStore):
    """Stops one caller at the storage edge: a write once its bytes are stored, a delete once an object is gone."""

    hold_put = False
    hold_delete = False

    def arm(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.stored, self.release = asyncio.Event(), asyncio.Event()
        self.removed, self.resume = asyncio.Event(), threading.Event()

    async def put_stream(self, key: str, chunks: AsyncIterable[bytes], *, content_type: str) -> None:
        await super().put_stream(key, chunks, content_type=content_type)
        if self.hold_put:
            self.hold_put = False
            self.stored.set()
            await asyncio.wait_for(self.release.wait(), timeout=20)

    def delete(self, key: str) -> None:
        super().delete(key)
        if self.hold_delete:
            self.hold_delete = False
            self.loop.call_soon_threadsafe(self.removed.set)
            self.resume.wait(timeout=20)


async def _until(event: asyncio.Event, task: asyncio.Task[httpx.Response]) -> None:
    """Until the event, or the request ends without reaching it."""
    waiting = asyncio.create_task(event.wait())
    await asyncio.wait({waiting, task}, timeout=10, return_when=asyncio.FIRST_COMPLETED)
    waiting.cancel()


async def test_a_write_that_meets_a_delete_leaves_no_stored_text_and_never_fails(
    client: Client, tmp_path: Path
) -> None:
    store = _Paused(tmp_path / "objects", signing_key=b"k" * 32)
    async with client(store=store) as c:
        _answering(c)
        # The write has stored its text, and commits while the delete is between the objects and the rows. A delete
        # that holds the file's row keeps the write waiting, so the delete goes on after a few seconds.
        doc, revision = await letter(c)
        store.arm()
        store.hold_put = True
        writing = asyncio.create_task(write(c, doc, "cash", "Cash is 3%.", base=revision))
        await _until(store.stored, writing)
        store.hold_delete = True
        deleting = asyncio.create_task(c.delete(f"/v1/files/{doc}", headers=OPS))
        await _until(store.removed, deleting)
        store.release.set()
        await asyncio.wait({writing}, timeout=5)
        store.resume.set()
        deleted, written = await deleting, await writing
        left = _objects(tmp_path, doc)

        # The write starts after the only object is gone and before the rows are.
        fresh = (await start(c))["id"]
        store.arm()
        store.hold_delete = True
        deleting = asyncio.create_task(c.delete(f"/v1/files/{fresh}", headers=OPS))
        await _until(store.removed, deleting)
        writing = asyncio.create_task(write(c, fresh, "cash", "Cash is 3%.", base=1))
        await asyncio.wait({writing}, timeout=5)
        store.resume.set()
        deleted_fresh, late = await deleting, await writing
        left += _objects(tmp_path, fresh)

    assert (deleted.status_code, deleted_fresh.status_code) == (204, 204)
    statuses = (written.status_code, late.status_code)
    assert left == [] and set(statuses) <= {200, 404}, f"writes answered {statuses}, left in storage {left}"


async def test_a_failed_database_step_leaves_no_stored_object(
    client: Client, engine: AsyncEngine, tmp_path: Path
) -> None:
    failing = False

    def refuse(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if failing and statement.startswith("INSERT") and "written_revisions" in statement:
            raise OperationalError(statement, {}, Exception("the database went away"))

    event.listen(engine.sync_engine, "before_cursor_execute", refuse)
    async with client() as c:
        _answering(c)
        doc = await start(c)
        before = _objects(tmp_path)
        failing = True
        body = {"title": "Letter", "sections": [{"key": "cash", "title": "Cash"}]}
        answers = [
            await write(c, doc["id"], "cash", "Cash is 3%.", base=1),
            await c.post(WRITTEN, json=body, headers=OPS),
        ]
        failing = False
        assert (await read(c, doc["id"]))["revision"] == 1
    assert [r.status_code for r in answers] == [500, 500], [r.text[:120] for r in answers]
    assert _objects(tmp_path) == before


async def test_a_commit_whose_reply_is_lost_keeps_the_revision_and_its_text(
    client: Client, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialect = engine.sync_engine.dialect
    commit = dialect.do_commit
    losing = revised = False
    lost = 0

    def saw(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        nonlocal revised
        if losing and statement.startswith("INSERT") and "written_revisions" in statement:
            revised = True

    def reply_lost(connection: Any) -> None:
        nonlocal revised, lost
        commit(connection)
        if revised:
            revised, lost = False, lost + 1
            raise OperationalError("COMMIT", {}, Exception("the reply was lost"))

    event.listen(engine.sync_engine, "before_cursor_execute", saw)
    monkeypatch.setattr(dialect, "do_commit", reply_lost)
    async with client() as c:
        _answering(c)
        doc = (await start(c))["id"]
        losing = True
        await write(c, doc, "cash", "Cash is 3%.", base=1)
        losing = False
        back = await c.get(f"{WRITTEN}/{doc}", headers=OPS)
        after = await write(c, doc, "next", "In March.", base=2)

        key = {**OPS, "Idempotency-Key": "letter-lost"}
        body = {"title": "Letter", "sections": [{"key": "cash", "title": "Cash"}]}
        losing = True
        await c.post(WRITTEN, json=body, headers=key)
        losing = False
        again = await c.post(WRITTEN, json=body, headers=key)

        assert lost == 2
        statuses = (back.status_code, after.status_code, again.status_code)
        assert statuses == (200, 200, 201), f"read, next write, start again: {statuses}"
        assert (_data(back)["revision"], texts(_data(back))["cash"]) == (2, "Cash is 3%.")
        assert texts(await read(c, doc))["next"] == "In March."
        assert (await write(c, _data(again)["id"], "cash", "Cash.", base=1)).status_code == 200


async def test_two_starts_at_once_with_one_key_make_one_document(client: Client, tmp_path: Path) -> None:
    store = _Together(tmp_path / "objects", signing_key=b"k" * 32)
    async with client(store=store) as c:
        key = {**OPS, "Idempotency-Key": "letter-once"}
        body = {"title": "Letter", "sections": [{"key": "cash", "title": "Cash"}]}
        store.arm()
        answers = await asyncio.gather(*(c.post(WRITTEN, json=body, headers=key) for _ in range(2)))

    assert [r.status_code for r in answers] == [201, 201], [r.text[:120] for r in answers]
    one, two = (_data(r)["id"] for r in answers)
    assert one == two
    # One stored object: the local store keeps its bytes and its meta file.
    assert len(_objects(tmp_path)) == 2 and _objects(tmp_path, one) == _objects(tmp_path), _objects(tmp_path)


async def test_a_start_sent_twice_with_one_key_makes_one_document(client: Client) -> None:
    async with client() as c:
        key = {**OPS, "Idempotency-Key": "letter-1"}
        upload = {"name": "s.pdf", "size": len(PDF), "mime": "application/pdf", "purpose": "chat_attachment"}
        await c.post("/v1/files/uploads", json=upload, headers=key)
        other = await c.post("/v1/files/uploads", json={**upload, "name": "t.pdf"}, headers=key)

        key = {**OPS, "Idempotency-Key": "letter-2"}
        body = {"title": "Letter", "turnId": "turn_1", "sections": [{"key": "cash", "title": "Cash"}]}
        first = await c.post(WRITTEN, json=body, headers=key)
        again = await c.post(WRITTEN, json=body, headers=key)
        changed = await c.post(WRITTEN, json={**body, "title": "Another letter"}, headers=key)

    assert (first.status_code, again.status_code) == (201, 201), again.text[:200]
    assert _data(again)["id"] == _data(first)["id"]
    assert (changed.status_code, changed.json().get("error", {}).get("code")) == (
        other.status_code,
        other.json()["error"]["code"],
    )


async def test_a_value_the_database_cannot_hold_is_a_bad_request(client: Client, tmp_path: Path) -> None:
    huge = 2_147_483_648
    async with client() as c:
        _answering(c)
        doc = (await start(c))["id"]
        before = _objects(tmp_path)
        body: dict[str, Any] = {"title": "Letter", "sections": [{"key": "cash", "title": "Cash"}]}
        answers = {
            "revision": await c.get(f"{WRITTEN}/{doc}", params={"revision": huge}, headers=OPS),
            "baseRevision": await write(c, doc, "cash", "One.", base=huge),
            "typeVersion": await c.post(WRITTEN, json={**body, "typeId": "t", "typeVersion": huge}, headers=OPS),
            "turnId on a start": await c.post(WRITTEN, json={**body, "turnId": "turn\x00"}, headers=OPS),
            "turnId on a write": await write(c, doc, "cash", "Two.", base=1, turn="turn\x00"),
        }
    assert {k: r.status_code for k, r in answers.items()} == dict.fromkeys(answers, 400)
    assert _objects(tmp_path) == before


async def test_a_typed_title_comes_back_as_typed_with_angle_brackets_escaped(client: Client) -> None:
    typed, kept = "Q3/Q4 <b>x</b> review", "Q3/Q4 &lt;b&gt;x&lt;/b&gt; review"
    async with client() as c:
        body = {"title": typed, "sections": [{"key": "cash", "title": typed}]}
        made = await c.post(WRITTEN, json=body, headers=OPS)
        assert made.status_code == 201, made.text[:200]
        doc = _data(made)
        assert (await write(c, doc["id"], "cash", "Cash.", base=1)).status_code == 200
        newest, earlier = await read(c, doc["id"]), await read(c, doc["id"], revision=1)
    assert doc["sections"][0]["title"] == kept
    assert [d["title"] for d in (doc, newest, earlier)] == [kept] * 3


async def test_section_text_with_an_image_is_refused_naming_it(client: Client) -> None:
    images = ("![logo](https://example.com/logo.png)", "![logo][l]\n\n[l]: https://example.com/logo.png")
    async with client() as c:
        doc = (await start(c))["id"]
        answers = [await write(c, doc, "cash", text, base=1) for text in images]
        assert [r.status_code for r in answers] == [400, 400], [r.text[:120] for r in answers]
        assert all("logo" in r.json()["error"]["message"] for r in answers), [r.text[:200] for r in answers]
        assert (await read(c, doc))["revision"] == 1


def _sign_in_key(c: httpx.AsyncClient, tenant: str, scopes: list[str]) -> None:
    """The next calls come from an API key of team_ops holding `scopes`."""
    app = cast(FastAPI, cast(httpx.ASGITransport, c._transport).app)  # pyright: ignore[reportPrivateUsage]

    async def as_key() -> Principal:
        key = Principal(
            kind="api_key",
            sub="key_1",
            email="james@harborpine.example",
            name="reporting",
            tenant_id=tenant,
            team_id="team_ops",
            team_ids=["team_ops"],
            roles={},
            scopes=scopes,
            auth_method="api_key",
            key_id="key_1",
        )
        isolation.enter_caller(key, dev=False)
        return key

    app.dependency_overrides[current_caller] = as_key


async def test_a_written_document_is_not_uploaded_nor_read_without_files_view(
    client: Client, tenant: str, tmp_path: Path
) -> None:
    async with client() as c:
        doc = (await start(c))["id"]
        upload = {"name": "x.md", "size": 3, "mime": "text/markdown", "purpose": "written_document"}
        uploaded = await c.post("/v1/files/uploads", json=upload, headers=OPS)
        file = FileInfo.model_validate(_data(await c.get(f"/v1/files/{doc}", headers=OPS)))
        before = _objects(tmp_path)
        _sign_in_key(c, tenant, ["files:view", "files:create"])
        body = {"title": "Letter", "sections": [{"key": "cash", "title": "Cash"}]}
        keyed = await c.post(WRITTEN, json=body, headers=OPS)
    assert uploaded.status_code == 400, uploaded.text[:200]
    assert keyed.status_code == 403, keyed.text[:200]
    assert _objects(tmp_path) == before, "an API key's start stored something"

    def person(role: str) -> Principal:
        return Principal(
            kind="person",
            sub="usr_dev",
            email="james@harborpine.example",
            name="james",
            tenant_id=tenant,
            team_id="team_ops",
            team_ids=["team_ops"],
            roles={"team_ops": role},
            scopes=[],
            auth_method="session",
        )

    assert readable_by(person("builder"), file, team="team_ops") is file
    with pytest.raises(Forbidden):
        readable_by(person("chat_user"), file, team="team_ops")
