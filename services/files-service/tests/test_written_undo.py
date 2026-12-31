# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Undo of what one reply wrote. By failure mode: another caller, or a service, undoing it; words a person typed
overwritten; something the reply did not write taken back; a part not coming back, or coming back somewhere else; two
presses writing two versions;
an Undo pressed by mistake lost for good; a later save joining the undo; a picture or a source coming back unchecked;
the reply
that made a document emptying it."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, filed, memo, picture, read, slide, text
from tests.test_written_access import MAKER, _said, _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_export import _service  # pyright: ignore[reportPrivateUsage]
from tests.test_written_storage import _rows  # pyright: ignore[reportPrivateUsage]

client = test_api.client

HEAD = {"left": [[{"kind": "text", "text": "Harbor"}]]}


async def _undo(c: httpx.AsyncClient, doc: str, turn: str, base: int, headers: dict[str, str] = OPS) -> httpx.Response:
    return await c.post(f"{WRITTEN}/{doc}/turns/{turn}/undo", json={"baseRevision": base}, headers=headers)


async def _redo(c: httpx.AsyncClient, doc: str, turn: str, base: int, headers: dict[str, str] = OPS) -> httpx.Response:
    return await c.post(f"{WRITTEN}/{doc}/turns/{turn}/redo", json={"baseRevision": base}, headers=headers)


async def _redone(c: httpx.AsyncClient, doc: str, turn: str, base: int) -> dict[str, Any]:
    r = await _redo(c, doc, turn, base)
    assert r.status_code == 200, f"POST redo answered {r.status_code}: {r.text[:300]}"
    return _data(r)


async def _undone(c: httpx.AsyncClient, doc: str, turn: str, base: int) -> dict[str, Any]:
    r = await _undo(c, doc, turn, base)
    assert r.status_code == 200, f"POST undo answered {r.status_code}: {r.text[:300]}"
    return _data(r)


async def _card(c: httpx.AsyncClient, turn: str) -> dict[str, Any]:
    r = await c.get(f"{WRITTEN}/turns", params={"ids": turn}, headers=OPS)
    return _data(r)["turns"][0]["items"][0]


def _refused(r: httpx.Response) -> tuple[int, str, str]:
    error = cast(dict[str, Any], r.json()["error"])
    details = cast(dict[str, Any], error.get("details") or {})
    return r.status_code, str(error["code"]), str(details.get("reason", ""))


def _swap(part: str, words: str) -> dict[str, Any]:
    return {"op": "replace", "id": part, "piece": text(words)}


def _content(item: dict[str, Any]) -> tuple[Any, ...]:
    """What a person reads of an item: everything but its numbers and times."""
    return tuple(item[key] for key in ("pieces", "page", "fields", "theme", "sources"))


async def _replied(c: httpx.AsyncClient) -> tuple[str, int, list[str]]:
    """A memo whose first paragraph one reply, `tu_one`, rewrote."""
    doc, revision, held = await memo(c)
    saved = await edited(c, doc, [_swap(held[0], "Cash is 3%.")], base=revision, turn="tu_one")
    return doc, saved["revision"], held


async def test_nobody_but_its_maker_undoes_a_reply_and_no_service_does(client: Client, tenant: str) -> None:
    """The maker's own acting token is refused too: Undo is a press by the person."""
    async with client() as c:
        doc, revision, _ = await _replied(c)
        acting = [await _service(tenant), await _service(tenant, name="tools"), await _service(tenant, email=None)]
        assert [(await _undo(c, doc, "tu_one", revision, h)).status_code for h in acting] == [403] * 3
        for email, role in (("lena@harborpine.example", "builder"), ("maya@harborpine.example", "admin")):
            _signed_as(c, tenant, email=email, role=role)
            assert _said(await _undo(c, doc, "tu_one", revision)) == (404, "not_found")
            own = (await create(c, [text("Fees.")]))["id"]
            assert _said(await _undo(c, own, "tu_one", 1)) == (404, "not_found")
        _signed_as(c, tenant, email=MAKER, role="custom_reader", cells=[("written", "view", "own")])
        assert (await _undo(c, doc, "tu_one", revision)).status_code == 403
        _signed_as(c, tenant, email=MAKER, key=True)
        assert (await _undo(c, doc, "tu_one", revision)).status_code == 403
        _signed_as(c, tenant, email=MAKER)
        assert (await read(c, doc))["revision"] == revision, "nothing was written"


