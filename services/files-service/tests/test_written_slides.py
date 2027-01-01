# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A deck's slides, through the routes. By failure mode: a part losing its place or a slide its notes on a save; a slide
stored that its layout cannot draw; a change of layout dropping a part; a deck saved before parts had places refused or
rewritten; a deck made from a proposal losing its facts, its look or its sensitivity, or showing somebody else's; a
slide in a layout of a newer version losing it on a save, or one being sent; a deck that holds more than this version
knows not opening, or a save leaving that out of it."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ops_files.store.files import AsyncEngine, FilesStore, written_units
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, SECURITY, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import FEES, WRITTEN, create, edit, edited, filed, read, slide, text

client = test_api.client


def at(slot: str, part: dict[str, Any]) -> dict[str, Any]:
    return {**part, "slot": slot}


TITLE = at("title", {"kind": "heading", "level": 1, "text": "The offer"})
FIGURES = {"kind": "figures", "items": [{"value": "$480,000", "label": "Loan"}, {"value": "7 years", "label": "Term"}]}
FACTS = {"kind": "facts", "rows": [["Lender", "Harbor & Pine Bank"], ["First payment", "April 1, 2027"]]}
POINTS = {"kind": "list", "ordered": False, "items": ["Sign", "Send"]}


def placed(layout: str, *parts: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"kind": "slide", "layout": layout, "elements": [TITLE, *parts], **more}


async def test_a_parts_place_and_the_notes_stay_through_saves(client: Client) -> None:
    async with client() as c:
        figures = placed("bigFigures", at("figures", FIGURES), notes="Say the rate is fixed.")
        made = await create(c, [figures, placed("twoColumns", at("left", FACTS))], kind="deck")
        doc, (first, second) = made["id"], made["pieces"]
        assert [e["slot"] for e in first["elements"]] == ["title", "figures"]
        assert (first["notes"], "notes" in second) == ("Say the rate is fixed.", False)

        # A part replaced with no place named stays where it stood; one added says its own.
        left = second["elements"][1]["id"]
        ops = [
            {"op": "replace", "id": left, "piece": text("One bank, one payment.")},
            {"op": "insert", "after": left, "piece": at("right", FEES)},
            {"op": "set", "id": second["id"], "notes": "Ask for questions."},
        ]
        await edited(c, doc, ops, base=made["revision"])
        now = (await read(c, doc))["pieces"]
        assert now[0] == first
        assert [(e["kind"], e["slot"]) for e in now[1]["elements"]] == [
            ("heading", "title"),
            ("text", "left"),
            ("table", "right"),
        ]
        assert now[1]["notes"] == "Ask for questions."


async def test_a_slide_its_layout_cannot_draw_is_refused_and_nothing_is_saved(client: Client) -> None:
    bad = {
        "no such layout": placed("poster"),
        "no such place": placed("message", at("chart", POINTS)),
        "a kind the place does not take": placed("bigFigures", at("figures", FEES)),
        "two parts in one place": placed("twoColumns", at("left", FEES), at("left", POINTS)),
        "a part with no place": placed("twoColumns", POINTS),
        "more than the place holds": placed("message", at("points", {**POINTS, "items": ["One"] * 7})),
    }
    async with client() as c:
        made = await create(c, [placed("message", at("points", POINTS))], kind="deck")
        doc, base, held = made["id"], made["revision"], made["pieces"][0]
        for why, piece in bad.items():
            refused = await edit(c, doc, [{"op": "insert", "after": held["id"], "piece": piece}], base=base)
            assert (refused.status_code, refused.json()["error"]["code"]) == (422, "invalid_piece"), why
            assert refused.json()["error"]["details"]["reason"], why
        assert (await read(c, doc))["revision"] == base

        # The check is on the slide as the whole call leaves it: its parts may move while the layout changes.
        to_columns = {"op": "set", "id": held["id"], "layout": "twoColumns"}
        points = held["elements"][1]["id"]
        dropped = await edit(c, doc, [to_columns], base=base)
        assert dropped.status_code == 422 and "points" in dropped.json()["error"]["message"], dropped.text[:300]
        await edited(c, doc, [to_columns, {"op": "replace", "id": points, "piece": at("left", POINTS)}], base=base)
        now = (await read(c, doc))["pieces"][0]
        assert (now["layout"], [e["slot"] for e in now["elements"]]) == ("twoColumns", ["title", "left"])


