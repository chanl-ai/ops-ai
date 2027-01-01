# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The look a written item sets for itself. By failure mode: a setting is not read back, or a setting not sent is
lost; a free style value is accepted; a stale writer overwrites a newer setting; a look written by a newer version
keeps the document from opening, or loses there what this version does not know."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ops_files.store.files import AsyncEngine, FilesStore, written_units
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, read, text

client = test_api.client

DEFAULTS: dict[str, Any] = {
    "headingFont": "Cambria",
    "textFont": "Calibri",
    "textSize": 11,
    "colors": {
        "brand": "143F33",
        "accent": "C98412",
        "text": "1F2925",
        "muted": "5D6963",
        "line": "D3DAD6",
        "tint": "F1F5F3",
        "onBrand": "FFFFFF",
    },
    "chart": ["05893E", "009A9B", "796EDA", "DA950B", "E6443D"],
}


def look(**theme: Any) -> dict[str, Any]:
    return {"op": "setTheme", "theme": theme}


CLEAR: dict[str, Any] = {"op": "setTheme", "theme": None}

# A stored look with settings, a colour and a font that no version knows yet.
NEWER: dict[str, Any] = {
    "sheen": "matte",
    "headingFont": "Garamond",
    "textFont": "Arial",
    "colors": {"brand": "7A1F1F", "glow": "101820"},
}


def _current(doc: str) -> sa.ColumnElement[bool]:
    t = written_units.c
    return sa.and_(t.item_id == doc, t.unit_id == "theme", t.to_rev == 0)


async def store_newer(engine: AsyncEngine, tenant: str, doc: str, body: dict[str, Any] = NEWER) -> None:
    """Puts a look where the document's is stored, which no route does."""
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            done = await c.execute(sa.update(written_units).where(_current(doc)).values(body=body))
            assert done.rowcount == 1, "the document has a look to put it over"


async def _stored(engine: AsyncEngine, tenant: str, doc: str) -> dict[str, Any]:
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            return (await c.execute(sa.select(written_units.c.body).where(_current(doc)))).scalar_one()


