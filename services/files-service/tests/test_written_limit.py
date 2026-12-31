# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A reply about a chosen part (`onlyPieces`, `onlyAfter`), judged on the result of its save. By failure mode: another
part rewritten, moved, removed or added away from it; a fact, the look, the page or another part's sources changed; the
person's own typing counted as the reply's; the reply held back from the part it added itself."""

from __future__ import annotations

import time
from typing import Any, cast

import httpx

from ops_contracts import pieces as p
from ops_files.written_edits import Edited
from ops_files.written_limit import outside
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edited, memo, read, text

client = test_api.client

SOURCE = {"id": "src_1", "kind": "app", "label": "Policy", "recordId": "rec_1"}


async def _held(
    c: httpx.AsyncClient,
    doc: str,
    ops: list[dict[str, Any]],
    base: int,
    *,
    only: list[str] | None = None,
    after: str | None = None,
    turn: str = "tu_limit",
    **more: Any,
) -> httpx.Response:
    limit = {"onlyPieces": only} if after is None else {"onlyAfter": after}
    body = {"baseRevision": base, "ops": ops, "turnId": turn, **limit, **more}
    return await c.post(f"{WRITTEN}/{doc}/edits", json=body, headers=OPS)


def _outside(r: httpx.Response) -> list[str]:
    assert r.status_code == 422, f"the edit answered {r.status_code}: {r.text[:300]}"
    error = cast(dict[str, Any], r.json()["error"])
    assert error["code"] == "outside_choice", r.text[:300]
    return cast(str, error["details"]["piece"]).split(", ")


def _swap(part: str, words: str) -> dict[str, Any]:
    return {"op": "replace", "id": part, "piece": text(words)}


def _add(after: str, words: str) -> dict[str, Any]:
    return {"op": "insert", "after": after, "piece": text(words)}


def _words(item: dict[str, Any]) -> list[str]:
    return [p.get("text", p["kind"]) for p in item["pieces"]]


async def test_a_reply_about_one_part_may_write_that_part_and_beside_it_only(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, education, last) = await memo(c)
        for ops, outside in (
            ([_swap(education, "Other.")], [education]),
            ([_swap(cash, "Mine."), {"op": "delete", "id": last}], [last]),
            ([{"op": "move", "id": cash, "after": last}], [cash]),
            ([{"op": "move", "id": last, "after": "start"}], [last]),
        ):
            assert _outside(await _held(c, doc, ops, revision, only=[cash])) == outside, ops
        # An insert away from the part is named by the id the server gave it, so only its being refused is pinned.
        assert _outside(await _held(c, doc, [_add(last, "Far.")], revision, only=[cash]))
        kept = await read(c, doc)
        r = await _held(c, doc, [_swap(cash, "Cash is 3%."), _add(cash, "And why.")], revision, only=[cash])
        assert r.status_code == 200, r.text[:300]
        after = await read(c, doc)
        both = [{"op": "delete", "id": cash}, _add("start", "Anew.")]
        swapped = await _held(c, doc, both, after["revision"], only=[cash], turn="tu_other")
        assert swapped.status_code == 200, swapped.text[:300]
        told = await _held(c, doc, [_swap(education, "Other.")], after["revision"] + 1, only=["pc_gone"])
    assert kept["revision"] == revision
    assert _words(after)[:2] == ["Cash is 3%.", "And why."]
    assert _outside(told) == [education]
    message = told.json()["error"]["message"]
    assert "pc_gone" in message and education in message and "Nothing was saved" in message


async def test_a_reply_about_one_part_leaves_the_facts_the_look_the_page_and_other_sources(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, education, _) = await memo(c)
        for op, named in (
            ({"op": "setField", "name": "client", "value": "Alder"}, "field.client"),
            ({"op": "setTheme", "theme": {"textSize": 12}}, "theme"),
            ({"op": "setPage", "page": {"size": "Letter"}}, "page"),
        ):
            assert _outside(await _held(c, doc, [op], revision, only=[cash])) == [named]
        # A source on the part it may write is its own; the same words with a source on another part is a change there.
        cited = await _held(c, doc, [_swap(cash, "Cash is 3%.")], revision, only=[cash], sources=[SOURCE])
        assert cited.status_code == 200, cited.text[:300]
        now = await read(c, doc)
        same = _swap(education, cast(str, now["pieces"][1]["text"]))
        ops = [_swap(cash, "Cash is 4%."), same]
        marked = await _held(c, doc, ops, now["revision"], only=[cash], turn="tu_two", sources=[SOURCE])
    assert _outside(marked) == [education]


async def test_what_the_person_typed_since_is_never_counted_as_the_replys(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, education, last) = await memo(c)
        opened = await edited(c, doc, [_swap(last, "Typed once.")], base=revision, sitting="s1")
        seen = opened["revision"]
        # After the reply read the item: more of the same sitting, an empty paragraph among it, then another sitting.
        more = await edited(c, doc, [_add(education, ""), _swap(last, "Typed twice.")], base=seen, sitting="s1")
        await edited(c, doc, [_swap(education, "Typed elsewhere.")], base=more["revision"], sitting="s2")
        r = await _held(c, doc, [_swap(cash, "Cash is 3%.")], seen, only=[cash])
        after = await read(c, doc)
    assert r.status_code == 200, r.text[:300]
    assert _words(after) == ["Cash is 3%.", "Typed elsewhere.", "", "Typed twice."]


async def test_a_reply_may_write_again_what_it_added_itself(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        r = await _held(c, doc, [_add(cash, "One.")], revision, only=[cash])
        assert r.status_code == 200, r.text[:300]
        first = _data(r)
        (added,) = first["changed"]
        again = await _held(c, doc, [_swap(added, "One, better."), _add(added, "Two.")], first["revision"], only=[cash])
        assert again.status_code == 200, again.text[:300]
        # Another reply chose the same part: what the first added is not its own.
        other = await _held(c, doc, [_swap(added, "Taken.")], _data(again)["revision"], only=[cash], turn="tu_two")
    assert _outside(other) == [added]


async def test_new_after_a_part_means_directly_after_it_and_the_part_stays(client: Client) -> None:
    async with client() as c:
        doc, revision, (cash, education, last) = await memo(c)
        assert _outside(await _held(c, doc, [_swap(cash, "Rewritten.")], revision, after=cash)) == [cash]
        assert _outside(await _held(c, doc, [_add(education, "Lower.")], revision, after=cash))
        r = await _held(c, doc, [_add(cash, "One.")], revision, after=cash)
        assert r.status_code == 200, r.text[:300]
        (one,) = _data(r)["changed"]
        two = await _held(c, doc, [_add(one, "Two.")], _data(r)["revision"], after=cash)
        assert two.status_code == 200, two.text[:300]
        after = await read(c, doc)
    assert [p["id"] for p in after["pieces"]][:3] == [cash, one, after["pieces"][2]["id"]]
    assert _words(after)[1:3] == ["One.", "Two."]
    assert [p["id"] for p in after["pieces"]][3:] == [education, last]


async def test_chosen_columns_take_their_parts_and_a_part_in_them_only_itself(client: Client) -> None:
    async with client() as c:
        columns = {"kind": "columns", "parts": [[text("Left.")], [text("Right."), text("Lower.")]]}
        made = await create(c, [text("Above."), columns])
        doc, revision = made["id"], made["revision"]
        ids = {p.get("text", p["kind"]): p["id"] for p in made["pieces"]}
        above, block, right, lower = ids["Above."], ids["columns"], ids["Right."], ids["Lower."]
        assert _outside(await _held(c, doc, [_swap(lower, "No.")], revision, only=[right])) == [lower]
        out = [{"op": "move", "id": right, "after": above}]
        assert _outside(await _held(c, doc, out, revision, only=[right])) == [right]
        widths = {"op": "replace", "id": block, "piece": {"kind": "columns", "attrs": {"widths": [60, 40]}}}
        assert _outside(await _held(c, doc, [widths], revision, only=[right])) == [block]
        r = await _held(c, doc, [widths, _swap(lower, "Yes.")], revision, only=[block])
        answer = await c.get(f"{WRITTEN}/{doc}", headers=OPS)
    assert r.status_code == 200, r.text[:300]
    assert "Yes." in _words(_data(answer))


def test_judging_thousands_of_new_parts_takes_seconds_at_most() -> None:
    made = p.PIECES.validate_python([{"id": f"pc_{n}", "kind": "text", "text": "x"} for n in range(5000)])
    old, new = made[:2500], made[2500:]
    before, after = Edited(old, p.PageSettings()), Edited([*old, *new], p.PageSettings())
    start = time.perf_counter()
    found = outside(before, after, only_pieces=None, only_after="pc_0", added=[], sources=([], []))
    assert time.perf_counter() - start < 5, "the service answers nobody while this runs"
    assert found == [x.id for x in new], "none of them is right after the chosen part"
