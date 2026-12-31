# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Parts side by side in two or three columns. By failure mode: a picture inside the columns that skips the picture
check; a kind that may not stand in a column getting in; column parts the store drops or leaves in the wrong column;
a save that pulls a part out of its column; a deleted block leaving parts behind, or taking one typed in since; the
ids read out of page order; a document without columns reading differently."""

from __future__ import annotations

from typing import Any

from tests import test_api
from tests.test_api import OPS, Client  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, filed, picture, read, text
from tests.test_written_access import _private, _said, _signed_as  # pyright: ignore[reportPrivateUsage]

client = test_api.client


def columns(*cols: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    return {"kind": "columns", "parts": list(cols), **more}


def image(file_id: str) -> dict[str, Any]:
    return {"kind": "image", "fileId": file_id, "alt": "Branch"}


def insert(after: str, piece: dict[str, Any], **where: Any) -> dict[str, Any]:
    return {"op": "insert", "after": after, "piece": piece, **where}


def move(part: str, after: str, **where: Any) -> dict[str, Any]:
    return {"op": "move", "id": part, "after": after, **where}


def layout(item: dict[str, Any]) -> list[tuple[str, int | None]]:
    """Each part as its words and its column, in the order read."""
    return [(p.get("text") or p["kind"], p.get("column")) for p in item["pieces"]]


def ids(item: dict[str, Any]) -> dict[str, str]:
    return {p.get("text") or p["kind"]: p["id"] for p in item["pieces"]}


async def _two(c: Any) -> tuple[str, int, dict[str, str]]:
    """Above, two columns holding A then B and C, below."""
    pieces = [text("Above"), columns([text("A")], [text("B"), text("C")]), text("Below")]
    made = await create(c, pieces)
    return made["id"], made["revision"], ids(made)


async def test_a_picture_in_a_column_is_checked_as_any_other(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        theirs = (await _private(c))["file"]["id"]
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        made = await create(c, [text("Words")])
        piece = columns([text("A")], [image(theirs)])
        body = {"kind": "document", "title": "Offer", "pieces": [piece]}
        assert _said(await c.post(WRITTEN, json=body, headers=OPS)) == (422, "bad_picture")
        put_in = await edit(c, made["id"], [insert("start", piece)], base=made["revision"])
        assert _said(put_in) == (422, "bad_picture")
        assert (await read(c, made["id"]))["revision"] == made["revision"], "nothing is saved"


async def test_a_restricted_picture_in_a_column_restricts_the_item(client: Client, tenant: str) -> None:
    async with client() as c:
        secret = await picture(c, sensitivity="restricted")
        made = await create(c, [columns([text("A")], [image(secret)])])
        assert (await filed(c, tenant, made["id"]))["sensitivity"] == "restricted"


async def test_only_words_charts_and_pictures_stand_in_a_column(client: Client) -> None:
    async with client() as c:
        doc, seen, part = await _two(c)
        table = {"kind": "table", "columns": ["A"], "rows": [["1"]]}
        note = {**text("Note"), "attrs": {"style": "callout"}}
        made = await edited(c, doc, [insert(part["Below"], {"kind": "pageBreak"})], base=seen)
        brk, seen = made["changed"][0], made["revision"]
        refused: dict[str, list[dict[str, Any]]] = {
            "a table inserted beside a column part": [insert(part["A"], table)],
            "columns inside columns": [insert(part["A"], columns([], []))],
            "a page break moved in": [move(brk, part["A"])],
            "columns inserted in a column by place": [
                insert("start", columns([], []), parent=part["columns"], column=0)
            ],
            "a place named with another anchor": [insert(part["A"], text("X"), parent=part["columns"], column=0)],
            "a callout": [insert(part["A"], note)],
            "a part turned into a table": [{"op": "replace", "id": part["A"], "piece": table}],
            "a part turned into a callout": [{"op": "replace", "id": part["A"], "piece": note}],
            "one column": [insert("start", columns([]))],
            "four columns": [insert("start", columns([], [], [], []))],
            "a narrow column": [insert("start", columns([], [], attrs={"widths": [85, 15]}))],
            "widths short of the page": [insert("start", columns([], [], attrs={"widths": [40, 40]}))],
            "an eleventh part": [insert(part["A"], text(f"more {n}")) for n in range(10)],
            "a column the block does not have": [insert("start", text("X"), parent=part["columns"], column=2)],
        }
        for why, ops in refused.items():
            r = await edit(c, doc, ops, base=seen)
            assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), f"{why}: {r.text[:200]}"
        body = {"kind": "document", "title": "Offer", "pieces": [columns([table], [])]}
        assert _said(await c.post(WRITTEN, json=body, headers=OPS)) == (422, "invalid_piece")


async def test_column_parts_are_kept_and_read_in_page_order(client: Client) -> None:
    async with client() as c:
        doc, seen, part = await _two(c)
        first = await read(c, doc)
        order = [("Above", None), ("columns", None), ("A", 0), ("B", 1), ("C", 1), ("Below", None)]
        assert layout(first) == order
        block = first["pieces"][1]
        assert {p.get("parent") for p in first["pieces"][2:5]} == {block["id"]}
        assert "parts" not in block

        ops = [
            insert(part["A"], text("after A")),
            insert(part["B"], text("after B")),
            insert(part["columns"], text("after the block")),
            insert("start", text("top of 1"), parent=part["columns"], column=1),
        ]
        saved = await edited(c, doc, ops, base=seen)
        assert len(saved["changed"]) == 4
        expected = [
            ("Above", None), ("columns", None), ("A", 0), ("after A", 0), ("top of 1", 1), ("B", 1),
            ("after B", 1), ("C", 1), ("after the block", None), ("Below", None),
        ]  # fmt: skip
        item = await read(c, doc)
        assert layout(item) == expected
        assert saved["ids"] == [p["id"] for p in item["pieces"]]
        # A save that does not touch them leaves them all there.
        await edited(c, doc, [{"op": "delete", "id": part["Above"]}], base=saved["revision"])
        assert layout(await read(c, doc)) == expected[1:]


async def test_a_part_moved_between_columns_stays_moved(client: Client) -> None:
    async with client() as c:
        doc, seen, part = await _two(c)
        saved = await edited(c, doc, [move(part["A"], part["B"])], base=seen)
        assert layout(await read(c, doc))[1:5] == [("columns", None), ("B", 1), ("A", 1), ("C", 1)]
        ops = [move(part["C"], "start", parent=part["columns"], column=0)]
        saved = await edited(c, doc, ops, base=saved["revision"])
        assert layout(await read(c, doc))[1:5] == [("columns", None), ("C", 0), ("B", 1), ("A", 1)]
        await edited(c, doc, [move(part["B"], part["Below"])], base=saved["revision"])
        assert layout(await read(c, doc))[1:] == [
            ("columns", None), ("C", 0), ("A", 1), ("Below", None), ("B", None),
        ]  # fmt: skip
        # Twice in one stretch of typing: the row of the version still open is written over, column and all.
        rev = (await read(c, doc))["revision"]
        for target in (0, 1):
            ops = [move(part["A"], "start", parent=part["columns"], column=target)]
            rev = (await edited(c, doc, ops, base=rev, sitting="sit_typing"))["revision"]
        assert layout(await read(c, doc))[1:4] == [("columns", None), ("C", 0), ("A", 1)]


async def test_typing_in_a_column_part_leaves_it_in_its_column(client: Client) -> None:
    async with client() as c:
        doc, seen, part = await _two(c)
        ops = [
            {"op": "replace", "id": part["B"], "piece": text("B typed")},
            {"op": "replaceText", "id": part["C"], "find": "C", "with": "C typed"},
            {"op": "replace", "id": part["columns"], "piece": {"kind": "columns", "attrs": {"widths": [60, 40]}}},
        ]
        await edited(c, doc, ops, base=seen)
        item = await read(c, doc)
        assert layout(item)[2:5] == [("A", 0), ("B typed", 1), ("C typed", 1)]
        assert item["pieces"][1]["attrs"] == {"widths": [60, 40]}


async def test_deleting_columns_takes_its_parts_unless_one_was_typed_in_since(client: Client) -> None:
    async with client() as c:
        doc, seen, part = await _two(c)
        typed = await edited(c, doc, [{"op": "replace", "id": part["C"], "piece": text("C typed")}], base=seen)
        r = await edit(c, doc, [{"op": "delete", "id": part["columns"]}], base=seen)
        assert (r.status_code, r.json()["error"]["code"]) == (409, "stale_piece"), r.text[:200]

        emptied = await edited(c, doc, [{"op": "delete", "id": part["A"]}], base=typed["revision"])
        assert [p["kind"] for p in (await read(c, doc))["pieces"]].count("columns") == 1, "an emptied column stays"

        gone = await edited(c, doc, [{"op": "delete", "id": part["columns"]}], base=emptied["revision"])
        assert set(gone["changed"]) == {part["columns"], part["B"], part["C"]}
        assert layout(await read(c, doc)) == [("Above", None), ("Below", None)]


async def test_taking_columns_away_keeps_what_was_in_them_in_one_save(client: Client) -> None:
    async with client() as c:
        doc, seen, part = await _two(c)
        block = part["columns"]
        out = [move(part["A"], block), move(part["B"], part["A"]), move(part["C"], part["B"])]
        r = await edit(c, doc, [*out, {"op": "delete", "id": block}, {"op": "delete", "id": "pc_none"}], base=seen)
        assert r.status_code >= 400, r.text[:200]
        assert (await read(c, doc))["revision"] == seen, "all of it or nothing"

        saved = await edited(c, doc, [*out, {"op": "delete", "id": block}], base=seen)
        assert set(saved["changed"]) == {block, part["A"], part["B"], part["C"]}
        item = await read(c, doc)
        assert layout(item) == [(said, None) for said in ("Above", "A", "B", "C", "Below")]
        assert ids(item)["A"] == part["A"]


async def test_two_parts_are_set_side_by_side_in_one_save_and_undo_puts_them_back(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Above"), text("Left"), text("Between"), text("Right")])
        doc, seen, part = made["id"], made["revision"], ids(made)
        block = insert(part["Above"], columns([], [], attrs={"widths": [50, 50]}), ref="side")
        ops = [
            block,
            move(part["Left"], "start", parent="side", column=0),
            move(part["Right"], "start", parent="side", column=1),
        ]
        # A name is good only after the block that carries it, and names one block.
        unknown = [block, move(part["Left"], "start", parent="other", column=0)]
        early = [move(part["Left"], "start", parent="side", column=0), block]
        for wrong in (unknown, early, [block, block]):
            r = await edit(c, doc, wrong, base=seen)
            assert _said(r) == (422, "invalid_piece"), r.text[:200]
        assert (await read(c, doc))["revision"] == seen

        saved = await edited(c, doc, ops, base=seen, turn="tu_one")
        item = await read(c, doc)
        assert layout(item) == [("Above", None), ("columns", None), ("Left", 0), ("Right", 1), ("Between", None)]
        assert (ids(item)["Left"], ids(item)["Right"]) == (part["Left"], part["Right"])
        assert "side" not in str(item["pieces"])
        # The name ends with its call.
        later = await edit(c, doc, [move(part["Above"], "start", parent="side", column=0)], base=saved["revision"])
        assert _said(later) == (422, "invalid_piece"), later.text[:200]

        undo = f"{WRITTEN}/{doc}/turns/tu_one/undo"
        r = await c.post(undo, json={"baseRevision": saved["revision"]}, headers=OPS)
        assert r.status_code == 200, r.text[:300]
        assert (await read(c, doc))["pieces"] == made["pieces"]


async def test_a_column_holding_a_part_is_not_taken_away(client: Client) -> None:
    async with client() as c:
        made = await create(c, [columns([text("A")], [], [text("C")])])
        block = made["pieces"][0]
        assert block["attrs"] == {"widths": [34, 33, 33]}
        two = {"kind": "columns", "attrs": {"widths": [50, 50]}}
        r = await edit(c, made["id"], [{"op": "replace", "id": block["id"], "piece": two}], base=made["revision"])
        assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), r.text[:200]


async def test_putting_a_part_into_a_column_someone_else_took_away_is_a_stale_edit(client: Client) -> None:
    """The screen shows both sides for a stale edit, and keeps showing the old columns for any other refusal."""
    async with client() as c:
        made = await create(c, [columns([text("A")], [], [])])
        block, seen = made["pieces"][0]["id"], made["revision"]
        into = [insert("start", text("Mine"), parent=block, column=2)]
        two = {"kind": "columns", "attrs": {"widths": [50, 50]}}
        fewer = await edited(c, made["id"], [{"op": "replace", "id": block, "piece": two}], base=seen, sitting="s2")
        r = await edit(c, made["id"], into, base=seen, sitting="s1")
        assert (r.status_code, r.json()["error"]["code"]) == (409, "stale_piece"), r.text[:200]
        await edited(c, made["id"], [{"op": "delete", "id": block}], base=fewer["revision"], sitting="s2")
        r = await edit(c, made["id"], into, base=seen, sitting="s1")
        assert (r.status_code, r.json()["error"]["code"]) == (409, "stale_piece"), r.text[:200]


async def test_a_document_without_columns_reads_as_before(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("One")])
        item = await read(c, made["id"])
        assert not {"parent", "column"} & set(item["pieces"][0])
