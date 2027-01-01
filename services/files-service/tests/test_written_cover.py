# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A document's cover, its first page. By failure mode: a second cover, or a part above it; a cover's words over
their limits; a list card left empty by a cover; a cover picture its writer may not read; a restricted one that
leaves the item less restricted."""

from __future__ import annotations

from typing import Any

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, filed, picture, read, text
from tests.test_written_access import _private, _said, _signed_as  # pyright: ignore[reportPrivateUsage]

client = test_api.client


def cover(title: str = "Financing your second shop", **more: Any) -> dict[str, Any]:
    return {"kind": "cover", "title": title, **more}


def insert(after: str, piece: dict[str, Any]) -> dict[str, Any]:
    return {"op": "insert", "after": after, "piece": piece}


async def test_a_document_holds_one_cover_and_nothing_stands_above_it(client: Client) -> None:
    async with client() as c:
        for pieces in ([text("Words"), cover()], [cover(), cover()]):
            body = {"kind": "document", "title": "Offer", "pieces": pieces}
            r = await c.post(WRITTEN, json=body, headers=OPS)
            assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), r.text[:200]

        made = await create(c, [cover(label="Loan proposal", subtitle="{client}"), text("One")])
        doc, seen = made["id"], made["revision"]
        front, one = made["pieces"]
        assert (front["kind"], front["label"], front["subtitle"]) == ("cover", "Loan proposal", "{client}")

        refused = {
            "a second cover": [insert("start", cover())],
            "a cover below a part": [{"op": "delete", "id": front["id"]}, insert(one["id"], cover())],
            "the cover moved down": [{"op": "move", "id": front["id"], "after": one["id"]}],
            "a part turned into a second cover": [{"op": "replace", "id": one["id"], "piece": cover()}],
        }
        for why, ops in refused.items():
            r = await edit(c, doc, ops, base=seen)
            assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), f"{why}: {r.text[:200]}"

        # The start of a document with a cover is just below it, for a new part and for a moved one.
        saved = await edited(c, doc, [insert("start", text("Two"))], base=seen)
        saved = await edited(c, doc, [{"op": "move", "id": one["id"], "after": "start"}], base=saved["revision"])
        pieces = (await read(c, doc))["pieces"]
        assert [p.get("text") or p["kind"] for p in pieces] == ["cover", "One", "Two"]

        ops = [{"op": "delete", "id": front["id"]}, insert("start", cover("Another"))]
        await edited(c, doc, ops, base=saved["revision"])
        assert [p["kind"] for p in (await read(c, doc))["pieces"]] == ["cover", "text", "text"]


async def test_a_covers_words_keep_their_limits_and_the_list_card_shows_it(client: Client) -> None:
    async with client() as c:
        for piece in (
            {"kind": "cover"},
            cover("T" * 81),
            cover(label="L" * 41),
            cover(subtitle="S" * 121),
            cover("Two\nlines"),
            cover(figures=[["1", "A"]] * 5),
            cover(figures=[["V" * 13, "A"]]),
            cover(figures=[["1", "L" * 31]]),
            cover(figures=[["1"]]),
            cover(facts=[["A", "1"]] * 5),
            cover(facts=[["L" * 31, "1"]]),
            cover(facts=[["A", "V" * 81]]),
            cover(facts=[["A", "one\ntwo\nthree"]]),
            cover(facts=[["Two\nlines", "1"]]),
        ):
            body = {"kind": "document", "title": "Offer", "pieces": [piece]}
            r = await c.post(WRITTEN, json=body, headers=OPS)
            assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), f"{piece}: {r.text[:200]}"

        most = {"figures": [["V" * 12, "L" * 30]] * 4, "facts": [["L" * 30, "V" * 40 + "\n" + "V" * 39]] * 4}
        await create(c, [cover("T" * 80, label="L" * 40, subtitle="S" * 120, **most), text("Below")])
        rows = _data(await c.get(WRITTEN, headers=OPS))["data"]
        # The cover is the first page, so the card stops at it.
        assert [p["kind"] for p in rows[0]["preview"]] == ["cover"], rows[0]["preview"]


async def test_a_cover_takes_no_picture_its_writer_may_not_read(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        theirs = (await _private(c))["file"]["id"]
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        made = await create(c, [text("Words")])
        for name in ("pictureFileId", "logoFileId"):
            piece = cover(**{name: theirs})
            body = {"kind": "document", "title": "Offer", "pieces": [piece]}
            assert _said(await c.post(WRITTEN, json=body, headers=OPS)) == (422, "bad_picture"), name
            put_in = await edit(c, made["id"], [insert("start", piece)], base=made["revision"])
            assert _said(put_in) == (422, "bad_picture"), name


async def test_a_restricted_cover_picture_restricts_the_item(client: Client, tenant: str) -> None:
    async with client() as c:
        secret = await picture(c, sensitivity="restricted")
        for name in ("pictureFileId", "logoFileId"):
            made = await create(c, [cover(**{name: secret})])
            assert (await filed(c, tenant, made["id"]))["sensitivity"] == "restricted", name
            plain = await create(c, [text("Words")])
            await edited(c, plain["id"], [insert("start", cover(**{name: secret}))], base=plain["revision"])
            assert (await filed(c, tenant, plain["id"]))["sensitivity"] == "restricted", name
