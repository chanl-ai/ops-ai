# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written documents, the guards `test_written.py` does not reach: a service with nobody behind it writing one; a
link that runs code kept in the text; a delete leaving section rows or stored text; and two writers who read the
same revision both committing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from ops_files.store import AsyncEngine, WrittenStore
from ops_identity import dev_service_signer, mint_service_token
from ops_storage.local import LocalObjectStore
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, letter, read, start, texts, write

client = test_api.client


class _Together(LocalObjectStore):
    """Holds each writer's first bytes until two writers have arrived, so both composed from the same revision."""

    waiting = 0

    def arm(self) -> None:
        self.waiting, self.both = 2, asyncio.Event()

    async def put_stream(self, key: str, chunks: AsyncIterator[bytes], **options: Any) -> Any:
        if self.waiting:
            self.waiting -= 1
            if not self.waiting:
                self.both.set()
            await asyncio.wait_for(self.both.wait(), timeout=10)
        return await super().put_stream(key, chunks, **options)


async def test_two_writers_of_one_revision_cannot_both_commit(client: Client, tmp_path: Path) -> None:
    store = _Together(tmp_path / "objects", signing_key=b"k" * 32)
    async with client(store=store) as c:
        doc, revision = await letter(c)
        store.arm()
        typed = await asyncio.gather(
            write(c, doc, "cash", "One.", base=revision, turn=None),
            write(c, doc, "next", "Two.", base=revision, turn=None),
        )
        assert sorted(r.status_code for r in typed) == [200, 409], [r.text[:120] for r in typed]
        now = await read(c, doc)
        # One turn writing two sections at once is one writer: both are kept.
        store.arm()
        turn = await asyncio.gather(
            write(c, doc, "cash", "Three.", base=now["revision"], turn="turn_2"),
            write(c, doc, "next", "Four.", base=now["revision"], turn="turn_2"),
        )
        assert [r.status_code for r in turn] == [200, 200], [r.text[:120] for r in turn]
        final = await read(c, doc)
    assert (texts(final)["cash"], texts(final)["next"]) == ("Three.", "Four.")
    assert final["revision"] == now["revision"] + 2


async def test_a_service_with_nobody_behind_it_writes_no_document(client: Client, tenant: str) -> None:
    token = mint_service_token(
        dev_service_signer(),
        service="agents",
        audience="files",
        tenant_id=tenant,
        scopes=["files:create", "files:edit", "files:view"],
        team_id="team_ops",
    )
    service = {"Authorization": f"Bearer {token}"}
    async with client() as c:
        doc = await start(c)
        body = {"title": "Letter", "sections": [{"key": "cash", "title": "Cash"}]}
        refused = [
            await c.post(WRITTEN, json=body, headers=service),
            await write(c, doc["id"], "cash", "Cash is 3%.", base=1, headers=service),
        ]
        assert (await read(c, doc["id"]))["revision"] == 1
    assert [r.status_code for r in refused] == [403, 403], [r.text[:120] for r in refused]


async def test_a_link_that_is_not_web_or_mail_is_refused(client: Client) -> None:
    async with client() as c:
        doc = await start(c)
        for text in ("[pay](javascript:alert(1))", "![x](data:text/html,a)", "[pay]: JavaScript:alert(1)"):
            assert (await write(c, doc["id"], "cash", text, base=1)).status_code == 400, text
        assert (await read(c, doc["id"]))["revision"] == 1
        allowed = "[site](https://example.com) and [mail](mailto:a@example.com)"
        kept = _data(await write(c, doc["id"], "cash", allowed, base=1))
    assert texts(kept)["cash"] == allowed


async def test_deleting_a_document_leaves_no_section_row_and_no_stored_text(
    client: Client, engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with client() as c:
        doc, _ = await letter(c)
        assert (await c.delete(f"/v1/files/{doc}", headers=OPS)).status_code in (200, 204)
    with isolation.scope(tenant, "team_ops"):
        left = await WrittenStore(engine).later(doc, 0)
    assert left == []
    assert [p for p in (tmp_path / "objects").rglob("*") if p.is_file() and doc in str(p)] == []
