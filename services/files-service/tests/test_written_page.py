# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A document's page settings, its header and footer among them, saved by the `setPage` operation. By failure mode: a
setting is lost or taken with another; two writers of one zone overwrite each other unseen; a zone the Word file cannot
hold is stored; a picture the person may not read, or one deleted meanwhile, stands in a zone."""

from __future__ import annotations

from typing import Any

import httpx

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, picture, read, slide, text

client = test_api.client

NOTHING: dict[str, list[Any]] = {"left": [], "center": [], "right": []}


def words(said: str) -> dict[str, Any]:
    return {"kind": "text", "text": said, "bold": False, "italic": False}


def zone(*, left: list[Any] | None = None, center: list[Any] | None = None) -> dict[str, Any]:
    return {**NOTHING, **({"left": left} if left else {}), **({"center": center} if center else {})}


def set_page(**page: Any) -> list[dict[str, Any]]:
    return [{"op": "setPage", "page": page}]


async def _letter(c: httpx.AsyncClient) -> tuple[str, int]:
    made = await create(c, [text("Dear Ana,")])
    return made["id"], made["revision"]


async def test_zones_and_settings_save_read_back_and_clear_and_an_earlier_version_keeps_its_own(client: Client) -> None:
    header = zone(left=[[words("Harbor & Pine")], [{"kind": "field", "field": "title"}]])
    first = zone(center=[[words("Offer")]])
    async with client() as c:
        doc, seen = await _letter(c)
        # A document whose page was never set, as every one saved before zones were: it opens with empty ones.
        page = (await read(c, doc))["page"]
        assert (page["header"], page["footer"], page["firstHeader"], page["size"]) == (NOTHING, NOTHING, None, "A4")
        on = await edited(c, doc, set_page(differentFirstPage=True), base=seen)
        page = (await read(c, doc))["page"]
        assert (page["firstHeader"], page["firstFooter"]) == (NOTHING, NOTHING)
        kept = await edited(c, doc, set_page(firstHeader=first), base=on["revision"])
        off = await edited(c, doc, set_page(differentFirstPage=False), base=kept["revision"])
        assert (await read(c, doc))["page"]["firstHeader"] == first
        seen = off["revision"]
        one = await edited(c, doc, set_page(header=header), base=seen)
        assert one["changed"] == ["page"]
        assert [(x["id"], x["kind"]) for x in one["pieces"]] == [("page", "page")]
        two = await edited(c, doc, set_page(size="Letter", margins={"top": 30}), base=one["revision"])
        page = (await read(c, doc))["page"]
        assert (page["header"], page["size"], page["margins"]["top"], page["margins"]["left"]) == (
            header,
            "Letter",
            30,
            20,
        )
        assert (page["footer"], page["firstFooter"]) == (NOTHING, None)
        cleared = set_page(header=NOTHING, firstHeader=NOTHING)
        three = await edited(c, doc, cleared, base=two["revision"])
        page = (await read(c, doc))["page"]
        assert (page["header"], page["firstHeader"], page["size"]) == (NOTHING, None, "Letter")
        r = await c.get(f"{WRITTEN}/{doc}", params={"version": one["version"]}, headers=OPS)
        assert (_data(r)["page"]["header"], three["version"]) == (header, one["version"] + 2), r.text[:200]


async def test_two_writers_merge_in_different_zones_and_clash_in_one(client: Client) -> None:
    async with client() as c:
        doc, seen = await _letter(c)
        mine = zone(left=[[words("Mine")]])
        await edited(c, doc, set_page(header=mine), base=seen, sitting="s1")
        other = await edited(c, doc, set_page(footer=zone(left=[[words("Theirs")]])), base=seen, sitting="s2")
        assert (other["changed"], other["others"]) == (["page"], ["page"])
        late = await edit(c, doc, set_page(header=zone(left=[[words("Late")]])), base=seen, sitting="s3")
        assert (late.status_code, late.json()["error"]["code"]) == (409, "stale_piece"), late.text[:200]
        held = {x["id"]: x for x in late.json()["error"]["details"]["pieces"]}["page"]["page"]
        assert (held["header"], held["footer"]) == (mine, zone(left=[[words("Theirs")]]))


async def test_a_zone_a_word_file_cannot_hold_is_refused_by_name_and_nothing_is_saved(client: Client) -> None:
    pictured = {"kind": "image", "fileId": "fil_1", "widthMm": 20, "alt": "Logo"}
    bad: list[tuple[dict[str, Any], str]] = [
        (set_page(header=zone(left=[[words(str(n))] for n in range(4)]))[0], "page.header.left"),
        (set_page(footer={**NOTHING, "right": [[pictured, pictured]]})[0], "page.footer"),
        (set_page(header=zone(left=[[{"kind": "field", "field": "author"}]]))[0], "page.header.left"),
    ]
    async with client() as c:
        doc, seen = await _letter(c)
        for op, named in bad:
            r = await edit(c, doc, [op], base=seen)
            said = r.json()["error"]
            assert (r.status_code, said["code"], said["details"]["field"]) == (422, "invalid_piece", named), r.text[
                :300
            ]
        assert (await read(c, doc))["revision"] == seen
        deck = await create(c, [slide("Fees")], kind="deck", title="Fee deck")
        r = await edit(c, deck["id"], set_page(header=NOTHING), base=deck["revision"])
        assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), r.text[:300]


async def test_a_picture_in_a_zone_must_be_readable_and_is_then_held(client: Client) -> None:
    def logo(file_id: str) -> list[dict[str, Any]]:
        return set_page(header=zone(left=[[{"kind": "image", "fileId": file_id, "widthMm": 25, "alt": "Logo"}]]))

    async with client() as c:
        doc, seen = await _letter(c)
        r = await edit(c, doc, logo("fil_nobody_has"), base=seen)
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_picture"), r.text[:300]
        file_id = await picture(c)
        put = await edited(c, doc, logo(file_id), base=seen)
        # A later edit of the words keeps the logo held, and so does a zone no longer shown.
        words_only = {"op": "replace", "id": put["ids"][0], "piece": text("Dear Ben,")}
        after = await edited(c, doc, [words_only], base=put["revision"])
        gone = await c.delete(f"/v1/files/{file_id}", headers=OPS)
        assert gone.status_code == 409, gone.text[:300]
        await edited(c, doc, set_page(header=NOTHING), base=after["revision"])
        gone = await c.delete(f"/v1/files/{file_id}", headers=OPS)
        assert gone.status_code == 204, gone.text[:300]
