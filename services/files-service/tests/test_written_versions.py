# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The versions of a written item and going back to one. By failure mode: a list that misnames who changed what; an
old version reading as the newest; a restore that leaves something behind, loses the newer text or acts twice; a
restore over text the caller has not seen; an Undo after a restore that writes over it."""

from __future__ import annotations

from typing import Any

import httpx

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, edited, memo, read, text
from tests.test_written_access import _said, _signed_as  # pyright: ignore[reportPrivateUsage]

client = test_api.client


async def _versions(c: httpx.AsyncClient, doc: str, **query: Any) -> dict[str, Any]:
    return _data(await c.get(f"{WRITTEN}/{doc}/versions", params=query, headers=OPS))


async def _restore(c: httpx.AsyncClient, doc: str, version: int, base: int) -> httpx.Response:
    return await c.post(f"{WRITTEN}/{doc}/restore", json={"version": version, "baseRevision": base}, headers=OPS)


def _words(item: dict[str, Any]) -> list[str]:
    return [p["text"] for p in item["pieces"]]


async def test_the_list_says_who_changed_what_newest_first(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        swap = [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}]
        reply = await edited(c, doc, swap, base=revision, turn="turn_1")
        await edited(c, doc, [{"op": "delete", "id": cash}], base=reply["revision"], sitting="tab_1")
        listed = await _versions(c, doc)
        rows = listed["data"]
        assert [(r["version"], r["by"], r["turnId"], r["current"]) for r in rows] == [
            (3, "you", None, True),
            (2, "assistant", "turn_1", False),
            (1, "you", None, False),
        ]
        assert [r["line"] for r in rows] == ["1 part changed", "1 part changed", "New document"]
        assert listed["pagination"]["total"] == 3
        second = await _versions(c, doc, page=2, pageSize=1)
        assert [r["version"] for r in second["data"]] == [2]
        old = _data(await c.get(f"{WRITTEN}/{doc}", params={"version": 2}, headers=OPS))
        assert _words(old)[0] == "Cash is 3%." and len(_words(await read(c, doc))) == 2
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        assert _said(await c.get(f"{WRITTEN}/{doc}/versions", headers=OPS)) == (404, "not_found")
        assert _said(await _restore(c, doc, 1, 3)) == (404, "not_found")


async def test_a_restore_adds_a_version_that_reads_as_the_old_one_and_can_be_taken_back(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, education, closing) = await memo(c)
        before = await read(c, doc)
        ops = [
            {"op": "delete", "id": cash},
            {"op": "move", "id": education, "after": closing},
            {"op": "replace", "id": education, "piece": text("Changed.")},
            {"op": "insert", "after": education, "piece": text("Added.")},
            {"op": "setPage", "page": {"size": "Letter"}},
            {"op": "setField", "name": "rate", "value": "4.1%", "label": "Rate", "type": "text"},
            {"op": "setTheme", "theme": {"textSize": 12}},
        ]
        changed = await edited(c, doc, ops, base=revision)
        after = await read(c, doc)
        back = _data(await _restore(c, doc, 1, changed["revision"]))
        assert (back["version"], back["previousVersion"]) == (3, 2)
        now = await read(c, doc)
        for key in ("pieces", "page", "fields", "theme"):
            assert now[key] == before[key], key
        assert {cash, education, "page", "theme", "field.rate"} <= set(back["changed"])
        assert (await _versions(c, doc))["data"][0]["line"] == "Restored version 1"
        again = _data(await _restore(c, doc, 1, changed["revision"]))
        assert (again["revision"], again["version"], again["changed"]) == (back["revision"], 3, back["changed"])
        assert len((await _versions(c, doc))["data"]) == 3
        _data(await _restore(c, doc, back["previousVersion"], back["revision"]))
        forth = await read(c, doc)
        for key in ("pieces", "page", "fields", "theme"):
            assert forth[key] == after[key], key


async def test_a_restore_over_unseen_text_or_of_no_version_writes_nothing(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        swap = [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}]
        saved = await edited(c, doc, swap, base=revision, sitting="tab_1")
        r = await _restore(c, doc, 1, revision)
        assert _said(r) == (409, "changed_since")
        assert r.json()["error"]["details"]["revision"] == saved["revision"]
        assert _said(await _restore(c, doc, 9, saved["revision"])) == (404, "version_not_found")
        assert (await read(c, doc))["revision"] == saved["revision"]


async def test_an_undo_after_a_restore_answers_by_what_the_document_reads(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        swap = [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}]
        reply = await edited(c, doc, swap, base=revision, turn="turn_1")
        undo = f"{WRITTEN}/{doc}/turns/turn_1/undo"
        gone = _data(await _restore(c, doc, 1, reply["revision"]))
        r = await c.post(undo, json={"baseRevision": gone["revision"]}, headers=OPS)
        assert _said(r) == (409, "changed_since"), "the reply's words are not in the document any more"
        forth = _data(await _restore(c, doc, 2, gone["revision"]))
        undone = _data(await c.post(undo, json={"baseRevision": forth["revision"]}, headers=OPS))
        assert undone["undone"] and _words(await read(c, doc))[0] != "Cash is 3%."
        again = _data(await _restore(c, doc, 2, undone["revision"]))
        assert _words(await read(c, doc))[0] == "Cash is 3%."
        card = _data(await c.get(f"{WRITTEN}/{doc}/turns/turn_1/changes", headers=OPS))
        assert card["undo"]["ok"], "the reply's words are back, so it can be undone again"
        once_more = _data(await c.post(undo, json={"baseRevision": again["revision"]}, headers=OPS))
        assert once_more["changed"] == [cash] and _words(await read(c, doc))[0] != "Cash is 3%."
