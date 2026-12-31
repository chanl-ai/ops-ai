# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What one reply changed, for the card under it. By failure mode: another caller reading it, or a reply id naming
content that is not the caller's; a role without the right reading or being offered Undo; a card that misses an item
or lists one the reply did not write; a change shown with the wrong words before or after, or a part a person typed
in listed as the reply's; a page setting, a fact or the look left out."""

from __future__ import annotations

from typing import Any

import httpx

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edited, memo, text
from tests.test_written_access import MAKER, NOWHERE, _said, _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_export import _service  # pyright: ignore[reportPrivateUsage]

client = test_api.client


async def _turns(c: httpx.AsyncClient, *ids: str) -> list[dict[str, Any]]:
    r = await c.get(f"{WRITTEN}/turns", params={"ids": ",".join(ids)}, headers=OPS)
    assert r.status_code == 200, f"GET turns answered {r.status_code}: {r.text[:200]}"
    return _data(r)["turns"]


async def _asked(c: httpx.AsyncClient, doc: str, turn: str, headers: dict[str, str] = OPS) -> httpx.Response:
    return await c.get(f"{WRITTEN}/{doc}/turns/{turn}/changes", headers=headers)


async def _changes(c: httpx.AsyncClient, doc: str, turn: str) -> dict[str, Any]:
    r = await _asked(c, doc, turn)
    assert r.status_code == 200, f"GET turn changes answered {r.status_code}: {r.text[:200]}"
    return _data(r)


def _words(part: dict[str, Any] | None) -> str | None:
    return None if part is None else part.get("text", part["kind"])


def _rows(answer: dict[str, Any]) -> dict[str, tuple[str, str | None, str | None]]:
    """Each changed part's id with how it changed and its words before and after."""
    return {x["pieceId"]: (x["change"], _words(x.get("before")), _words(x.get("after"))) for x in answer["changes"]}


def _swap(part: str, words: str) -> dict[str, Any]:
    return {"op": "replace", "id": part, "piece": text(words)}