async def test_a_deck_whose_parts_have_no_places_opens_and_saves_as_it_was(client: Client) -> None:
    async with client() as c:
        made = await create(c, [slide("Fees", text("Low."), FEES), slide("Terms")], kind="deck")
        fees, terms = made["pieces"]
        assert not any("slot" in part or "notes" in part for part in (fees, terms, *fees["elements"]))
        swap = {"op": "replaceText", "id": fees["elements"][1]["id"], "find": "Low", "with": "Lower"}
        await edited(c, made["id"], [swap], base=made["revision"])
        now = (await read(c, made["id"]))["pieces"]
        assert now[1] == terms
        assert now[0] == {**fees, "elements": [fees["elements"][0], now[0]["elements"][1], fees["elements"][2]]}
        assert now[0]["elements"][1] == {**fees["elements"][1], "text": "Lower."}
        # A part of a document stands in its text, so a place sent with one is not kept.
        letter = await create(c, [at("title", text("Dear Marisol"))])
        assert "slot" not in letter["pieces"][0]


async def test_a_deck_made_from_a_proposal_has_its_facts_and_look_and_is_a_copy(client: Client, tenant: str) -> None:
    async with client() as c:
        body: dict[str, Any] = {
            "kind": "document",
            "title": "Alder Street proposal",
            "pieces": [
                {"kind": "heading", "level": 1, "text": "The loan"},
                text("We lend you {amount} for seven years."),
                FEES,
                {"kind": "heading", "level": 1, "text": "Terms"},
                text("Secured by [what secures it]."),
            ],
            "ops": [
                {"op": "setField", "name": "amount", "value": "$480,000", "label": "Loan"},
                {"op": "setField", "name": "officer", "value": "", "label": "Loan officer", "required": True},
                {"op": "setTheme", "theme": {"colors": {"brand": "143F33"}}},
            ],
            "sources": [{"id": "s1", "kind": "knowledge", "label": "Lending policy"}],
        }
        made = _data(await c.post(WRITTEN, json=body, headers=OPS))
        ask = {"kind": "deck", "title": "Alder Street slides", "fieldsFrom": made["id"]}
        sent = await c.post(WRITTEN, json=ask, headers=OPS)
        assert sent.status_code == 201, sent.text[:300]
        deck = await read(c, _data(sent)["id"])

        slides = deck["pieces"]
        titles = [next(e["text"] for e in x["elements"] if e["slot"] == "title") for x in slides]
        assert titles == ["Alder Street proposal", "The loan", "Terms"]
        assert [e["kind"] for e in slides[1]["elements"]] == ["heading", "table"]
        assert slides[1]["notes"] == "We lend you {amount} for seven years."
        # A fact with a value comes along; one that is empty and that no slide names is not asked for again.
        assert deck["fields"] == {"amount": "$480,000"}
        assert (deck["theme"], deck["can"]["download"]["ok"]) == (made["theme"], True)
        assert (await filed(c, tenant, deck["id"]))["sensitivity"] == "restricted"

        change = [{"op": "setField", "name": "amount", "value": "$500,000"}]
        await edited(c, deck["id"], change, base=deck["revision"])
        assert (await read(c, made["id"]))["fields"]["amount"] == "$480,000"

        # Only a deck is made from a document, and only from one the caller may open.
        letter = await c.post(WRITTEN, json={**ask, "kind": "document"}, headers=OPS)
        assert (letter.status_code, letter.json()["error"]["details"]["field"]) == (422, "fieldsFrom")
        assert (await c.post(WRITTEN, json=ask, headers=SECURITY)).status_code == 404


