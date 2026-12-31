# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A document made in one call with its page, look and facts, and what is left to fill in on every answer. By failure
mode: a document made from a template opens without its page, look or facts, or half made after one bad setting; a
colleague's private picture is taken as its logo; a place stays marked after it is written over, or loses its mark
when a save says nothing of it; the number of things left differs between two answers of one version."""

from __future__ import annotations

from typing import Any

import httpx

from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, edited, listed, read, text
from tests.test_written_access import MAKER, _private, _said, _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_changes import _since  # pyright: ignore[reportPrivateUsage]
from tests.test_written_undo import _redone, _undone  # pyright: ignore[reportPrivateUsage]
from tests.test_written_versions import _restore  # pyright: ignore[reportPrivateUsage]

client = test_api.client

SECURES, WHY, INSURED = "[Say what secures the loan.]", "[Say why.]", "[Name the insurance.]"
PARTS: list[dict[str, Any]] = [
    {"kind": "cover", "title": "Loan proposal", "subtitle": "{client}"},
    {"kind": "text", "text": "{lender} offers {client} a loan of {amount}."},
]
LETTER = {"op": "setPage", "page": {"size": "Letter", "header": {"right": [[{"kind": "text", "text": "{lender}"}]]}}}
LOOK = {"op": "setTheme", "theme": {"chart": ["1B8060", "C98412", "2F6FA8"]}}
FACTS: list[dict[str, Any]] = [
    {"op": "setField", "name": "client", "label": "Borrower", "type": "text", "required": True, "value": "Alder LLC"},
    {"op": "setField", "name": "lender", "label": "Lender", "type": "text", "required": True, "value": ""},
    {"op": "setField", "name": "amount", "label": "Loan amount", "type": "money", "required": True, "value": ""},
]


async def _made(c: httpx.AsyncClient, pieces: list[dict[str, Any]], ops: list[dict[str, Any]]) -> httpx.Response:
    body = {"kind": "document", "title": "Loan proposal for Alder", "pieces": pieces, "ops": ops}
    return await c.post(WRITTEN, json=body, headers=OPS)


def _places(item: dict[str, Any], part: str) -> list[str]:
    return next(x for x in item["pieces"] if x["id"] == part).get("toConfirm") or []


async def test_a_document_starts_with_its_page_look_and_facts_or_not_at_all(client: Client, tenant: str) -> None:
    async with client() as c:
        made = await _made(c, PARTS, [LETTER, LOOK, *FACTS])
        assert made.status_code == 201, made.text[:300]
        new = _data(made)
        item = await read(c, new["id"])
        assert (new["revision"], item["revision"], item["version"]) == (1, 1, 1)
        assert (item["page"]["size"], item["page"]["header"]["right"][0][0]["text"]) == ("Letter", "{lender}")
        assert item["theme"]["chart"] == ["1B8060", "C98412", "2F6FA8"]
        assert item["fields"] == {"client": "Alder LLC"}
        labels = {name: (info.get("label"), bool(info.get("required"))) for name, info in item["fieldInfo"].items()}
        assert labels == {"client": ("Borrower", True), "lender": ("Lender", True), "amount": ("Loan amount", True)}
        assert [x["kind"] for x in item["pieces"]] == ["cover", "text"]
        versions = _data(await c.get(f"{WRITTEN}/{new['id']}/versions", headers=OPS))["data"]
        assert len(versions) == 1, "the page, the look and the facts are in version 1, not in a save after it"

        # One setting that cannot be kept, a change that is no setting, or too many: no document at all.
        unkept = await _made(c, PARTS, [LETTER, LOOK, {"op": "setField", "name": "Client", "value": "x"}])
        assert _said(unkept) == (422, "invalid_piece"), unkept.text[:200]
        # A body of the wrong shape is refused as any such body is.
        bad: list[list[dict[str, Any]]] = [
            [LETTER, {"op": "setPage", "page": {"size": "Postcard"}}],
            [LETTER, {"op": "insert", "piece": text("One more.")}],
            [LETTER, {"op": "delete", "id": "pc_1"}],
            [{"op": "setField", "name": f"fact{n}", "value": "x"} for n in range(61)],
        ]
        for ops in bad:
            refused = await _made(c, PARTS, ops)
            assert refused.status_code in (400, 422), (ops[-1], refused.text[:200])
        assert await listed(c) == [new["id"]]

        # A colleague's private picture is no logo of mine, in the header or on the cover.
        _signed_as(c, tenant, email="lena@harborpine.example")
        theirs = (await _private(c))["file"]["id"]
        _signed_as(c, tenant, email=MAKER)
        picture = {"kind": "image", "fileId": theirs, "widthMm": 40, "alt": "Logo"}
        in_header = {"op": "setPage", "page": {"size": "Letter", "header": {"left": [[picture]]}}}
        on_cover = [{**PARTS[0], "logoFileId": theirs}, PARTS[1]]
        for refused in (await _made(c, PARTS, [in_header, *FACTS]), await _made(c, on_cover, [LETTER, *FACTS])):
            assert _said(refused) == (422, "bad_picture"), refused.text[:200]
        assert await listed(c) == [new["id"]]
        mine = (await _private(c))["file"]["id"]
        own = {"op": "setPage", "page": {"size": "Letter", "header": {"left": [[{**picture, "fileId": mine}]]}}}
        assert (await _made(c, [{**PARTS[0], "logoFileId": mine}, PARTS[1]], [own])).status_code == 201


async def test_a_place_and_the_count_follow_every_save(client: Client) -> None:
    pieces: list[dict[str, Any]] = [
        {"kind": "text", "text": "{lender} offers {client} a loan."},
        {"kind": "text", "text": f"Security. {SECURES}", "toConfirm": [SECURES]},
        {"kind": "text", "text": f"Purpose. {WHY}", "toConfirm": [WHY]},
        {"kind": "list", "ordered": False, "items": ["Our checks are complete", INSURED], "toConfirm": [INSURED]},
    ]
    async with client() as c:
        made = await create(c, pieces)
        doc = made["id"]
        opening, security, purpose, conditions = (x["id"] for x in made["pieces"])
        assert made["toFill"]["count"] == 5, "two facts without a value and three places"
        new = await edited(c, doc, FACTS[:2], base=made["revision"])
        first = new["revision"]
        # The lender and three places; the borrower has a value now.
        left = [(i["kind"], i.get("name"), i["words"], i.get("pieceId")) for i in new["toFill"]["items"]]
        assert left == [
            ("fact", "lender", "Lender", opening),
            ("place", None, SECURES, security),
            ("place", None, WHY, purpose),
            ("place", None, INSURED, conditions),
        ]
        assert new["toFill"]["count"] == 4
        assert (await read(c, doc))["toFill"] == new["toFill"]

        # A reply writes over one place and says nothing of places: that mark goes, with the save.
        over = [{"op": "replace", "id": security, "piece": text("Security. A charge on the ovens.")}]
        typed = await edited(c, doc, over, base=first, turn="tu_one")
        now = await read(c, doc)
        assert (_places(now, security), _places(now, purpose)) == ([], [WHY])
        assert typed["toFill"]["count"] == 3
        assert typed["toFill"] == now["toFill"] == (await _since(c, doc, first))["toFill"]

        # Undo, redo and restore each answer the number their version reads.
        undone = await _undone(c, doc, "tu_one", typed["revision"])
        back = await read(c, doc)
        assert _places(back, security) == [SECURES], "undo brings the place back marked"
        assert (undone["toFill"], back["toFill"]["count"]) == (back["toFill"], 4)
        redone = await _redone(c, doc, "tu_one", undone["revision"])
        assert (redone["toFill"]["count"], redone["toFill"]) == (3, (await read(c, doc))["toFill"])
        restored = _data(await _restore(c, doc, 2, redone["revision"]))
        again = await read(c, doc)
        assert (restored["toFill"], again["toFill"]["count"]) == (again["toFill"], 4)
        assert _places(again, security) == [SECURES]
        seen = restored["revision"]

        # A replace that says nothing of places keeps those that stand.
        more = [{"op": "replace", "id": purpose, "piece": text(f"Purpose, in short. {WHY}")}]
        seen = (await edited(c, doc, more, base=seen))["revision"]
        assert _places(await read(c, doc), purpose) == [WHY]
        # New brackets in the string where a place just ended are a place; in any other string they are words.
        longer, aside = "[Say why, in one line.]", "[ask the broker]"
        reworded = [
            {"op": "replace", "id": purpose, "piece": text(f"Purpose, in short. {longer}")},
            {
                "op": "replace",
                "id": conditions,
                "piece": {"kind": "list", "ordered": False, "items": [f"Our checks {aside}", "Fire and theft."]},
            },
        ]
        saved = await edited(c, doc, reworded, base=seen)
        now = await read(c, doc)
        assert (_places(now, purpose), _places(now, conditions)) == ([longer], [])
        assert saved["toFill"]["count"] == now["toFill"]["count"] == 3
        # A sent list decides by itself, and an empty one clears the marks.
        cleared: dict[str, Any] = {
            "op": "replace",
            "id": purpose,
            "piece": {**text(f"Purpose. {longer}"), "toConfirm": []},
        }
        seen = (await edited(c, doc, [cleared], base=saved["revision"]))["revision"]
        assert (await read(c, doc))["toFill"]["count"] == 2

        # A place is whole or gone: a text replacement that would end it without covering all of it is refused.
        cut = {"op": "replaceText", "id": security, "find": "secures", "with": "backs"}
        refused = await edit(c, doc, [cut], base=seen)
        assert refused.status_code == 422 and SECURES in refused.text, refused.text[:300]
        whole = {"op": "replaceText", "id": security, "find": SECURES, "with": "A charge on the ovens."}
        done = await edited(c, doc, [whole], base=seen)
        assert (done["toFill"]["count"], _places(await read(c, doc), security)) == (1, [])


TYPED: list[tuple[str, str, str]] = [
    ("amount", "money", "480000"),
    ("fee", "money", "-1250.50"),
    ("rate", "rate", "7.5"),
]
AS_TYPED: list[tuple[str, str, str]] = [
    ("signed", "money", "$480000"),
    ("spaced", "money", "480 000"),
    ("worded", "money", "USD 480000"),
    ("marked", "rate", "7.5 % a year"),
    ("small", "money", "950"),
    ("year", "number", "2026"),
    ("account", "text", "480000"),
]


async def test_a_bare_number_reads_as_money_or_percent_and_anything_else_stays_as_typed(
    client: Client, tenant: str
) -> None:
    facts = [{"op": "setField", "name": n, "type": t, "value": v} for n, t, v in (*TYPED, *AS_TYPED)]
    async with client() as c:
        new = _data(await _made(c, PARTS, facts))
        held = (await read(c, new["id"]))["fields"]
        assert {n: held[n] for n, *_ in TYPED} == {"amount": "480,000", "fee": "-1,250.50", "rate": "7.5%"}
        assert {n: held[n] for n, *_ in AS_TYPED} == {n: v for n, _, v in AS_TYPED}

        # By hand or by chat: the value alone is sent, and the fact's own type says how it reads.
        await edited(c, new["id"], [{"op": "setField", "name": "amount", "value": "52000"}], base=1)
        assert (await read(c, new["id"]))["fields"]["amount"] == "52,000"

        # A bare amount takes the sign of the document's other amounts, unless they do not agree.
        offer = [
            {"op": "setField", "name": n, "type": "money", "value": v} for n, v in (("loan", "$300,000"), ("due", ""))
        ]
        other = _data(await _made(c, PARTS, offer))["id"]
        await edited(c, other, [{"op": "setField", "name": "due", "value": "5933.29"}], base=1)
        assert (await read(c, other))["fields"]["due"] == "$5,933.29"
