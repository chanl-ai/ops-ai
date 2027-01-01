# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What the history of a written item keeps: a part's text before a version and its text now, and a save's record for
a week. By failure mode: an undo finds the text gone; a downloaded version changes; a held item loses a row; an edit
from a base too old is applied blind; a repeated save answers with text that is no longer there."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa

from ops_files.__main__ import RETENTION_CLASSES
from ops_files.service import FilesConfig
from ops_files.store import AsyncEngine, FilesStore
from ops_files.tenant_files import TenantFiles
from ops_storage.local import LocalObjectStore
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, by_id, create, edit, edited, memo, read, text
from tests.test_written_export import _service  # pyright: ignore[reportPrivateUsage]
from tests.test_written_facts import fact
from tests.test_written_storage import _rows  # pyright: ignore[reportPrivateUsage]
from tests.test_written_theme import look

client = test_api.client


def _swap(piece: str, words: str) -> list[dict[str, Any]]:
    return [{"op": "replace", "id": piece, "piece": text(words)}]


async def _typed(
    c: httpx.AsyncClient, doc: str, piece: str, words: list[str], base: int, **writer: str
) -> dict[str, Any]:
    """One save for each of `words`, each from the revision the one before it answered."""
    saved: dict[str, Any] = {"revision": base}
    for said in words:
        saved = await edited(c, doc, _swap(piece, said), base=saved["revision"], **writer)
    return saved


async def _at(c: httpx.AsyncClient, doc: str, piece: str, version: int) -> str:
    r = await c.get(f"{WRITTEN}/{doc}", params={"version": version}, headers=OPS)
    assert r.status_code == 200, r.text[:200]
    return by_id(_data(r))[piece]["text"]


async def _kept_rows(engine: AsyncEngine, tenant: str, doc: str, piece: str) -> int:
    return sum(r["unit_id"] == piece for r in await _rows(engine, tenant, "written_units", doc))


async def _texts(engine: AsyncEngine, tenant: str, doc: str, piece: str) -> set[str]:
    """The text of every row the part still has, ended ones included."""
    rows = await _rows(engine, tenant, "written_units", doc)
    bodies = [r["body"] for r in rows if r["unit_id"] == piece]
    return {(json.loads(b) if isinstance(b, str) else b)["text"] for b in bodies}


async def _written_by(engine: AsyncEngine, tenant: str, doc: str, piece: str, writer: str) -> None:
    """The part's newest row becomes `writer`'s, inside the version that is open. No route does this today, where a
    version has one writer."""
    said = "UPDATE written_units SET written_by = :writer WHERE item_id = :doc AND unit_id = :piece AND to_rev = 0"
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            await c.execute(sa.text(said), {"writer": writer, "doc": doc, "piece": piece})


async def _forget(engine: AsyncEngine, tmp_path: Path, days: int) -> None:
    files = TenantFiles(
        LocalObjectStore(tmp_path / "forget", signing_key=b"k" * 32),
        FilesStore(engine),
        FilesConfig(retention_classes=RETENTION_CLASSES, default_retention_class="standard"),
        scanning="off",
    )
    await files.forget_saves(datetime.now(UTC) + timedelta(days=days))