async def store_newer(
    engine: AsyncEngine, tenant: str, doc: str, unit: str, *, ended: bool = False, **more: Any
) -> None:
    """Puts `more` on a stored part, as a newer version would and no route does. `ended`: on the row an edit ended."""
    t = written_units.c
    row = sa.and_(t.item_id == doc, t.unit_id == unit, t.to_rev != 0 if ended else t.to_rev == 0)
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as tx:
            body = (await tx.execute(sa.select(t.body).where(row))).scalar_one()
            await tx.execute(sa.update(written_units).where(row).values(body={**body, **more}))


async def test_a_slide_keeps_a_layout_of_a_newer_version_through_saves_and_none_can_be_sent(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        made = await create(c, [placed("message", at("points", POINTS)), placed("section")], kind="deck")
        doc, (first, second) = made["id"], made["pieces"]
        await store_newer(engine, tenant, doc, first["id"], layout="poster")

        beside = {"op": "set", "id": second["id"], "notes": "Pause here."}
        saved = await edited(c, doc, [beside], base=made["revision"])
        assert (await read(c, doc))["pieces"][0] == {**first, "layout": "poster"}
        word = {"op": "replaceText", "id": first["elements"][0]["id"], "find": "offer", "with": "price"}
        saved = await edited(c, doc, [word], base=saved["revision"])
        now = (await read(c, doc))["pieces"][0]
        assert (now["layout"], now["elements"][0]["text"]) == ("poster", "The price")

        for sent in (
            {"op": "insert", "after": first["id"], "piece": placed("poster")},
            {"op": "set", "id": second["id"], "layout": "poster"},
        ):
            refused = await edit(c, doc, [sent], base=saved["revision"])
            assert refused.status_code == 422, f"what is sent stays checked: {sent['op']}"


async def test_a_deck_with_settings_of_a_newer_version_opens_without_them_and_none_can_be_sent(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        made = await create(c, [placed("twoColumns", at("left", text("Sign"))), placed("section")], kind="deck")
        doc, (first, second) = made["id"], made["pieces"]
        await store_newer(engine, tenant, doc, second["id"], sheen="matte")
        # A text part: its kind and the field with its words have one name.
        await store_newer(engine, tenant, doc, first["elements"][1]["id"], sheen={"items": ["matte"]})
        assert (await read(c, doc))["pieces"] == [first, second]

        sent = {"kind": "deck", "title": "Offer", "pieces": [placed("section", sheen="matte")]}
        refused = await c.post(WRITTEN, json=sent, headers=OPS)
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, "invalid_piece"), refused.text


async def test_no_save_leaves_out_what_a_newer_version_stored(client: Client, engine: AsyncEngine, tenant: str) -> None:
    async with client() as c:
        made = await create(c, [placed("message", at("points", POINTS)), placed("section")], kind="deck")
        doc, (first, second) = made["id"], made["pieces"]
        notes = {"op": "set", "id": first["id"], "notes": "Pause here."}
        base = (await edited(c, doc, [notes], base=made["revision"], turn="tu_one"))["revision"]

        def post(path: str, **body: Any) -> Any:
            return c.post(f"{WRITTEN}/{doc}/{path}", json={"baseRevision": base, **body}, headers=OPS)

        async def refusals(*asked: Any) -> None:
            for n, answer in enumerate([await x for x in asked]):
                assert answer.status_code == 422, f"call {n} answered {answer.status_code}: {answer.text[:200]}"
                error = answer.json()["error"]
                assert error["code"] == "newer_version", error
                said = "This deck was made in a newer version, so it can be read here but not changed."
                assert error["message"] == said, error
            assert (await read(c, doc))["revision"] == base, "nothing was saved"

        # Only the version to go back to holds more.
        await store_newer(engine, tenant, doc, first["id"], ended=True, sheen="matte")
        await refusals(post("restore", version=1))

        await store_newer(engine, tenant, doc, second["id"], sheen="matte")
        title = {"op": "setTitle", "title": "Other"}
        await refusals(
            edit(c, doc, [{**notes, "notes": "Go on."}], base=base),
            edit(c, doc, [title], base=base),
            post("restore", version=1),
            post("turns/tu_one/undo"),
        )
