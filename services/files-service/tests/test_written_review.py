# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written items, by review finding, through the routes: a source's or a picture's file left out of the item's
sensitivity, or one the writer may not read taken; a failed database
step leaving a stored object; a retried create making a second item; a value the database refuses answering 500; a
lost commit reply leaving a revision with no content.
Also guards: no upload makes a written item, a by-id read for a person asks files.view, an API key creates none,
and a key used again with another body names the item it made to the
person who made it, and nothing else to anyone."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from ops_files.store import AsyncEngine
from ops_identity import Principal
from ops_identity.fastapi import current_caller
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, PDF, SECURITY, Client, _data, sign_in  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, by_id, create, edit, filed, memo, picture, read, text

client = test_api.client

LETTER = {"kind": "document", "title": "Letter"}


def _objects(tmp_path: Path, doc: str = "") -> list[str]:
    """Every file the local store holds, those of one item when named."""
    root = tmp_path / "objects"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and doc in str(p))


def _answering(c: httpx.AsyncClient) -> httpx.AsyncClient:
    """An unhandled error is read as the 500 a caller gets, not raised into the test."""
    cast(httpx.ASGITransport, c._transport).raise_app_exceptions = False  # pyright: ignore[reportPrivateUsage]
    return c


def _swap(piece: str, words: str = "Cash is 3%.") -> list[dict[str, Any]]:
    return [{"op": "replace", "id": piece, "piece": text(words)}]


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


async def test_a_sources_or_a_pictures_file_counts_and_is_one_the_writer_may_read(
    client: Client, tenant: str, tmp_path: Path
) -> None:
    """An item is as sensitive as the most sensitive file it was written from or shows, whatever the source's kind
    says. A file of another team is no source (missing, as any file of theirs) and no picture (422, naming it)."""

    async def written_from(kind: str, file_id: str) -> tuple[int, str, int, int]:
        """An edit of a new item from that file: its status, then the item's level, revision and added objects."""
        doc, seen, (cash, _, _) = await memo(c)
        held = len(_objects(tmp_path, doc))
        if kind == "picture":
            ops = [{"op": "insert", "after": cash, "piece": {"kind": "image", "fileId": file_id, "alt": "Logo"}}]
            answer = await edit(c, doc, ops, base=seen)
        else:
            source = {"id": "s1", "kind": kind, "fileId": file_id}
            answer = await edit(c, doc, _swap(cash, "Fees are 1%."), base=seen, sources=[source])
        level = (await filed(c, tenant, doc))["sensitivity"]
        added = len(_objects(tmp_path, doc)) - held
        return answer.status_code, level, (await read(c, doc))["revision"] - seen, added

    async with client() as c:
        ours, theirs = await _restricted_file(c, OPS), await _restricted_file(c, SECURITY)
        logo, their_logo = await picture(c, sensitivity="restricted"), await picture(c, SECURITY)
        plain = (await filed(c, tenant, (await memo(c))[0]))["sensitivity"]
        taken = {
            "file": await written_from("file", ours),
            "app": await written_from("app", ours),
            "picture": await written_from("picture", logo),
        }
        refused = {
            "file": await written_from("file", theirs),
            "app": await written_from("app", theirs),
            "knowledge": await written_from("knowledge", theirs),
            "picture": await written_from("picture", their_logo),
        }
    assert plain != "restricted"
    assert taken == dict.fromkeys(taken, (200, "restricted", 1, 0))
    assert refused == {
        "file": (404, plain, 0, 0),
        "app": (404, plain, 0, 0),
        "knowledge": (404, plain, 0, 0),
        "picture": (422, plain, 0, 0),
    }


