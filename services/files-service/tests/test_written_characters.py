# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A NUL character in text a person pastes. No database, file or page can show it, and the two databases do not treat
it alike, so it is taken out as the text is saved."""

from __future__ import annotations

import json

from tests import test_api
from tests.test_api import Client
from tests.test_written import create, edit, edited, read, text

client = test_api.client


async def test_a_nul_in_pasted_text_is_left_out_of_what_is_saved(client: Client) -> None:
    async with client() as c:
        made = await create(
            c,
            [
                text("Ca\x00sh"),
                {"kind": "list", "ordered": True, "items": ["Fi\x00rst"]},
                {"kind": "table", "columns": ["No\x00te"], "rows": [["O\x00ne"]]},
            ],
        )
        first = made["pieces"][0]["id"]
        replaced = [{"op": "replace", "id": first, "piece": text("Cash is 3\x00%.")}]
        await edited(c, made["id"], replaced, base=made["revision"])
        kept = await read(c, made["id"])
        said = json.dumps(kept["pieces"])
        assert "\\u0000" not in said
        assert all(words in said for words in ("Cash is 3%.", "First", "Note", "One"))


async def test_a_nul_in_a_new_title_or_a_sources_words_never_reaches_the_database(client: Client) -> None:
    """A new title is refused for it, as a title is when an item is made. A source's words are saved without it."""
    async with client() as c:
        made = await create(c, [text("Cash")])
        refused = await edit(
            c, made["id"], [{"op": "setTitle", "title": "a\x00b"}], base=made["revision"], sitting="s1"
        )
        assert 400 <= refused.status_code < 500, f"{refused.status_code}: {refused.text[:200]}"
        words = {"label": "Ra\x00te", "quote": "7\x00%", "section": "Fe\x00es"}
        source = {"id": "src_1", "kind": "knowledge", **words}
        sent = [{"op": "replace", "id": made["pieces"][0]["id"], "piece": text("Cash is 3%.")}]
        saved = await edit(c, made["id"], sent, base=made["revision"], sitting="s1", sources=[source])
        assert saved.status_code == 200, saved.text[:200]
        said = json.dumps((await read(c, made["id"]))["sources"])
        assert "\\u0000" not in said and all(x in said for x in ("Rate", "7%", "Fees"))