async def test_words_a_person_typed_are_never_taken_back(client: Client) -> None:
    """Typed after the reply, or between two of its writes."""
    async with client() as c:
        doc, revision, (cash, education, _) = await _replied(c)
        typed = await edited(c, doc, [_swap(cash, "Cash is 5%.")], base=revision)
        assert (await _card(c, "tu_one"))["undo"]["code"] == "changed_since"
        refused = await _undo(c, doc, "tu_one", typed["revision"])
        assert _refused(refused) == (409, "changed_since", "edited")
        details = refused.json()["error"]["details"]
        assert details["revision"] == typed["revision"]
        assert [p["text"] for p in details["pieces"]] == ["Cash is 5%."]

        one = await edited(c, doc, [_swap(education, "One child.")], base=typed["revision"], turn="tu_two")
        mine = await edited(c, doc, [_swap(education, "Mine.")], base=one["revision"])
        two = await edited(c, doc, [_swap(education, "Three children.")], base=mine["revision"], turn="tu_two")
        between = await _undo(c, doc, "tu_two", two["revision"])
        assert _refused(between) == (409, "changed_since", "edited")
        assert (await read(c, doc))["revision"] == two["revision"]


async def test_a_later_reply_on_the_same_words_is_said_to_be_that(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await _replied(c)
        later = await edited(c, doc, [_swap(cash, "Cash is 9%.")], base=revision, turn="tu_two")
        assert _refused(await _undo(c, doc, "tu_one", later["revision"])) == (409, "changed_since", "later_change")
        first = await _undone(c, doc, "tu_two", later["revision"])
        assert (await _undone(c, doc, "tu_one", first["revision"]))["undone"]


async def _offer(c: httpx.AsyncClient, doc: str, turn: str, press: str = "undo") -> tuple[str | None, str | None]:
    """Why the card says `press` is off, and the reply it says to undo first; the changes read says the same."""
    said = (await _card(c, turn))[press]
    assert _data(await c.get(f"{WRITTEN}/{doc}/turns/{turn}/changes", headers=OPS))[press] == said
    return said["code"], said.get("laterTurnId")


async def test_the_reads_point_to_the_later_reply_to_undo_first(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await _replied(c)
        two = await edited(c, doc, [_swap(cash, "Cash is 9%.")], base=revision, turn="tu_two")
        three = await edited(c, doc, [_swap(cash, "Cash is 7%.")], base=two["revision"], turn="tu_three")
        assert await _offer(c, doc, "tu_one") == ("changed_since", "tu_three")
        assert await _offer(c, doc, "tu_two") == ("changed_since", "tu_three")
        assert await _offer(c, doc, "tu_three") == (None, None)
        # A later reply that was undone is no longer in the way, and does not count as someone's edit.
        back = await _undone(c, doc, "tu_three", three["revision"])
        assert await _offer(c, doc, "tu_one") == ("changed_since", "tu_two")
        assert _refused(await _undo(c, doc, "tu_one", back["revision"])) == (409, "changed_since", "later_change")
        # Redo: a reply made after the undo is the one to undo first.
        back = await _undone(c, doc, "tu_two", back["revision"])
        back = await _undone(c, doc, "tu_one", back["revision"])
        four = await edited(c, doc, [_swap(cash, "Cash is 1%.")], base=back["revision"], turn="tu_four")
        assert await _offer(c, doc, "tu_one", "redo") == ("changed_since", "tu_four")
        assert _refused(await _redo(c, doc, "tu_one", four["revision"])) == (409, "changed_since", "later_change")


async def test_no_reply_is_pointed_to_when_undoing_it_would_not_be_enough(client: Client) -> None:
    """A person typed over the same words, or over other words of the later reply, which then cannot be undone."""
    async with client() as c:
        doc, revision, (cash, education, _) = await _replied(c)
        both = [_swap(cash, "Cash is 9%."), _swap(education, "One child.")]
        two = await edited(c, doc, both, base=revision, turn="tu_two")
        assert await _offer(c, doc, "tu_one") == ("changed_since", "tu_two")
        typed = await edited(c, doc, [_swap(education, "Mine.")], base=two["revision"])
        assert await _offer(c, doc, "tu_one") == ("changed_since", None)
        assert _refused(await _undo(c, doc, "tu_one", typed["revision"])) == (409, "changed_since", "edited")
        # Two replies that wrote one part turn and turn about: neither can be undone, so neither is named. Each
        # has a name of its own here, since a reply's card covers every item it wrote.
        doc, revision, (cash, _, _) = await memo(c)
        for turn, words in (("tu_a", "Cash is 3%."), ("tu_b", "Cash is 9%."), ("tu_a", "Cash is 4%.")):
            revision = (await edited(c, doc, [_swap(cash, words)], base=revision, turn=turn))["revision"]
        for turn in ("tu_a", "tu_b"):
            assert await _offer(c, doc, turn) == ("changed_since", None)
            assert _refused(await _undo(c, doc, turn, revision)) == (409, "changed_since", "edited")


async def test_what_the_reply_did_not_write_stays(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, education, closing) = await _replied(c)
        more = [_swap(education, "Mine."), {"op": "insert", "after": closing, "piece": text("Also mine.")}]
        typed = await edited(c, doc, more, base=revision)
        assert (await _card(c, "tu_one"))["undo"]["ok"]
        undone = await _undone(c, doc, "tu_one", typed["revision"])
        assert (undone["changed"], undone["others"]) == ([cash], [])
        now = [p["text"] for p in (await read(c, doc))["pieces"]]
        assert now[1:] == ["Mine.", (await read(c, doc, revision=1))["pieces"][2]["text"], "Also mine."]
        assert now[0].startswith("Cash is 18%")


async def test_after_undo_the_parts_read_as_before_and_stand_where_they_did(client: Client) -> None:
    """One reply rewrites, adds, removes and moves parts, takes away a block of columns and the cover, adds other
    columns, sets the page, the running lines, the look and facts, and names a source."""
    cover = {"kind": "cover", "title": "Annual review"}
    columns = {"kind": "columns", "parts": [[text("Left.")], [text("Right."), text("Lower.")]]}
    async with client() as c:
        made = await create(c, [cover, text("A"), columns, text("B"), text("C"), text("D")])
        doc, ids = made["id"], [p["id"] for p in made["pieces"]]
        front, a, block, _, _, _, b, cc, d = ids
        source = [{"id": "src_1", "kind": "app", "label": "Policy", "recordId": "rec_1"}]
        first = [_swap(cc, "C, sourced."), {"op": "setField", "name": "client", "value": "Alder"}]
        start = await edit(c, doc, first, base=made["revision"], sources=source)
        before = await read(c, doc)
        ops = [
            _swap(a, "A again."),
            _swap(cc, "C again."),
            {"op": "delete", "id": block},
            {"op": "delete", "id": front},
            {"op": "delete", "id": b},
            {"op": "move", "id": d, "after": "start"},
            {"op": "insert", "after": cc, "piece": {"kind": "columns", "parts": [[text("New.")], [text("Too.")]]}},
            {"op": "setPage", "page": {"size": "Letter", "margins": {"left": 30}, "header": HEAD, "footer": HEAD}},
            {"op": "setTheme", "theme": {"textSize": 12, "colors": {"brand": "7A1F1F"}}},
            {"op": "setField", "name": "client", "value": "Harbor"},
            {"op": "setField", "name": "amount", "value": "4800", "label": "Loan amount"},
        ]
        second = {**source[0], "id": "src_2", "recordId": "rec_2"}
        replied = await edit(
            c,
            doc,
            ops,
            base=_data(start)["revision"],
            turn="tu_one",
            sources=[second],
        )
        assert replied.status_code == 200, replied.text[:300]
        undone = await _undone(c, doc, "tu_one", _data(replied)["revision"])
        after = await read(c, doc)
        assert _content(after) == _content(before)
        assert undone["ids"] == [p["id"] for p in before["pieces"]]
        assert after["version"] == _data(replied)["version"] + 1
        redone = await _redone(c, doc, "tu_one", undone["revision"])
        assert (redone["undone"], redone["ids"]) == (False, _data(replied)["ids"])
        assert _content(await read(c, doc)) == _content(await read(c, doc, revision=_data(replied)["revision"]))
        await _undone(c, doc, "tu_one", redone["revision"])
        assert _content(await read(c, doc)) == _content(before)


async def test_one_press_or_two_at_once_write_one_version(client: Client) -> None:
    async with client() as c:
        doc, revision, _ = await _replied(c)
        both = await asyncio.gather(_undo(c, doc, "tu_one", revision), _undo(c, doc, "tu_one", revision))
        assert [r.status_code for r in both] == [200, 200], [r.text[:200] for r in both]
        assert [_data(r)["undone"] for r in both] == [True, True]
        again = await _undone(c, doc, "tu_one", revision)
        assert again["changed"] == [] and {_data(r)["version"] for r in both} == {again["version"]}
        assert (await read(c, doc))["revision"] == revision + 1
        card = await _card(c, "tu_one")
        assert (card["undone"], card["undo"]["ok"], card["undo"]["code"]) == (True, False, "undone")


async def test_a_reply_writing_again_opens_its_own_version_and_is_undone_for_that(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        doc, revision, (cash, education, _) = await _replied(c)
        first = await _undone(c, doc, "tu_one", revision)
        more = await edited(c, doc, [_swap(education, "Again.")], base=first["revision"], turn="tu_one")
        assert more["version"] == first["version"] + 1
        assert (await _card(c, "tu_one"))["undo"]["ok"]
        second = await _undone(c, doc, "tu_one", more["revision"])
        assert second["changed"] == [education]
        words = [p["text"] for p in (await read(c, doc))["pieces"]]
        assert words[0].startswith("Cash is 18%") and words[1] != "Again."
    kinds = {r["number"]: r["author_kind"] for r in await _rows(engine, tenant, "written_versions", doc)}
    assert list(kinds.values()).count("undo") == 2, kinds
    assert cash


async def test_a_picture_comes_back_only_if_it_may_still_be_read(client: Client, tenant: str) -> None:
    """And an undo never lowers how sensitive the item is."""
    async with client() as c:
        logo = await picture(c)
        secret = await picture(c, sensitivity="restricted")
        made = await create(c, [{"kind": "image", "fileId": logo, "alt": "Logo"}, text("Fees.")])
        doc, image, words = made["id"], *(p["id"] for p in made["pieces"])
        added = {"op": "insert", "after": words, "piece": {"kind": "image", "fileId": secret, "alt": "Chart"}}
        one = await edited(c, doc, [added], base=made["revision"], turn="tu_add")
        undone = await _undone(c, doc, "tu_add", one["revision"])
        assert (await filed(c, tenant, doc))["sensitivity"] == "restricted"
        cut = await edited(c, doc, [{"op": "delete", "id": image}], base=undone["revision"], turn="tu_cut")
        assert (await c.delete(f"/v1/files/{logo}", headers=OPS)).status_code == 204
        assert _said(await _undo(c, doc, "tu_cut", cut["revision"])) == (422, "bad_picture")
        assert (await read(c, doc))["revision"] == cut["revision"]


async def test_the_reply_that_made_a_document_is_not_undone(client: Client) -> None:
    async with client() as c:
        body = {"kind": "document", "title": "Note", "turnId": "tu_one", "pieces": [text("Fees.")]}
        doc = _data(await c.post(WRITTEN, json=body, headers=OPS))["id"]
        assert _said(await _undo(c, doc, "tu_one", 1)) == (409, "made")
        assert (await read(c, doc))["revision"] == 1


def _page(**settings: Any) -> dict[str, Any]:
    return {"op": "setPage", "page": settings}


def _look(**settings: Any) -> dict[str, Any]:
    return {"op": "setTheme", "theme": settings}


def _fact(name: str, **given: Any) -> dict[str, Any]:
    return {"op": "setField", "name": name, **given}


async def test_the_page_the_look_and_facts_go_back_setting_by_setting(client: Client) -> None:
    async with client() as c:
        doc, revision, _ = await memo(c)
        ops = [
            _page(size="Letter", margins={"left": 30}),
            _look(textSize=12, colors={"brand": "7A1F1F"}),
            _fact("client", value="Harbor"),
        ]
        replied = await edited(c, doc, ops, base=revision, turn="tu_one")
        # The person sets other settings of the same three things: they stay.
        mine = [
            _page(orientation="landscape"),
            _look(colors={"accent": "112233"}),
            _fact("amount", value="4800"),
            _fact("client", hint="Legal name"),
        ]
        typed = await edited(c, doc, mine, base=replied["revision"])
        assert (await _card(c, "tu_one"))["undo"]["ok"]
        await _undone(c, doc, "tu_one", typed["revision"])
        item = await read(c, doc)
        page = item["page"]
        assert (page["size"], page["orientation"], page["margins"]["left"]) == ("A4", "landscape", 20)
        look = item["theme"]
        assert (look["colors"]["accent"], look["textSize"], look["colors"]["brand"] == "7A1F1F") == (
            "112233",
            11,
            False,
        )
        facts, about = item["fields"], item["fieldInfo"]
        assert facts["amount"] == "4800"
        assert (facts.get("client", ""), about["client"]["hint"]) == ("", "Legal name")


async def test_a_setting_typed_over_refuses_the_whole_undo(client: Client) -> None:
    """After the reply, or between two of its writes of that setting."""
    for between in (False, True):
        async with client() as c:
            doc, revision, (cash, _, _) = await memo(c)
            ops = [_swap(cash, "Cash is 3%."), _page(size="Letter")]
            saved = await edited(c, doc, ops, base=revision, turn="tu_one")
            saved = await edited(c, doc, [_page(size="A4")], base=saved["revision"])
            if between:
                saved = await edited(c, doc, [_page(size="Letter")], base=saved["revision"], turn="tu_one")
            refused = await _undo(c, doc, "tu_one", saved["revision"])
            assert _refused(refused) == (409, "changed_since", "edited"), between
            assert (await read(c, doc))["revision"] == saved["revision"]


async def test_a_reply_on_a_deck_is_undone(client: Client) -> None:
    """A title rewritten, an element added to a slide, a slide added and one taken away."""
    async with client() as c:
        made = await create(c, [slide("Fees", text("Low.")), slide("Risk"), slide("Terms")], kind="deck")
        doc, (fees, _, terms) = made["id"], made["pieces"]
        title, words = (e["id"] for e in fees["elements"])
        before = await read(c, doc)
        ops = [
            {"op": "replace", "id": title, "piece": {"kind": "heading", "level": 1, "text": "Charges"}},
            {"op": "insert", "after": words, "piece": text("Also.")},
            {"op": "insert", "after": fees["id"], "piece": slide("New")},
            {"op": "delete", "id": terms["id"]},
        ]
        replied = await edited(c, doc, ops, base=made["revision"], turn="tu_one")
        await _undone(c, doc, "tu_one", replied["revision"])
        assert (await read(c, doc))["pieces"] == before["pieces"]


async def test_a_part_put_back_stays_below_a_cover_added_since(client: Client) -> None:
    async with client() as c:
        for op in ("delete", "move"):
            made = await create(c, [text("A"), text("B")])
            doc, (a, b) = made["id"], [p["id"] for p in made["pieces"]]
            taken = {"op": "delete", "id": a} if op == "delete" else {"op": "move", "id": a, "after": b}
            replied = await edited(c, doc, [taken], base=made["revision"], turn="tu_one")
            front = {"op": "insert", "after": "start", "piece": {"kind": "cover", "title": "Offer"}}
            typed = await edited(c, doc, [front], base=replied["revision"])
            await _undone(c, doc, "tu_one", typed["revision"])
            shown = [p.get("text") or p["kind"] for p in (await read(c, doc))["pieces"]]
            assert shown == ["cover", "A", "B"], op


async def test_a_sheet_goes_back_whole(client: Client) -> None:
    sheet = {"kind": "sheet", "name": "Fees", "cells": {"A1": "Year", "B1": "87"}}
    async with client() as c:
        made = await create(c, [sheet], kind="sheet")
        doc, part = made["id"], made["pieces"][0]["id"]
        before = await read(c, doc)
        ops = [{"op": "replace", "id": part, "piece": {**sheet, "cells": {"A1": "Year", "B1": "99"}}}]
        replied = await edited(c, doc, ops, base=made["revision"], turn="tu_one")
        await _undone(c, doc, "tu_one", replied["revision"])
        assert (await read(c, doc))["pieces"] == before["pieces"]


async def test_taking_an_undo_back_is_the_persons_own_press(client: Client, engine: AsyncEngine, tenant: str) -> None:
    """Once, by the maker, and recorded as theirs; offered only while the reply stands undone."""
    async with client() as c:
        doc, revision, (cash, _, _) = await _replied(c)
        card = await _card(c, "tu_one")
        assert (card["redo"]["ok"], card["redo"]["code"]) == (False, "not_undone")
        assert (await _redone(c, doc, "tu_one", revision))["revision"] == revision, "never undone: nothing written"
        undone = await _undone(c, doc, "tu_one", revision)
        assert (await _card(c, "tu_one"))["redo"]["ok"]

        acting = [await _service(tenant), await _service(tenant, name="tools"), await _service(tenant, email=None)]
        assert [(await _redo(c, doc, "tu_one", undone["revision"], h)).status_code for h in acting] == [403] * 3
        for email, role in (("lena@harborpine.example", "builder"), ("maya@harborpine.example", "admin")):
            _signed_as(c, tenant, email=email, role=role)
            assert _said(await _redo(c, doc, "tu_one", undone["revision"])) == (404, "not_found")
            own = (await create(c, [text("Fees.")]))["id"]
            assert _said(await _redo(c, own, "tu_one", 1)) == (404, "not_found")
        _signed_as(c, tenant, email=MAKER, role="custom_reader", cells=[("written", "view", "own")])
        assert (await _redo(c, doc, "tu_one", undone["revision"])).status_code == 403
        assert (await _card(c, "tu_one"))["redo"]["code"] == "role_required"
        _signed_as(c, tenant, email=MAKER, key=True)
        assert (await _redo(c, doc, "tu_one", undone["revision"])).status_code == 403
        _signed_as(c, tenant, email=MAKER)

        redone = await _redone(c, doc, "tu_one", undone["revision"])
        assert (redone["undone"], redone["changed"], redone["version"]) == (False, [cash], undone["version"] + 1)
        again = await _redone(c, doc, "tu_one", redone["revision"])
        assert (again["revision"], again["changed"]) == (redone["revision"], [])
        card = await _card(c, "tu_one")
        assert (card["undo"]["ok"], card["redo"]["ok"], card["undone"]) == (True, False, False)
        stored = await _rows(engine, tenant, "written_versions", doc)
        assert [r["author_kind"] for r in stored if r["number"] == redone["version"]] == ["redo"]
        authors = {r["author"] for r in stored if r["number"] in (undone["version"], redone["version"])}
        assert len(authors) == 1


async def test_what_was_typed_since_the_undo_is_never_overwritten(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await _replied(c)
        undone = await _undone(c, doc, "tu_one", revision)
        typed = await edited(c, doc, [_swap(cash, "Mine.")], base=undone["revision"])
        card = await _card(c, "tu_one")
        assert (card["redo"]["ok"], card["redo"]["code"]) == (False, "changed_since")
        assert _refused(await _redo(c, doc, "tu_one", typed["revision"])) == (409, "changed_since", "edited")
        assert (await read(c, doc))["pieces"][0]["text"] == "Mine."
        # The reply writing again after the undo is offered Undo, and the old Undo is no longer there to take back.
        more = await edited(c, doc, [_swap(cash, "Cash is 7%.")], base=typed["revision"], turn="tu_one")
        card = await _card(c, "tu_one")
        assert (card["undo"]["ok"], card["redo"]["code"]) == (True, "not_undone")
        assert (await _redone(c, doc, "tu_one", more["revision"]))["revision"] == more["revision"]


async def test_an_edit_made_before_the_undo_meets_the_settings_it_put_back(client: Client) -> None:
    """The person's editor still holds the revision the reply left. The same setting is refused, another is saved."""
    async with client() as c:
        doc, revision, _ = await memo(c)
        ops = [
            _page(size="Letter", margins={"left": 30}),
            _look(textSize=12, colors={"brand": "7A1F1F"}),
            _fact("client", value="Harbor"),
        ]
        replied = await edited(c, doc, ops, base=revision, turn="tu_one")
        held = replied["revision"]
        undone = await _undone(c, doc, "tu_one", held)
        same = [
            _page(size="A4"),
            _page(margins={"right": 25}),
            _look(textSize=10),
            _look(colors={"brand": "112233"}),
            {"op": "setTheme", "theme": None},
            _fact("client", hint="Legal name"),
        ]
        for op in same:
            assert _said(await edit(c, doc, [op], base=held)) == (409, "stale_piece"), op
        assert (await read(c, doc))["revision"] == undone["revision"]
        others = [_page(orientation="landscape"), _look(colors={"accent": "112233"}), _fact("amount", value="1")]
        for op in others:
            held_now = await edit(c, doc, [op], base=held)
            assert held_now.status_code == 200, (op, held_now.text[:200])


async def test_an_undo_pressed_while_an_older_screen_waits(client: Client) -> None:
    """The Undo comes from a screen that has not seen the person's later setting: another setting stays and is named,
    the same one refuses it."""
    async with client() as c:
        for mine, refused in ((_page(orientation="landscape"), False), (_page(size="Legal"), True)):
            doc, revision, _ = await memo(c)
            replied = await edited(c, doc, [_page(size="Letter")], base=revision, turn="tu_one")
            await edited(c, doc, [mine], base=replied["revision"])
            answer = await _undo(c, doc, "tu_one", replied["revision"])
            if refused:
                assert _refused(answer) == (409, "changed_since", "edited")
            else:
                page = (await read(c, doc))["page"]
                assert answer.status_code == 200, answer.text[:200]
                assert ("page" in _data(answer)["others"], page["size"], page["orientation"]) == (
                    True,
                    "A4",
                    "landscape",
                )


async def test_undo_and_redo_name_what_changed_in_the_order_it_stands(client: Client) -> None:
    """Parts in the document's order, the removed ones as they stood, then the settings by name."""
    async with client() as c:
        made = await create(c, [text(w) for w in ("A", "B", "C", "D", "E", "F", "G")])
        doc, ids = made["id"], [p["id"] for p in made["pieces"]]
        a, b, cc, d, e, f, g = ids
        ops = [
            _fact("zed", value="1"),
            _swap(g, "g"),
            _look(textSize=12),
            _swap(e, "e"),
            {"op": "delete", "id": f},
            _swap(cc, "c"),
            {"op": "delete", "id": b},
            _page(size="Letter"),
            _swap(d, "d"),
            _fact("amount", value="2"),
            _swap(a, "a"),
        ]
        replied = await edited(c, doc, ops, base=made["revision"], turn="tu_one")
        settings = ["field.amount", "field.zed", "page", "theme"]
        undone = await _undone(c, doc, "tu_one", replied["revision"])
        assert undone["changed"] == [a, b, cc, d, e, f, g, *settings]
        redone = await _redone(c, doc, "tu_one", undone["revision"])
        assert redone["changed"] == [a, cc, d, e, g, b, f, *settings]