async def test_a_failed_database_step_leaves_no_stored_object(
    client: Client, engine: AsyncEngine, tmp_path: Path
) -> None:
    failing = False

    def refuse(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if failing and statement.startswith("INSERT") and "written_saves" in statement:
            raise OperationalError(statement, {}, Exception("the database went away"))

    event.listen(engine.sync_engine, "before_cursor_execute", refuse)
    async with client() as c:
        _answering(c)
        doc, seen, (cash, _, _) = await memo(c)
        before = _objects(tmp_path)
        failing = True
        answers = [
            await edit(c, doc, _swap(cash), base=seen),
            await c.post(WRITTEN, json=LETTER, headers=OPS),
        ]
        failing = False
        assert (await read(c, doc))["revision"] == seen
    assert [r.status_code for r in answers] == [500, 500], [r.text[:120] for r in answers]
    assert _objects(tmp_path) == before


async def test_a_commit_whose_reply_is_lost_keeps_the_revision_and_its_content(
    client: Client, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialect = engine.sync_engine.dialect
    commit = dialect.do_commit
    losing = revised = False
    lost = 0

    def saw(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        nonlocal revised
        if losing and statement.startswith("INSERT") and "written_saves" in statement:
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
        doc, _, (cash, _, closing) = await memo(c)
        losing = True
        await edit(c, doc, _swap(cash), base=1)
        losing = False
        back = await c.get(f"{WRITTEN}/{doc}", headers=OPS)
        after = await edit(c, doc, _swap(closing, "In March."), base=2)

        key = {**OPS, "Idempotency-Key": "letter-lost"}
        body = {**LETTER, "pieces": [text("Cash.")]}
        losing = True
        await c.post(WRITTEN, json=body, headers=key)
        losing = False
        again = await c.post(WRITTEN, json=body, headers=key)

        assert lost == 2
        statuses = (back.status_code, after.status_code, again.status_code)
        assert statuses == (200, 200, 201), f"read, next edit, create again: {statuses}"
        assert (_data(back)["revision"], by_id(_data(back))[cash]["text"]) == (2, "Cash is 3%.")
        assert by_id(await read(c, doc))[closing]["text"] == "In March."
        made = _data(again)
        assert (await edit(c, made["id"], _swap(made["pieces"][0]["id"]), base=1)).status_code == 200


async def test_a_start_sent_twice_with_one_key_makes_one_document(client: Client) -> None:
    async with client() as c:
        key = {**OPS, "Idempotency-Key": "letter-1"}
        upload = {"name": "s.pdf", "size": len(PDF), "mime": "application/pdf", "purpose": "chat_attachment"}
        await c.post("/v1/files/uploads", json=upload, headers=key)
        other = await c.post("/v1/files/uploads", json={**upload, "name": "t.pdf"}, headers=key)

        key = {**OPS, "Idempotency-Key": "letter-2"}
        first = await c.post(WRITTEN, json=LETTER, headers=key)
        again = await c.post(WRITTEN, json=LETTER, headers=key)
        changed = await c.post(WRITTEN, json={**LETTER, "title": "Another letter"}, headers=key)

    assert (first.status_code, again.status_code) == (201, 201), again.text[:200]
    assert _data(again)["id"] == _data(first)["id"]
    assert (changed.status_code, changed.json().get("error", {}).get("code")) == (
        other.status_code,
        other.json()["error"]["code"],
    )


async def test_a_key_used_again_names_the_letter_it_made_to_its_own_person_only(client: Client, tenant: str) -> None:
    key, uploaded = ({**OPS, "Idempotency-Key": k} for k in ("letter-3", "upload-3"))
    another = {**LETTER, "title": "Another letter"}
    async with client() as c:
        made = _data(await c.post(WRITTEN, json=LETTER, headers=key))["id"]
        same_person = await c.post(WRITTEN, json=another, headers=key)

        upload = {"name": "s.pdf", "size": len(PDF), "mime": "application/pdf", "purpose": "chat_attachment"}
        file_id = _data(await c.post("/v1/files/uploads", json=upload, headers=uploaded))["fileId"]
        over_upload = await c.post(WRITTEN, json=LETTER, headers=uploaded)

        app = cast(FastAPI, cast(httpx.ASGITransport, c._transport).app)  # pyright: ignore[reportPrivateUsage]
        sign_in(app, tenant, "builder", "sam@harborpine.example")
        colleague = await c.post(WRITTEN, json=another, headers=key)

    assert same_person.status_code == 409, same_person.text[:200]
    assert same_person.json()["error"].get("details") == {"documentId": made}, same_person.text[:300]
    assert over_upload.status_code == 409 and "documentId" not in over_upload.text, over_upload.text[:300]
    assert file_id not in over_upload.text, over_upload.text[:300]
    assert colleague.status_code == 201 and made not in colleague.text, colleague.text[:300]


async def test_a_value_the_database_cannot_hold_is_a_bad_request(client: Client, tmp_path: Path) -> None:
    huge = 2_147_483_648
    async with client() as c:
        _answering(c)
        doc, _, (cash, _, _) = await memo(c)
        before = _objects(tmp_path)
        answers = {
            "revision": await c.get(f"{WRITTEN}/{doc}", params={"revision": huge}, headers=OPS),
            "baseRevision": await edit(c, doc, _swap(cash, "One."), base=huge),
            "typeVersion": await c.post(WRITTEN, json={**LETTER, "typeId": "t", "typeVersion": huge}, headers=OPS),
            "turnId on a create": await c.post(WRITTEN, json={**LETTER, "turnId": "turn\x00"}, headers=OPS),
            "turnId on an edit": await edit(c, doc, _swap(cash, "Two."), base=1, turn="turn\x00"),
            "sittingId on an edit": await edit(c, doc, _swap(cash, "Three."), base=1, sitting="sit\x00"),
        }
    assert {k: r.status_code for k, r in answers.items()} == dict.fromkeys(answers, 400)
    assert _objects(tmp_path) == before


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


async def test_a_written_document_is_neither_uploaded_nor_made_by_a_key(
    client: Client, tenant: str, tmp_path: Path
) -> None:
    async with client() as c:
        await create(c)
        upload = {"name": "x.json", "size": 3, "mime": "application/json", "purpose": "written_document"}
        uploaded = await c.post("/v1/files/uploads", json=upload, headers=OPS)
        before = _objects(tmp_path)
        _sign_in_key(c, tenant, ["files:view", "files:create"])
        keyed = await c.post(WRITTEN, json=LETTER, headers=OPS)
    assert uploaded.status_code == 400, uploaded.text[:200]
    assert keyed.status_code == 403, keyed.text[:200]
    assert _objects(tmp_path) == before, "an API key's create stored something"
