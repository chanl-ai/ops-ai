# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The facts of a written item, named values its text shows as `{name}`. By failure mode: a fact is not read back, or a
typed save drops it; a stale writer overwrites a newer value; a name or value a header, a file or the screen cannot
hold is accepted; `replaceText` cuts a `{name}` apart; a value is judged or written by the wrong person."""

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from ops_contracts import pieces as p
from ops_files.store import AsyncEngine
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, read, text
from tests.test_written_storage import _rows  # pyright: ignore[reportPrivateUsage]

client = test_api.client


def fact(name: str, value: str | None = None, **more: Any) -> dict[str, Any]:
    return {"op": "setField", "name": name, "value": value, **more}


async def _letter(c: httpx.AsyncClient) -> tuple[str, int, str]:
    made = await create(c, [text("Dear {client}, your rate is {rate}."), text("Ref {reference}")])
    return made["id"], made["revision"], made["pieces"][0]["id"]


def _refused(r: httpx.Response) -> tuple[int, str, str | None]:
    error = r.json()["error"]
    details = cast(dict[str, Any], error.get("details") or {})
    return r.status_code, error["code"], details.get("field")


async def test_facts_are_read_back_and_one_without_a_value_is_marked_missing(client: Client) -> None:
    async with client() as c:
        doc, seen, _ = await _letter(c)
        first = [
            fact("client", "Alder Street Bakery", label="Client name", required=True),
            {"op": "setField", "name": "rate", "value": "", "label": "Rate", "type": "rate"},
            fact("amount", "a lot", type="number"),
        ]
        saved = await edited(c, doc, first, base=seen)
        assert saved["changed"] == ["field.client", "field.rate", "field.amount"], saved
        sent = {p["id"]: p for p in saved["pieces"]}
        assert (sent["field.client"]["kind"], sent["field.client"]["value"]) == ("field", "Alder Street Bakery")

        item = await read(c, doc)
        assert item["fields"] == {"client": "Alder Street Bakery", "amount": "a lot"}
        info = item["fieldInfo"]
        assert {n: bool(i.get("missing")) for n, i in info.items()} == {
            "client": False,
            "rate": True,
            "amount": False,
            "reference": True,
        }
        assert (info["client"]["label"], info["client"]["required"], info["amount"]["unread"]) == (
            "Client name",
            True,
            True,
        )
        assert [p["id"] for p in item["pieces"]] == saved["ids"], "a fact is never among the parts"

        # A list row carries what its preview names, and no other fact.
        rows = _data(await c.get(WRITTEN, headers=OPS))["data"]
        assert rows[0]["fields"] == {"client": "Alder Street Bakery"}, rows[0]
        # It carries the label of every name the preview names, filled or not; the name where there is none.
        assert rows[0]["fieldLabels"] == {"client": "Client name", "rate": "Rate", "reference": "reference"}, rows[0]

        await edited(c, doc, [fact("client")], base=saved["revision"])
        gone = await read(c, doc)
        assert "client" not in gone["fields"]
        assert gone["fieldInfo"]["client"]["missing"] is True, "the text still names it"


async def test_a_fact_alone_is_a_save_and_a_typed_save_keeps_it(client: Client) -> None:
    async with client() as c:
        doc, seen, first = await _letter(c)
        # From a chat turn, where an edit that changes nothing is refused.
        saved = await edited(c, doc, [fact("client", "Alder")], base=seen, turn="t1")
        assert saved["revision"] == seen + 1
        typed = [{"op": "replace", "id": first, "piece": text("Hello {client}.")}]
        await edited(c, doc, typed, base=saved["revision"])
        assert (await read(c, doc))["fields"] == {"client": "Alder"}


async def test_the_second_writer_of_one_fact_from_one_revision_is_refused(client: Client) -> None:
    async with client() as c:
        doc, seen, _ = await _letter(c)
        await edited(c, doc, [fact("client", "Alder")], base=seen, sitting="s1")
        other = await edit(c, doc, [fact("rate", "7%")], base=seen, turn="t1")
        assert other.status_code == 200, f"a different fact is kept too: {other.text[:200]}"
        late = await edit(c, doc, [fact("client", "Birch")], base=seen, turn="t2")
        assert late.status_code == 409, late.text[:200]
        error = late.json()["error"]
        now = {p["id"]: p for p in error["details"]["pieces"]}
        assert (error["code"], now["field.client"]["value"]) == ("stale_piece", "Alder")
        assert (await read(c, doc))["fields"] == {"client": "Alder", "rate": "7%"}


async def test_a_fact_past_a_limit_is_refused_naming_the_field(client: Client) -> None:
    async with client() as c:
        doc, seen, _ = await _letter(c)
        bad: list[tuple[dict[str, Any], str]] = [
            *((fact(name, "1"), "name") for name in ("Client", "a-b", "a" * 41)),
            # A header or footer fills these itself.
            *((fact(name, "1"), "name") for name in ("pageNumber", "pageCount", "date", "title", "version")),
            (fact("a", "x" * 501), "value"),
            (fact("a", "two\nlines"), "value"),
            (fact("a", "1", label="x" * 81), "label"),
            (fact("a", "1", hint="x" * 201), "hint"),
            (fact("a", "1", type="colour"), "type"),
            (fact("a", "1", options=["1"]), "options"),
            (fact("a", "1", dateOrder="DMY"), "dateOrder"),
        ]
        for op, field in bad:
            r = await edit(c, doc, [op], base=seen)
            assert _refused(r) == (422, "invalid_piece", field), f"{op}: {r.text[:200]}"

        full = await edit(c, doc, [fact(f"f{n}", "x") for n in range(50)], base=seen)
        assert full.status_code == 200, full.text[:200]
        over = await edit(c, doc, [fact("one_more", "x")], base=_data(full)["revision"])
        assert _refused(over) == (422, "invalid_piece", "name"), over.text[:200]
        assert len((await read(c, doc))["fields"]) == 50


async def test_replace_text_never_cuts_a_fact_apart(client: Client) -> None:
    async with client() as c:
        doc, seen, first = await _letter(c)
        saved = await edited(c, doc, [fact("client", "Alder Street")], base=seen)
        for find in ("{cli", "Alder"):
            cut = {"op": "replaceText", "id": first, "find": find, "with": "X"}
            r = await edit(c, doc, [cut], base=saved["revision"])
            assert r.status_code == 422 and "setField" in r.text, f"{find}: {r.text[:200]}"
        whole = {"op": "replaceText", "id": first, "find": "{rate}", "with": "7%"}
        assert (await edit(c, doc, [whole], base=saved["revision"])).status_code == 200


async def test_a_facts_version_names_who_wrote_it(client: Client, engine: AsyncEngine, tenant: str) -> None:
    async with client() as c:
        doc, seen, _ = await _letter(c)
        typed = await edited(c, doc, [fact("client", "Alder")], base=seen, sitting="s1")
        await edited(c, doc, [fact("client", "Birch")], base=typed["revision"], turn="t1")
        versions = await _rows(engine, tenant, "written_versions", doc)
        kinds = {v["number"]: v["author_kind"] for v in versions}
        assert (kinds[typed["version"]], kinds[typed["version"] + 1]) == ("person", "assistant"), kinds


async def test_a_text_naming_more_facts_than_an_item_holds_is_refused_with_the_count(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text(" ".join(f"{{n{n}}}" for n in range(50)) + " {n0}")])
        more = [{"op": "insert", "after": "start", "piece": text("{n50}")}]
        refused = await edit(c, made["id"], more, base=1, turn="tu_names")
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, "too_many_names"), refused.text[:300]
        assert "51 different names" in refused.json()["error"]["message"], refused.text[:300]


async def test_an_item_stored_with_more_names_still_opens_and_takes_edits_that_add_none(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client() as c:
        monkeypatch.setattr(p, "FACTS_MAX", 100)
        code = " ".join(f"{{n{n}}}" for n in range(60))
        made = await create(c, [text(code), text("Notes")])
        monkeypatch.setattr(p, "FACTS_MAX", 50)
        doc, (first, second) = made["id"], [x["id"] for x in made["pieces"]]
        assert len((await read(c, doc))["fieldInfo"]) == 60

        saved = await edited(c, doc, [{"op": "replace", "id": second, "piece": text("Notes, checked")}], base=1)
        saved = await edited(c, doc, [fact("n1", "one")], base=saved["revision"])
        dropped = [{"op": "replace", "id": first, "piece": text(code.replace("{n59}", ""))}]
        saved = await edited(c, doc, dropped, base=saved["revision"], turn="tu_drop")
        added = [{"op": "replace", "id": second, "piece": text("{one_more}")}]
        refused = await edit(c, doc, added, base=saved["revision"])
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, "too_many_names"), refused.text[:300]

        # Undo puts back what the item held, names and all.
        body = {"baseRevision": saved["revision"]}
        undone = await c.post(f"{WRITTEN}/{doc}/turns/tu_drop/undo", json=body, headers=OPS)
        assert undone.status_code == 200, undone.text[:300]