async def test_nobody_but_its_maker_learns_what_a_reply_did(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        await edited(c, doc, [_swap(cash, "Cash is 3%.")], base=revision, turn="tu_one")
        for email, role in (("lena@harborpine.example", "builder"), ("maya@harborpine.example", "admin")):
            _signed_as(c, tenant, email=email, role=role)
            assert await _turns(c, "tu_one") == []
            assert _said(await _asked(c, doc, "tu_one")) == _said(await _asked(c, NOWHERE, "tu_one"))
            assert _said(await _asked(c, doc, "tu_one")) == (404, "not_found")
            own = (await create(c, [text("Fees.")]))["id"]
            assert _said(await _asked(c, own, "tu_one")) == (404, "not_found"), "another's reply on one's own item"


async def test_a_role_without_the_right_is_refused_and_offered_no_undo(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        await edited(c, doc, [_swap(cash, "Cash is 3%.")], base=revision, turn="tu_one")
        _signed_as(c, tenant, email=MAKER, role="custom_reader", cells=[("written", "view", "own")])
        card = (await _turns(c, "tu_one"))[0]["items"][0]
        assert (card["undo"]["ok"], card["undo"]["code"]) == (False, "role_required")
        assert (await _changes(c, doc, "tu_one"))["undo"]["code"] == "role_required"

        async def refused() -> list[int]:
            listed = await c.get(f"{WRITTEN}/turns", params={"ids": "tu_one"}, headers=OPS)
            return [listed.status_code, (await _asked(c, doc, "tu_one")).status_code]

        _signed_as(c, tenant, email=MAKER, role="custom_none", cells=[("files", "view", "all")])
        assert await refused() == [403, 403]
        _signed_as(c, tenant, email=MAKER, key=True)
        assert await refused() == [403, 403]


async def test_a_service_with_nobody_behind_it_reads_no_reply(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        await edited(c, doc, [_swap(cash, "Cash is 3%.")], base=revision, turn="tu_one")
        alone = await _service(tenant, email=None)
        assert (await _asked(c, doc, "tu_one", alone)).status_code == 403
        listed = await c.get(f"{WRITTEN}/turns", params={"ids": "tu_one"}, headers=alone)
        assert listed.status_code == 403


async def test_a_card_names_each_item_the_reply_wrote(client: Client) -> None:
    """One made by the reply, one it edited twice with a person typing in between, one it left alone."""
    async with client() as c:
        doc, revision, (cash, education, _) = await memo(c)
        other = (await memo(c))[0]
        first = await edited(c, doc, [_swap(cash, "Cash is 3%.")], base=revision, turn="tu_one")
        typed = await edited(c, doc, [_swap(education, "Two children.")], base=first["revision"])
        last = await edited(c, doc, [_swap(cash, "Cash is 4%.")], base=typed["revision"], turn="tu_one")
        body = {"kind": "document", "title": "Fee note", "threadId": "th_1", "turnId": "tu_two"}
        r = await c.post(WRITTEN, json={**body, "pieces": [text("Fees.")]}, headers=OPS)
        made = _data(r)["id"]

        turns = await _turns(c, "tu_two", "tu_none", "tu_one")
        assert [t["turnId"] for t in turns] == ["tu_two", "tu_one"]
        (new,), (changed,) = turns[0]["items"], turns[1]["items"]
        assert (new["documentId"], new["made"], new["number"], new["title"]) == (made, True, 1, "Fee note")
        assert (new["undo"]["ok"], new["undo"]["code"]) == (False, "made")
        assert (changed["documentId"], changed["made"], changed["number"]) == (doc, False, 0), other
        assert (changed["version"], changed["line"]) == (last["version"], "1 part changed")
        assert (changed["undone"], changed["leftovers"], changed["kind"]) == (False, [], "document")
        assert changed["undo"]["ok"] is True


async def test_a_replys_changes_show_each_part_before_and_after(client: Client) -> None:
    """A part the reply added and took away again is not listed, nor one only the person typed in."""
    async with client() as c:
        doc, revision, (cash, education, closing) = await memo(c)
        ops = [
            _swap(cash, "Cash is 3%."),
            {"op": "delete", "id": education},
            {"op": "insert", "after": cash, "piece": text("Fees are 1%.")},
            {"op": "insert", "after": closing, "piece": text("Passing.")},
        ]
        first = await edited(c, doc, ops, base=revision, turn="tu_one")
        fees, passing = first["changed"][2], first["changed"][3]
        more = [
            {"op": "delete", "id": passing},
            _swap(fees, "Fees are 2%."),
            {"op": "move", "id": closing, "after": "start"},
        ]
        second = await edited(c, doc, more, base=first["revision"], turn="tu_one")
        typed = [{"op": "insert", "after": "start", "piece": text("Mine.")}]
        await edited(c, doc, typed, base=second["revision"])

        answer = await _changes(c, doc, "tu_one")
        rows = _rows(answer)
        assert answer["version"] == second["version"]
        assert set(rows) == {cash, education, fees, closing}, rows
        assert rows[cash][0] == "changed" and rows[cash][2] == "Cash is 3%."
        assert rows[education][0] == "removed" and rows[education][1] is not None and rows[education][2] is None
        assert rows[fees] == ("added", None, "Fees are 2%.")
        assert rows[closing][0] == "moved" and rows[closing][1] == rows[closing][2]


async def test_the_page_a_fact_the_look_and_columns_are_shown_as_changes(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        columns = {"kind": "columns", "parts": [[text("Left.")], [text("Right.")]]}
        ops = [
            {"op": "setPage", "page": {"size": "Letter"}},
            {"op": "setField", "name": "rate", "value": "4.1%", "label": "Rate", "type": "text"},
            {"op": "setTheme", "theme": {"textSize": 12}},
            {"op": "insert", "after": cash, "piece": columns},
        ]
        saved = await edited(c, doc, ops, base=revision, turn="tu_one")
        rows = {x["pieceId"]: x for x in (await _changes(c, doc, "tu_one"))["changes"]}
        assert rows["page"]["change"] == "changed"
        assert (rows["page"]["before"]["page"]["size"], rows["page"]["after"]["page"]["size"]) == ("A4", "Letter")
        assert (rows["field.rate"]["change"], rows["field.rate"]["after"]["value"]) == ("added", "4.1%")
        assert rows["theme"]["after"]["theme"]["textSize"] == 12
        block = next(i for i in saved["ids"] if i in rows and rows[i]["after"]["kind"] == "columns")
        inside = [x["after"] for x in rows.values() if x["after"].get("parent") == block]
        assert sorted((p["column"], p["text"]) for p in inside) == [(0, "Left."), (1, "Right.")]
