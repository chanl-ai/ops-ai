# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Routes, fields and parameters of /v1/files/written that are declared and not built. By failure mode: a caller who
takes an ignored value for an applied one, a fixed path read as a document's id, and a person calling a route only a
service may."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from ops_contracts import pieces as p
from ops_contracts.chat import DocumentQuestion
from ops_files.written_models import TurnItem
from tests import test_api
from tests.test_api import OPS, Client
from tests.test_written import WRITTEN, create, edit, edited, text

client = test_api.client

_DOC = f"{WRITTEN}/fil_1"
UNBUILT: list[tuple[str, str, dict[str, Any]]] = [
    ("GET", WRITTEN, {"params": {"ids": "fil_1"}}),
    ("GET", WRITTEN, {"params": {"threadId": "th_1"}}),
    ("POST", f"{WRITTEN}/context", {"json": {"threadId": "th_1", "ids": ["fil_1"], "budgetChars": 1000}}),
    ("GET", _DOC, {"params": {"outline": "true"}}),
    ("GET", f"{_DOC}/versions/1/changes", {}),
]


@pytest.mark.parametrize(("method", "path", "sent"), UNBUILT)
async def test_what_is_declared_and_not_built_says_so(
    client: Client, method: str, path: str, sent: dict[str, Any]
) -> None:
    async with client() as c:
        r = await c.request(method, path, headers=OPS, **sent)
    assert (r.status_code, r.json()["error"]["code"]) == (503, "unavailable"), r.text[:300]


@pytest.mark.parametrize(
    ("method", "path"),
    [("PUT", f"{_DOC}/chats/th_1"), ("PUT", f"{_DOC}/exports/ex_1?format=docx&version=1"), ("GET", f"{_DOC}/exports")],
)
async def test_a_person_cannot_call_what_only_a_service_may(client: Client, method: str, path: str) -> None:
    async with client() as c:
        r = await c.request(method, path, headers=OPS)
    assert r.status_code == 403, r.text[:300]


async def test_an_operation_that_is_not_built_saves_nothing(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Rent is due monthly.")])
        r = await edit(c, made["id"], [{"op": "setTitle", "title": "Lease"}], base=made["revision"])
    assert (r.status_code, r.json()["error"]["code"]) == (503, "unavailable"), r.text[:300]


async def test_a_replacement_keeps_the_look_it_says_nothing_of(client: Client) -> None:
    async with client() as c:
        made = await create(c, [{**text("Rent is due monthly."), "attrs": {"style": "quote"}}])
        op = {"op": "replace", "id": made["pieces"][0]["id"], "piece": text("Rent is due weekly.")}
        r = await edit(c, made["id"], [op], base=made["revision"])
    assert r.json()["data"]["pieces"][0]["attrs"] == {"style": "quote", "align": None}, r.text[:300]


def test_an_answered_question_keeps_which_of_the_two_answered_it() -> None:
    choice = {"id": "c1", "documentId": "fil_1", "pieceId": None, "label": "Lease", "unavailable": "gone"}
    asked = DocumentQuestion.model_validate(
        {"id": "q1", "text": "Which one?", "choices": [choice], "answer": {"text": "c1", "choiceId": None}}
    )
    assert asked.wire()["answer"] == {"choiceId": None, "text": "c1"}
    with pytest.raises(ValidationError):
        DocumentQuestion.model_validate({"id": "q1", "text": "Which one?", "choices": [], "answer": {}})


def test_a_page_change_holds_the_fields_sent_and_no_others() -> None:
    op = p.OPERATION.validate_python({"op": "setPage", "page": {"size": "Letter"}})
    assert isinstance(op, p.SetPage)
    assert op.wire() == {"op": "setPage", "page": {"size": "Letter"}}
    cleared = {"op": "setPage", "page": {"firstHeader": None}}
    op = p.OPERATION.validate_python(cleared)
    assert isinstance(op, p.SetPage)
    assert op.model_dump(mode="json", by_alias=True, exclude_unset=True) == cleared
    with pytest.raises(ValidationError):
        p.OPERATION.validate_python({"op": "setPage", "page": {"size": None}})


async def test_a_refused_save_names_what_others_wrote_and_every_id(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("One."), text("Two.")])
        one, two = (x["id"] for x in made["pieces"])
        await edit(c, made["id"], [{"op": "replace", "id": one, "piece": text("One typed.")}], base=1)
        await edit(c, made["id"], [{"op": "replace", "id": two, "piece": text("Two typed.")}], base=2)
        r = await edit(c, made["id"], [{"op": "replace", "id": one, "piece": text("One again.")}], base=1)
    details = r.json()["error"]["details"]
    assert (r.status_code, details["revision"], details["others"], details["ids"]) == (409, 3, [one, two], [one, two])
    assert [x["text"] for x in details["pieces"]] == ["One typed.", "Two typed."]


async def test_a_save_says_what_others_wrote_and_not_that_nothing_else_moved(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("One."), text("Two.")])
        one, two = (x["id"] for x in made["pieces"])
        await edit(c, made["id"], [{"op": "replace", "id": one, "piece": text("One typed.")}], base=1)
        r = await edit(c, made["id"], [{"op": "replace", "id": two, "piece": text("Two typed.")}], base=1)
    saved = r.json()["data"]
    assert (saved["changed"], saved["others"], saved["leftovers"]) == ([two], [one], None), r.text[:300]
    assert [x["text"] for x in saved["pieces"]] == ["One typed.", "Two typed."]


