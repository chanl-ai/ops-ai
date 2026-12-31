# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What was written since a revision, for a document left open while the assistant or another tab saves. By failure
mode: another caller reading it; a part typed over in place, or removed, going unnoticed; a page setting, a fact or
the look left out; what did not change being sent; an answer too small once the save records are gone."""

from __future__ import annotations

from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_files.store.files import FilesStore, written_saves
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, edited, memo, read, text
from tests.test_written_access import MAKER, NOWHERE, _said, _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_export import _service  # pyright: ignore[reportPrivateUsage]

client = test_api.client


async def _asked(c: httpx.AsyncClient, doc: str, since: int, headers: dict[str, str] = OPS) -> httpx.Response:
    return await c.get(f"{WRITTEN}/{doc}/changes", params={"since": since}, headers=headers)


async def _since(c: httpx.AsyncClient, doc: str, since: int) -> dict[str, Any]:
    r = await _asked(c, doc, since)
    assert r.status_code == 200, f"GET changes answered {r.status_code}: {r.text[:200]}"
    return _data(r)


def _words(answer: dict[str, Any]) -> dict[str, str]:
    return {p["id"]: p["text"] for p in answer["pieces"] if "text" in p}


async def test_nobody_but_its_maker_learns_what_changed(client: Client, tenant: str) -> None:
    """Asked from the newest revision and from an older one: the two are answered by different reads."""
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        saved = await edited(c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}], base=revision)
        asked = (revision, saved["revision"])
        gone = _said(await _asked(c, NOWHERE, 1))
        for email, role in (("lena@harborpine.example", "builder"), ("maya@harborpine.example", "admin")):
            _signed_as(c, tenant, email=email, role=role)
            assert [_said(await _asked(c, doc, n)) for n in asked] == [gone, gone] == [(404, "not_found")] * 2
        _signed_as(c, tenant, email=MAKER, role="custom_none", cells=[("files", "view", "all")])
        assert [(await _asked(c, doc, n)).status_code for n in asked] == [403, 403]
        _signed_as(c, tenant, email=MAKER, key=True)
        assert [(await _asked(c, doc, n)).status_code for n in asked] == [403, 403]


async def test_a_service_with_nobody_behind_it_learns_nothing(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, _ = await memo(c)
        alone = await _service(tenant, email=None)
        assert (await _asked(c, doc, revision, alone)).status_code == 403
        theirs = await _service(tenant, email="lena@harborpine.example")
        assert (await _asked(c, doc, revision, theirs)).status_code == 404


async def test_only_what_was_written_since_is_sent(client: Client) -> None:
    """A part typed over in place in one sitting is caught, a removed one is named and not sent, and nothing else
    travels. From the newest revision the answer holds no part at all."""
    async with client() as c:
        doc, revision, (cash, education, closing) = await memo(c)
        swap = [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}]
        first = await edited(c, doc, swap, base=revision, sitting="tab_two")
        again = [{"op": "replace", "id": cash, "piece": text("Cash is 4%.")}]
        second = await edited(c, doc, again, base=first["revision"], sitting="tab_two")

        typed = await _since(c, doc, first["revision"])
        assert (typed["changed"], typed["revision"]) == (True, second["revision"])
        assert (typed["others"], _words(typed)) == ([cash], {cash: "Cash is 4%."})
        assert typed["ids"] == [cash, education, closing] and typed["can"]["edit"]["ok"]
        assert typed["version"] == second["version"] and typed["sources"] == []
        assert typed["updatedAt"] == (await read(c, doc))["updatedAt"]

        cut = await edited(c, doc, [{"op": "delete", "id": education}], base=second["revision"])
        removed = await _since(c, doc, second["revision"])
        assert (removed["others"], removed["pieces"]) == ([education], [])
        assert removed["ids"] == [cash, closing]

        still = await _since(c, doc, cut["revision"])
        assert (still["changed"], still["revision"]) == (False, cut["revision"])
        assert still["can"]["edit"]["ok"]
        nothing = ("version", "updatedAt", "title", "page", "ids", "pieces", "others", "fieldInfo", "sources")
        assert [still.get(k) for k in nothing] == [None] * len(nothing)


async def test_a_page_setting_a_fact_and_the_look_written_since_are_sent(client: Client) -> None:
    async with client() as c:
        doc, revision, _ = await memo(c)
        ops = [
            {"op": "setPage", "page": {"size": "Letter"}},
            {"op": "setField", "name": "rate", "value": "4.1%", "label": "Rate", "type": "text"},
            {"op": "setTheme", "theme": {"textSize": 12}},
        ]
        await edited(c, doc, ops, base=revision)
        answer = await _since(c, doc, revision)
        assert sorted(answer["others"]) == ["field.rate", "page", "theme"]
        full = await read(c, doc)
        assert answer["page"] == full["page"] and answer["page"]["size"] == "Letter"
        assert answer["fieldInfo"] == full["fieldInfo"]
        assert sorted(p["kind"] for p in answer["pieces"]) == ["field", "page", "theme"], answer["pieces"]


async def test_everything_is_sent_once_the_save_records_are_gone(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    """And for a revision the item never had."""
    async with client() as c:
        doc, revision, held = await memo(c)
        swap = [{"op": "replace", "id": held[0], "piece": text("Cash is 3%.")}]
        saved = await edited(c, doc, swap, base=revision)
        ahead = await _since(c, doc, saved["revision"] + 5)
        assert (ahead["changed"], ahead["others"], len(ahead["pieces"])) == (True, held, 3)
        with isolation.scope(tenant, "team_ops"):
            async with FilesStore(engine).tx() as db:
                await db.execute(sa.delete(written_saves).where(written_saves.c.item_id == doc))
        old = await _since(c, doc, revision)
        assert (old["others"], len(old["pieces"]), old["ids"]) == (held, 3, held)


async def test_every_save_answer_dates_the_item_as_the_changes_answer_does(client: Client) -> None:
    """An open document redates its header from the answer to its own save, without reading the item again: a save,
    the same save sent again, one that changed nothing, an Undo and a Redo."""
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        swap = [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}]

        async def dated(answer: dict[str, Any]) -> None:
            now = await _since(c, doc, revision)
            assert answer["updatedAt"] == now["updatedAt"] == (await read(c, doc))["updatedAt"]

        first = await edited(c, doc, swap, base=revision, turn="tu_dated")
        await dated(first)
        await dated(await edited(c, doc, swap, base=revision, turn="tu_dated"))
        await dated(await edited(c, doc, swap, base=first["revision"], sitting="tab_two"))
        base = first["revision"]
        for press in ("undo", "redo"):
            url = f"{WRITTEN}/{doc}/turns/tu_dated/{press}"
            r = await c.post(url, json={"baseRevision": base}, headers=OPS)
            assert r.status_code == 200, r.text[:200]
            base = _data(r)["revision"]
            await dated(_data(r))
            # Pressed twice: nothing moves and the date is the same.
            again = await c.post(url, json={"baseRevision": base}, headers=OPS)
            await dated(_data(again))