async def test_a_theme_is_read_back_whole_with_what_was_not_set_as_it_was(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Words")])
        doc = made["id"]
        assert made.get("theme") is None, "an item with no theme answers none"

        saved = await edited(c, doc, [look(textFont="Arial", colors={"brand": "7a1f1f"})], base=made["revision"])
        assert saved["changed"] == ["theme"], saved
        theme = (await read(c, doc))["theme"]
        assert saved["pieces"] == [{"id": "theme", "kind": "theme", "theme": theme}], saved
        colors = theme["colors"]
        assert (theme["textFont"], theme["headingFont"], theme["textSize"]) == ("Arial", "Cambria", 11)
        assert (colors["brand"], colors["accent"], colors["muted"]) == ("7A1F1F", "C98412", "5D6963")
        # The rules and tints follow a new brand colour.
        assert (colors["line"], colors["tint"]) != ("D3DAD6", "F1F5F3"), colors
        rows = _data(await c.get(WRITTEN, headers=OPS))["data"]
        assert rows[0]["theme"] == theme, "a list row draws its preview in the item's look"

        back = [look(textFont="Calibri", colors={"brand": "143F33"})]
        set_back = await edited(c, doc, back, base=saved["revision"])
        assert (await read(c, doc))["theme"] == DEFAULTS, "the default settings give exactly the default look"

        # A look is taken away as well as set, which leaves none, not the default one.
        cleared = await edited(c, doc, [CLEAR], base=set_back["revision"])
        assert (cleared["changed"], cleared["pieces"]) == (["theme"], []), cleared
        assert (await read(c, doc))["theme"] is None
        assert (await edited(c, doc, [CLEAR], base=cleared["revision"]))["revision"] == cleared["revision"]
        r = await edit(c, doc, [{"op": "setTheme"}], base=cleared["revision"])
        assert (r.status_code, r.json()["error"]["code"]) == (422, "invalid_piece"), "the look is named to be cleared"


async def test_a_free_style_value_is_refused_naming_the_setting(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Words")])
        doc, seen = made["id"], made["revision"]
        bad: list[tuple[dict[str, Any], str]] = [
            ({"textFont": "Comic Sans MS"}, "theme.textFont"),
            ({"headingFont": "Arial; color: red"}, "theme.headingFont"),
            ({"textSize": 13}, "theme.textSize"),
            ({"colors": {"brand": "red"}}, "theme.colors.brand"),
            ({"colors": {"text": "#143F33"}}, "theme.colors.text"),
            ({"colors": {"muted": "143F33"}}, "theme.colors.muted"),
            ({"chart": ["143F33"] * 7}, "theme.chart"),
            ({"css": "body{}"}, "theme.css"),
        ]
        for theme, field in bad:
            r = await edit(c, doc, [{"op": "setTheme", "theme": theme}], base=seen)
            error = r.json()["error"]
            assert (r.status_code, error["code"], error.get("details", {}).get("field")) == (
                422,
                "invalid_piece",
                field,
            ), f"{theme}: {r.text[:200]}"
        assert (await read(c, doc)).get("theme") is None


async def test_the_second_writer_of_one_setting_from_one_revision_is_refused(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Words")])
        doc, seen = made["id"], made["revision"]
        first = await edited(c, doc, [look(colors={"brand": "7A1F1F"})], base=seen, sitting="s1")
        other = await edit(c, doc, [look(colors={"accent": "112233"})], base=seen, turn="t1")
        assert other.status_code == 200, f"a different setting is kept too: {other.text[:200]}"
        late = await edit(c, doc, [look(colors={"brand": "000000"})], base=seen, turn="t2")
        error = late.json()["error"]
        assert (late.status_code, error["code"]) == (409, "stale_piece"), late.text[:200]
        now = {p["id"]: p for p in error["details"]["pieces"]}
        assert now["theme"]["theme"]["colors"]["brand"] == "7A1F1F"
        # Clearing the look meets whatever setting was written since, and a setting meets a clearing.
        gone = await edit(c, doc, [CLEAR], base=seen, turn="t3")
        assert (gone.status_code, gone.json()["error"]["code"]) == (409, "stale_piece"), gone.text[:200]
        twin = await create(c, [text("Words")])
        set_ = await edited(c, twin["id"], [look(textSize=12)], base=twin["revision"])
        await edited(c, twin["id"], [CLEAR], base=set_["revision"])
        behind = await edit(c, twin["id"], [look(textSize=9)], base=set_["revision"])
        assert (behind.status_code, behind.json()["error"]["code"]) == (409, "stale_piece"), behind.text[:200]
        # A typed save of a part keeps the look.
        typed = [{"op": "replace", "id": made["pieces"][0]["id"], "piece": text("New words")}]
        await edited(c, doc, typed, base=first["revision"])
        theme = (await read(c, doc))["theme"]
        assert (theme["colors"]["brand"], theme["colors"]["accent"]) == ("7A1F1F", "112233")


async def test_a_setting_that_sets_nothing_on_a_plain_document_saves_nothing(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Words")])
        for empty in (look(), look(colors={})):
            saved = await edited(c, made["id"], [empty], base=made["revision"])
            assert (saved["revision"], saved["changed"]) == (made["revision"], []), saved
        assert (await read(c, made["id"])).get("theme") is None


async def test_a_look_from_a_newer_version_opens_and_keeps_what_this_one_does_not_know(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        made = await create(c, [text("Words")])
        doc = made["id"]
        saved = await edited(c, doc, [look(textFont="Arial")], base=made["revision"])
        await store_newer(engine, tenant, doc)

        theme = (await read(c, doc))["theme"]
        assert (theme["textFont"], theme["colors"]["brand"]) == ("Arial", "7A1F1F"), "what is known is still drawn"
        assert theme["headingFont"] == "Cambria" and theme.keys() == DEFAULTS.keys(), theme
        assert _data(await c.get(WRITTEN, headers=OPS))["data"][0]["theme"] == theme

        set_ = await edited(c, doc, [look(textSize=12, colors={"accent": "112233"})], base=saved["revision"])
        kept = {**NEWER, "textSize": 12, "colors": {**NEWER["colors"], "accent": "112233"}}
        assert await _stored(engine, tenant, doc) == kept
        for unknown in ({"sheen": "matte"}, {"headingFont": "Garamond"}):
            sent = await edit(c, doc, [look(**unknown)], base=set_["revision"])
            assert sent.status_code == 422, f"what is sent stays checked: {unknown}"

        # A rule over the whole look, which names no setting to leave out.
        await store_newer(engine, tenant, doc, {"textSize": None, "textFont": "Arial"})
        assert (await read(c, doc))["theme"] == DEFAULTS