async def test_an_edit_that_names_no_writer_saves_nothing(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Rent is due monthly.")])
        op = {"op": "insert", "after": "start", "piece": text("Again.")}
        r = await c.post(f"{WRITTEN}/{made['id']}/edits", json={"baseRevision": 1, "ops": [op]}, headers=OPS)
        after = (await c.get(f"{WRITTEN}/{made['id']}", headers=OPS)).json()["data"]
    assert (r.status_code, after["revision"]) == (400, 1), r.text[:300]


async def test_a_chat_named_on_an_edit_is_not_taken_for_recorded(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Rent is due monthly.")])
        op = {"op": "replace", "id": made["pieces"][0]["id"], "piece": text("Rent is due weekly.")}
        body = {"baseRevision": 1, "ops": [op], "sittingId": "s1", "threadId": "th_1"}
        r = await c.post(f"{WRITTEN}/{made['id']}/edits", json=body, headers=OPS)
    assert r.status_code == 503, r.text[:300]


async def test_a_title_is_held_to_the_same_rule_as_on_create(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("Rent is due monthly.")])
        r = await edit(c, made["id"], [{"op": "setTitle", "title": "Lease\nterms"}], base=1)
    refused = r.json()["error"]
    assert (r.status_code, refused["code"], refused["details"]["field"]) == (422, "invalid_piece", "title"), r.text[
        :300
    ]


async def test_a_long_paste_is_one_save(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text(f"Line {n}.") for n in range(2100)])
        ops = [{"op": "insert", "after": "start", "piece": text(f"Pasted {n}.")} for n in range(300)]
        r = await edit(c, made["id"], ops, base=1)
    assert (r.status_code, len(r.json()["data"]["ids"])) == (200, 2400), r.text[:300]


def test_a_reply_can_tell_of_an_item_that_is_deleted_or_is_not_a_document() -> None:
    assert {"kind", "unavailable"} <= set(TurnItem.model_fields)


async def test_the_published_file_names_what_a_refused_save_carries(client: Client) -> None:
    async with client() as c:
        published = (await c.get("/openapi.json")).json()
    answers = published["paths"][f"{WRITTEN}/{{document_id}}/edits"]["post"]["responses"]
    named = {s: answers[s]["content"]["application/json"]["schema"]["$ref"].rsplit("/")[-1] for s in ("409", "422")}
    assert named == {"409": "StaleRefusal", "422": "PieceRefusal"}, named
    shapes = published["components"]["schemas"]
    assert {"revision", "others", "ids", "pieces"} <= set(shapes["StaleDetails"]["properties"])
    assert "reason" in shapes["ChangedDetails"]["properties"] and "field" in shapes["PieceDetails"]["properties"]


async def test_a_cell_someone_else_changed_names_its_sheet(client: Client) -> None:
    async with client() as c:
        sheets = [{"kind": "sheet", "name": n, "cells": {"A1": "Item"}} for n in ("Budget", "Fees")]
        made = await create(c, sheets, kind="sheet")
        first, second = (x["id"] for x in made["pieces"])
        await edited(c, made["id"], [{"op": "setCells", "id": first, "cells": {"B2": 1}}], base=1)
        saved = await edited(c, made["id"], [{"op": "setCells", "id": second, "cells": {"B2": 2}}], base=1)
        assert saved["others"] == [first], saved


async def test_an_item_over_its_size_is_named_too_large(client: Client) -> None:
    async with client() as c:
        body = {"kind": "document", "title": "Long", "pieces": [text("x" * 10_000)] * 250}
        r = await c.post(WRITTEN, json=body, headers=OPS)
    assert (r.status_code, r.json()["error"]["code"]) == (422, "item_too_large"), r.text[:200]


async def test_figures_facts_and_a_signature_are_held_with_empty_words_and_within_their_counts(client: Client) -> None:
    tile = {"value": "", "label": "", "note": ""}
    party = {"for": "", "name": "", "role": ""}
    sent: list[dict[str, Any]] = [
        {"kind": "figures", "items": [tile, {"value": "7.25%", "label": "Rate", "note": ""}]},
        {"kind": "facts", "rows": [["", ""]]},
        {"kind": "signature", "parties": [party]},
        {"kind": "table", "columns": ["Item"], "rows": [[""]], "title": "Costs", "sourceNote": "Quotes"},
        text("After."),
        {
            "kind": "chart",
            "type": "line",
            "categories": ["2026"],
            "series": [{"name": "Sales", "values": [1]}],
            "title": "",
            "unit": "",
            "sourceNote": "",
            "target": {"value": 2, "label": ""},
            "attrs": {"labels": "ends", "height": 40},
        },
    ]
    over: list[dict[str, Any]] = [
        {"kind": "figures", "items": [tile]},
        {"kind": "figures", "items": [tile] * 5},
        {"kind": "facts", "rows": []},
        {"kind": "facts", "rows": [["a", "b", "c"]]},
        {"kind": "signature", "parties": [party] * 5},
    ]
    async with client() as c:
        made = await create(c, sent)
        read = (await c.get(f"{WRITTEN}/{made['id']}", headers=OPS)).json()["data"]
        listed = (await c.get(WRITTEN, headers=OPS)).json()["data"]["data"]
        body = {"baseRevision": made["revision"], "sittingId": "s1"}
        refused = [
            await c.post(
                f"{WRITTEN}/{made['id']}/edits",
                json={**body, "ops": [{"op": "insert", "after": "start", "piece": piece}]},
                headers=OPS,
            )
            for piece in over
        ]
    held = [{k: v for k, v in piece.items() if k in sent[n]} for n, piece in enumerate(read["pieces"])]
    assert held == sent
    assert [r.status_code for r in refused] == [422] * len(over), [r.text[:200] for r in refused]
    # The list's small page goes past what it cannot draw.
    assert [x["kind"] for x in listed[0]["preview"]] == ["table", "text", "chart"]