async def test_a_part_keeps_each_writers_text_and_not_the_saves_between(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    """Undo of a chat edit reads the text from just before it, so neither writer's save replaces the other's row."""
    async with client() as c:
        doc, seen, (cash, _, _) = await memo(c)
        person = await _typed(c, doc, cash, ["P1", "P2", "P3", "P4"], seen, sitting="s1")
        chat = await _typed(c, doc, cash, ["C1", "C2"], person["revision"], turn="t1")
        after = await _typed(c, doc, cash, ["Q1", "Q2"], chat["revision"], sitting="s2")
        # As made, then one row for each writer's version.
        assert await _kept_rows(engine, tenant, doc, cash) == 4
        assert await _at(c, doc, cash, person["version"]) == "P4"
        assert await _at(c, doc, cash, chat["version"]) == "C2"
        assert by_id(await read(c, doc))[cash]["text"] == "Q2"
        gone = await c.get(f"{WRITTEN}/{doc}", params={"revision": person["revision"] - 1}, headers=OPS)
        assert gone.status_code == 404, gone.text[:200]

        # The person's save onto a row of a chat turn, then the turn's save onto a row of a person.
        await _written_by(engine, tenant, doc, cash, "t9")
        more = await _typed(c, doc, cash, ["Q3"], after["revision"], sitting="s2")
        assert await _kept_rows(engine, tenant, doc, cash) == 5
        assert {"Q2", "Q3"} <= await _texts(engine, tenant, doc, cash)
        last = await _typed(c, doc, cash, ["D1"], more["revision"], turn="t2")
        await _written_by(engine, tenant, doc, cash, "s9")
        await _typed(c, doc, cash, ["D2"], last["revision"], turn="t2")
        assert await _kept_rows(engine, tenant, doc, cash) == 7
        assert {"D1", "D2"} <= await _texts(engine, tenant, doc, cash)


async def test_a_closed_version_reads_the_same_while_the_typing_goes_on(client: Client, tenant: str) -> None:
    """A download closes its version before the file is made from it, so the file holds the text of the click."""
    async with client() as c:
        doc, seen, (cash, _, closing) = await memo(c)
        one = await _typed(c, doc, cash, ["A1", "A2"], seen, sitting="s1")
        close = f"{WRITTEN}/{doc}/versions/{one['version']}/close"
        assert (await c.post(close, headers=await _service(tenant))).status_code == 200
        other = await _typed(c, doc, closing, ["Next"], one["revision"], sitting="s1")
        await _typed(c, doc, cash, ["B1", "B2"], other["revision"], sitting="s1")
        assert await _at(c, doc, cash, one["version"]) == "A2"


async def test_a_held_item_loses_no_row(client: Client, engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    async with client(role="admin") as c:
        doc, seen, (cash, _, _) = await memo(c)
        hold = {"ids": [doc], "hold": True, "reason": "a complaint"}
        assert _data(await c.post("/v1/files/legal-hold", json=hold, headers=OPS))["updated"] == [doc]
        await _typed(c, doc, cash, ["One", "Two", "Three"], seen, sitting="s1")
        await _forget(engine, tmp_path, days=8)
        assert await _kept_rows(engine, tenant, doc, cash) == 4
        assert len(await _rows(engine, tenant, "written_saves", doc)) == 4


async def test_week_old_save_records_go_and_an_edit_from_before_them_is_refused(
    client: Client, engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with client() as c:
        doc, seen, (cash, education, closing) = await memo(c)
        saved = await _typed(c, doc, cash, ["One", "Two", "Three"], seen, sitting="s1")
        await _forget(engine, tmp_path, days=6)
        assert len(await _rows(engine, tenant, "written_saves", doc)) == 4
        await _forget(engine, tmp_path, days=8)
        assert [r["rev"] for r in await _rows(engine, tenant, "written_saves", doc)] == [saved["revision"]]
        assert by_id(await read(c, doc))[cash]["text"] == "Three"
        late = await edit(c, doc, _swap(closing, "Late."), base=seen)
        assert (late.status_code, late.json()["error"]["code"]) == (409, "stale_piece"), late.text[:200]
        assert [p["id"] for p in late.json()["error"]["details"]["pieces"]] == [cash, education, closing]
        now = await edit(c, doc, _swap(closing, "Now."), base=saved["revision"])
        assert now.status_code == 200, now.text[:200]


async def test_a_repeated_save_answers_with_the_item_as_it_is_now(client: Client) -> None:
    async with client() as c:
        doc, seen, (cash, _, closing) = await memo(c)
        one = await edited(c, doc, _swap(cash, "One"), base=seen, sitting="s1")
        mine = await edited(c, doc, _swap(cash, "Two"), base=one["revision"], sitting="s1")
        both = [*_swap(cash, "Theirs"), *_swap(closing, "Theirs too")]
        theirs = await edited(c, doc, both, base=mine["revision"], turn="t1")
        again = await edited(c, doc, _swap(cash, "One"), base=seen, sitting="s1")
    assert (again["revision"], again["version"]) == (theirs["revision"], theirs["version"]), again
    # The part it wrote is named among the others too, so its writer does not take the newer text for its own.
    assert (again["changed"], sorted(again["others"])) == ([cash], sorted([cash, closing])), again
    assert {p["id"]: p["text"] for p in again["pieces"]} == {cash: "Theirs", closing: "Theirs too"}


async def test_an_older_version_holds_the_facts_and_the_look_it_had(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Dear {client}.")])
        doc, base = made["id"], made["revision"]
        first = await edited(c, doc, [fact("client", "Alder"), look(textFont="Arial")], base=base, turn="t1")
        await edited(c, doc, [fact("client", "Birch"), look(textFont="Georgia")], base=first["revision"], turn="t2")
        now = await read(c, doc)
        assert (now["fields"], now["theme"]["textFont"]) == ({"client": "Birch"}, "Georgia")
        r = await c.get(f"{WRITTEN}/{doc}", params={"version": now["version"] - 1}, headers=OPS)
        was = _data(r)
        assert (was["fields"], was["theme"]["textFont"]) == ({"client": "Alder"}, "Arial")
