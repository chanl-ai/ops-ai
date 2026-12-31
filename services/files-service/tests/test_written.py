# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A written item (a document, a deck or a sheet) is a list of pieces with lasting ids, edited by a person typing and
by an agent through one route. By failure mode, through the routes only: an agent's edit wiping what a person typed in
another piece (E1); two edits of one piece both kept (E2); an edit changing a piece nobody named (E3); a repeated edit
of one turn inserting twice (E4); half of a call stored (E5); a text replacement landing in the wrong place (E6); a
piece lost or changed by a save and a reopen (E7); a piece no screen can draw being stored (E8); a person who may not
write saving anyway (E9); a person's save sent
again after its reply was lost inserting twice (E11); a picture deleted while an item still shows it (E12); markup in
a text changed by the store or served as a page (E13); an agent's edit that changes nothing answered as saved, so the
agent tells the person of a change that was never made (E14); a member with no right to the team's files opening an
item by its id (W1); another team reaching one (W2).

The names these tests hold the routes to are in `create`, `edit` and `read` below. A piece says what it is in `kind`,
an edit operation in `op`. The details of a 409 `stale_piece` are `revision` and `pieces`."""

from __future__ import annotations

import base64
import uuid
from typing import Annotated, Any, cast

import httpx
from fastapi import FastAPI, Header, Request

from ops_access import BUILTIN_GRIDS, encode_grid
from ops_files.tenant_files import TenantFiles, Who
from ops_identity import Principal, current_caller, current_principal
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, SECURITY, Client, _data  # pyright: ignore[reportPrivateUsage]

# The files tests' app fixture, defined beside the API tests.
client = test_api.client

WRITTEN = "/v1/files/written"
# Text a careless store changes: letters outside ASCII, a character outside the basic plane, spaces at the end.
CASH = "Cash is 18% of the portfolio, about 4 200 €.  \nNo change since Zoë's review. 🌱\n"
NEXT = "Nästa möte: to confirm.\t \n\n"
EDUCATION = "We discussed saving for two children."
FEES = {"kind": "table", "columns": ["Fund", "Fee"], "rows": [["Global equity", "0.4%"], ["Bonds", "0.2%"]]}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def text(words: str) -> dict[str, Any]:
    return {"kind": "text", "text": words}


def slide(title: str, *elements: dict[str, Any], layout: str = "content") -> dict[str, Any]:
    return {"kind": "slide", "layout": layout, "elements": [{"kind": "heading", "level": 1, "text": title}, *elements]}


async def create(
    c: httpx.AsyncClient,
    pieces: list[dict[str, Any]] | None = None,
    *,
    kind: str = "document",
    title: str = "Annual review letter",
    headers: dict[str, str] = OPS,
) -> dict[str, Any]:
    """A new item at revision 1. Reply: `id`, `kind`, `title`, `revision`, `pieces` (each with an `id` the server
    gave, as has each of a slide's `elements`), `mayEdit`."""
    body: dict[str, Any] = {"kind": kind, "title": title}
    if pieces is not None:
        body["pieces"] = pieces
    r = await c.post(WRITTEN, json=body, headers=headers)
    assert r.status_code == 201, f"POST {WRITTEN} answered {r.status_code}: {r.text[:200]}"
    return _data(r)


async def memo(c: httpx.AsyncClient) -> tuple[str, int, list[str]]:
    """A document of three paragraphs: its id, its revision and the paragraphs' ids in order."""
    made = await create(c, [text(CASH), text(EDUCATION), text(NEXT)])
    return made["id"], made["revision"], [p["id"] for p in made["pieces"]]


async def edit(
    c: httpx.AsyncClient,
    item: str,
    ops: list[dict[str, Any]],
    *,
    base: int,
    turn: str | None = None,
    sitting: str | None = None,
    sources: list[dict[str, Any]] | None = None,
    headers: dict[str, str] = OPS,
) -> httpx.Response:
    """Saves `ops` from the revision the editor last read; all of them or none. `turn` is an agent's reply and
    `sitting` a person's stretch of typing; each is one version. `sources` say where the written pieces' facts came
    from. Reply: `revision`, `version` and `changed`, the ids of the pieces this call wrote."""
    body: dict[str, Any] = {"baseRevision": base, "ops": ops}
    # An edit names its writer; one that names none here is a stretch of typing of its own.
    if turn is None and sitting is None:
        sitting = uuid.uuid4().hex
    if turn is not None:
        body["turnId"] = turn
    if sitting is not None:
        body["sittingId"] = sitting
    if sources is not None:
        body["sources"] = sources
    return await c.post(f"{WRITTEN}/{item}/edits", json=body, headers=headers)


async def edited(
    c: httpx.AsyncClient,
    item: str,
    ops: list[dict[str, Any]],
    *,
    base: int,
    turn: str | None = None,
    sitting: str | None = None,
) -> dict[str, Any]:
    r = await edit(c, item, ops, base=base, turn=turn, sitting=sitting)
    assert r.status_code == 200, f"POST edits answered {r.status_code}: {r.text[:200]}"
    return _data(r)


async def picture(c: httpx.AsyncClient, headers: dict[str, str] = OPS, *, sensitivity: str | None = None) -> str:
    """A picture in Files, scanned and ready to be used in an item: its file id."""
    body = {"name": "logo.png", "size": len(PNG), "mime": "image/png", "purpose": "chat_attachment"}
    if sensitivity is not None:
        body["sensitivity"] = sensitivity
    ticket = _data(await c.post("/v1/files/uploads", json=body, headers=headers))
    put = await c.put(ticket["uploadUrl"], content=PNG, headers={**headers, **ticket["headers"]})
    assert put.status_code == 204, put.text
    done = await c.post(f"/v1/files/uploads/{ticket['fileId']}/complete", headers=headers)
    return str(_data(done)["file"]["id"])


async def read(c: httpx.AsyncClient, doc: str, *, revision: int | None = None) -> dict[str, Any]:
    """The item as stored, the newest revision when none is named. Reply: as `create`."""
    r = await c.get(f"{WRITTEN}/{doc}", params={} if revision is None else {"revision": revision}, headers=OPS)
    assert r.status_code == 200, f"GET {WRITTEN}/{doc} answered {r.status_code}: {r.text[:200]}"
    return _data(r)


async def listed(c: httpx.AsyncClient, headers: dict[str, str] = OPS, **params: str) -> list[str]:
    """The ids of the items the caller may open, newest first. Reply: a list page, its rows in `data`."""
    r = await c.get(WRITTEN, params=params, headers=headers)
    assert r.status_code == 200, f"GET {WRITTEN} answered {r.status_code}: {r.text[:200]}"
    return [row["id"] for row in _data(r)["data"]]


def by_id(item: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in item["pieces"]}


def shaped(got: Any, like: Any) -> Any:
    """`got` cut down to the names `like` holds, so what was sent is compared and an id the server added is not."""
    if isinstance(like, dict) and isinstance(got, dict):
        sent, stored = cast(dict[str, Any], like), cast(dict[str, Any], got)
        return {name: shaped(stored.get(name), value) for name, value in sent.items()}
    if isinstance(like, list) and isinstance(got, list):
        sent_rows, stored_rows = cast(list[Any], like), cast(list[Any], got)
        if len(sent_rows) == len(stored_rows):
            return [shaped(g, s) for g, s in zip(stored_rows, sent_rows, strict=True)]
    return cast(Any, got)


def ids(pieces: list[dict[str, Any]]) -> list[str]:
    """The id of every piece and of every element on a slide."""
    return [x.get("id", "") for p in pieces for x in (p, *p.get("elements", []))]


async def removed(c: httpx.AsyncClient, tenant: str, doc: str) -> None:
    """No route deletes a written item: the service's own delete, as retention calls it."""
    app = cast(FastAPI, cast(httpx.ASGITransport, c._transport).app)  # pyright: ignore[reportPrivateUsage]
    files = cast(TenantFiles, app.state.files)
    with isolation.scope(tenant, "team_ops"):
        await files.delete(Who(tenant, "team_ops", "retention"), doc, written=True)


async def filed(c: httpx.AsyncClient, tenant: str, doc: str) -> dict[str, Any]:
    """A written item's file as the service holds it: no file route answers it."""
    app = cast(FastAPI, cast(httpx.ASGITransport, c._transport).app)  # pyright: ignore[reportPrivateUsage]
    files = cast(TenantFiles, app.state.files)
    with isolation.scope(tenant, "team_ops"):
        row = await files.owned_row(doc)
        return files.detail(row, None).model_dump(mode="json", by_alias=True)


async def test_an_agents_table_and_a_persons_paragraph_from_one_base_are_both_kept(client: Client) -> None:
    """E1. A person shortens one paragraph while an agent's turn, holding the revision it read before, adds a table
    under that same paragraph. Neither names a piece the other wrote, so the agent's edit is saved on the newest."""
    async with client() as c:
        doc, seen, (cash, education, closing) = await memo(c)
        typed = await edited(
            c, doc, [{"op": "replaceText", "id": education, "find": "two children", "with": "Ada and Sam"}], base=seen
        )

        late = await edit(c, doc, [{"op": "insert", "after": education, "piece": FEES}], base=seen, turn="turn_2")

        assert late.status_code == 200, f"the agent's edit from revision {seen} answered {late.text[:200]}"
        saved, after = _data(late), await read(c, doc)
        assert (typed["revision"], saved["revision"], after["revision"]) == (seen + 1, seen + 2, seen + 2)
        order = [p["id"] for p in after["pieces"]]
        assert order[:2] == [cash, education] and order[3:] == [closing] and saved["changed"] == [order[2]], after
        assert by_id(after)[education]["text"] == "We discussed saving for Ada and Sam."
        assert shaped(after["pieces"][2], FEES) == FEES


async def test_a_second_edit_of_one_piece_is_refused_with_the_piece_as_it_is_now(client: Client) -> None:
    """E2. Both changed the same paragraph: the later one is told, with the paragraph as stored, and the person's
    text stays. An insert is refused the same way only when the piece it goes after is gone."""
    mine = "Two children; a plan each."
    async with client() as c:
        doc, seen, (_, education, closing) = await memo(c)
        typed = await edited(c, doc, [{"op": "replace", "id": education, "piece": text(mine)}], base=seen)

        late = await edit(
            c,
            doc,
            [{"op": "replaceText", "id": education, "find": "two children", "with": "three children"}],
            base=seen,
            turn="turn_2",
        )

        assert late.status_code == 409, late.text[:200]
        error = late.json()["error"]
        assert error["code"] == "stale_piece", error
        assert error["details"]["revision"] == typed["revision"], error
        assert [(p["id"], p["text"]) for p in error["details"]["pieces"]] == [(education, mine)], error
        after = await read(c, doc)
        assert (after["revision"], by_id(after)[education]["text"]) == (typed["revision"], mine)

        gone = await edited(c, doc, [{"op": "delete", "id": closing}], base=after["revision"])
        orphan = await edit(c, doc, [{"op": "insert", "after": closing, "piece": FEES}], base=seen, turn="turn_3")
        assert (orphan.status_code, orphan.json()["error"]["code"]) == (409, "stale_piece"), orphan.text[:200]
        assert (await read(c, doc))["revision"] == gone["revision"]


async def test_an_edit_leaves_every_other_slide_and_its_elements_as_they_were(client: Client) -> None:
    """E3. One slide is replaced and one is added: the slides nobody named keep their ids, their order and every
    element on them, and the replaced slide keeps its id."""
    deck = [
        slide("Annual review", text("Harbor Pine, March"), layout="title"),
        slide("Where the money is", text(CASH), FEES),
        slide("Next steps", {"kind": "list", "ordered": True, "items": ["Sign the plan", "Meet in March"]}),
    ]
    rewritten = slide("Where the money is now", text("Cash is 12% of the portfolio."))
    added = slide("Education plan", text(EDUCATION))
    async with client() as c:
        made = await create(c, deck, kind="deck")
        first, second, third = (p["id"] for p in made["pieces"])
        before = by_id(await read(c, made["id"]))

        saved = await edited(
            c,
            made["id"],
            [{"op": "replace", "id": second, "piece": rewritten}, {"op": "insert", "after": first, "piece": added}],
            base=made["revision"],
            turn="turn_2",
        )

        after = await read(c, made["id"])
        order = [p["id"] for p in after["pieces"]]
        assert (order[0], order[2], order[3]) == (first, second, third) and order[1] not in before, order
        assert (by_id(after)[first], by_id(after)[third]) == (before[first], before[third])
        assert sorted(saved["changed"]) == sorted([second, order[1]]), saved
        assert shaped(by_id(after)[second], rewritten) == rewritten


async def test_the_same_insert_sent_twice_in_one_turn_adds_one_table(client: Client) -> None:
    """E4. A model's reply repeats its edit: the same operations, turn and base again are answered with the revision
    the first made and store nothing."""
    async with client() as c:
        doc, seen, (_, education, _) = await memo(c)
        ops = [{"op": "insert", "after": education, "piece": FEES}]
        first = await edited(c, doc, ops, base=seen, turn="turn_2")

        again = await edited(c, doc, ops, base=seen, turn="turn_2")

        after = await read(c, doc)
        assert [p["kind"] for p in after["pieces"]].count("table") == 1, [p["kind"] for p in after["pieces"]]
        assert (again["revision"], again["changed"]) == (first["revision"], first["changed"]), again
        assert (first["revision"], after["revision"]) == (seen + 1, seen + 1)


async def test_one_op_that_cannot_apply_stores_none_of_its_call(client: Client) -> None:
    """E5. The first two operations are good and the third finds no text to replace: nothing of the call is stored,
    and the two good ones alone are."""
    async with client() as c:
        doc, seen, (cash, education, closing) = await memo(c)
        before = await read(c, doc)
        good = [
            {"op": "insert", "after": "start", "piece": {"kind": "heading", "level": 1, "text": "Annual review"}},
            {"op": "replace", "id": cash, "piece": text("Cash is 12% of the portfolio.")},
        ]
        bad = {"op": "replaceText", "id": closing, "find": "a sentence that is not there", "with": "4 March"}

        refused = await edit(c, doc, [*good, bad], base=seen, turn="turn_2")

        assert refused.status_code == 422, refused.text[:200]
        assert await read(c, doc) == before
        saved = await edited(c, doc, good, base=seen, turn="turn_3")
        after = await read(c, doc)
        assert (saved["revision"], len(after["pieces"])) == (seen + 1, 4)
        assert by_id(after)[education] == by_id(before)[education]


async def test_replace_text_that_matches_nowhere_or_twice_changes_nothing(client: Client) -> None:
    """E6. Text found once is replaced where it stands. Found nowhere, or in two places, it is refused: the editor
    read something else, or cannot say which place it meant."""
    twice = "The plan is to save. The plan is reviewed in March."
    async with client() as c:
        made = await create(c, [text(twice)])
        doc, piece = made["id"], made["pieces"][0]["id"]

        answers = {
            find: await edit(c, doc, [{"op": "replaceText", "id": piece, "find": find, "with": "goal"}], base=1)
            for find in ("budget", "plan")
        }

        assert {find: r.status_code for find, r in answers.items()} == {"budget": 422, "plan": 422}
        unchanged = await read(c, doc)
        assert (unchanged["revision"], unchanged["pieces"][0]["text"]) == (1, twice)
        await edited(c, doc, [{"op": "replaceText", "id": piece, "find": "reviewed in March", "with": "set"}], base=1)
        assert (await read(c, doc))["pieces"][0]["text"] == "The plan is to save. The plan is set."


async def test_every_piece_kind_reads_back_as_written_for_each_kind_of_item(client: Client) -> None:
    """E7. Each kind of piece is saved, then read by an app that never held it: what comes back is what was sent,
    every piece and every element on a slide has an id of its own, and a cell edit keeps the cells it did not name."""
    chart = {
        "kind": "chart",
        "type": "bar",
        "categories": ["2024", "2025"],
        "series": [{"name": "Cash €", "values": [4200, 3900.5]}, {"name": "Bonds", "values": [0, 1200]}],
    }
    cells = {"A1": "Item", "B1": "Cost €", "A2": "Zoë's course", "B2": 120, "B3": 80.5, "B5": "=SUM(B2:B4)"}
    async with client() as c:
        image = {"kind": "image", "fileId": await picture(c), "alt": "Harbor Pine logo"}
        sent: dict[str, list[dict[str, Any]]] = {
            "document": [
                {"kind": "heading", "level": 2, "text": "Your cash holding"},
                text(CASH),
                {"kind": "list", "ordered": False, "items": ["Keep 4 200 € in cash", NEXT]},
                FEES,
                chart,
                image,
                {"kind": "pageBreak"},
                text(EDUCATION),
            ],
            "deck": [
                slide("Annual review", text(CASH), layout="title"),
                slide("Fees", FEES, {**chart, "type": "pie"}, image, {"kind": "list", "ordered": True, "items": ["A"]}),
            ],
            "sheet": [
                {"kind": "sheet", "name": "Budget", "cells": cells},
                {"kind": "sheet", "name": "Année 2", "cells": {"A1": "=Budget!B5", "C3": "🌱"}},
            ],
        }
        made = {kind: await create(c, pieces, kind=kind) for kind, pieces in sent.items()}
        budget = made["sheet"]["pieces"][0]["id"]
        change = {"op": "setCells", "id": budget, "cells": {"B3": 95, "A1": None, "C1": "=B5*2"}}
        await edited(c, made["sheet"]["id"], [change], base=1)
    # A second app on the same database and storage: nothing of the first process is left.
    async with client() as c:
        for kind, pieces in sent.items():
            first, kept = made[kind], await read(c, made[kind]["id"], revision=1)
            assert (first["kind"], first["revision"], kept["kind"]) == (kind, 1, kind)
            assert kept["pieces"] == first["pieces"], f"a {kind} read back differs from what its create answered"
            assert shaped(kept["pieces"], pieces) == pieces, f"a {kind} read back differs from what was sent"
            given = ids(kept["pieces"])
            assert all(given) and len(set(given)) == len(given), f"{kind}: ids {given}"
        now = await read(c, made["sheet"]["id"])
        expected = {"B1": "Cost €", "A2": "Zoë's course", "B2": 120, "B3": 95, "B5": "=SUM(B2:B4)", "C1": "=B5*2"}
        assert (now["revision"], by_id(now)[budget]["cells"]) == (2, expected)
        assert now["pieces"][1] == made["sheet"]["pieces"][1]


async def test_a_malformed_or_foreign_piece_is_refused_on_create_and_on_edit(client: Client) -> None:
    """E8. A piece the screens and the Office export cannot draw is never stored: a table row shorter than its
    columns, a sheet inside a document, an image naming a web address, a kind that does not exist."""
    bad: dict[str, dict[str, Any]] = {
        "a short row": {**FEES, "rows": [["Global equity", "0.4%"], ["Bonds"]]},
        "a sheet in a document": {"kind": "sheet", "name": "Budget", "cells": {"A1": "Item"}},
        "a web address for an image": {"kind": "image", "fileId": "https://example.com/logo.png", "alt": "Logo"},
        "an unknown kind": {"kind": "script", "text": "alert(1)"},
    }
    async with client() as c:
        doc, seen, (cash, _, _) = await memo(c)
        held = len(await listed(c))
        on_create = {
            why: await c.post(WRITTEN, json={"kind": "document", "title": "Letter", "pieces": [piece]}, headers=OPS)
            for why, piece in bad.items()
        }
        on_edit = {
            why: await edit(c, doc, [{"op": "insert", "after": cash, "piece": piece}], base=seen)
            for why, piece in bad.items()
        }

        assert {why: r.status_code for why, r in on_create.items()} == dict.fromkeys(bad, 422)
        assert {why: r.status_code for why, r in on_edit.items()} == dict.fromkeys(bad, 422)
        assert (len(await listed(c)), (await read(c, doc))["revision"]) == (held, seen)
        # The same calls with a table whose rows are whole are taken.
        await edited(c, doc, [{"op": "insert", "after": cash, "piece": FEES}], base=seen)
        await create(c, [FEES], title="Letter")


def _untick_create(c: httpx.AsyncClient, tenant: str) -> None:
    """The next calls come from the maker, whose role an admin took making and changing documents off."""
    off = (("written", "create"), ("written", "edit"))
    kept = [g for g in BUILTIN_GRIDS["builder"] if (g[0], g[1]) not in off]

    async def as_person(request: Request, x_team_id: Annotated[str | None, Header()] = None) -> Principal:
        team = x_team_id or "team_ops"
        p = Principal(
            kind="person",
            sub="usr_james",
            email="james@harborpine.example",
            name="james",
            tenant_id=tenant,
            team_id=team,
            team_ids=[team],
            roles={team: "builder"},
            scopes=[],
            auth_method="session",
            security_team="team_security",
            access={team: ["builder"]},
            grids={"builder": encode_grid(kept)},
        )
        isolation.enter_caller(p, dev=False)
        return p

    app = cast(FastAPI, cast(httpx.ASGITransport, c._transport).app)  # pyright: ignore[reportPrivateUsage]
    app.dependency_overrides[current_caller] = as_person
    app.dependency_overrides[current_principal] = as_person


async def test_a_person_who_may_not_create_files_reads_may_edit_false_and_edits_nothing(
    client: Client, tenant: str
) -> None:
    """E9. A maker whose role may read their documents and not write them is told so by the read, and the server
    refuses their edit and their new item whatever the screen shows."""
    async with client() as c:
        doc, seen, (cash, _, _) = await memo(c)
        assert (await read(c, doc))["mayEdit"] is True
        _untick_create(c, tenant)

        opened = await read(c, doc)
        refused = [
            await edit(c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}], base=seen),
            await c.post(WRITTEN, json={"kind": "document", "title": "Letter"}, headers=OPS),
        ]

        assert (opened["mayEdit"], opened["revision"], by_id(opened)[cash]["text"]) == (False, seen, CASH)
        assert [r.status_code for r in refused] == [403, 403], [r.text[:120] for r in refused]
        assert await listed(c) == [doc]
        assert (await read(c, doc))["revision"] == seen


async def test_a_save_sent_again_in_one_sitting_adds_its_table_once(client: Client) -> None:
    """E11. A person's save whose reply was lost on the way is sent again: the same sitting, base and operations are
    answered with the revision the first made. The same table added on purpose, from the newer revision, is a second
    table."""
    async with client() as c:
        doc, seen, (_, education, _) = await memo(c)
        ops = [{"op": "insert", "after": education, "piece": FEES}]
        first = await edited(c, doc, ops, base=seen, sitting="sit_1")

        again = await edited(c, doc, ops, base=seen, sitting="sit_1")

        after = await read(c, doc)
        assert [p["kind"] for p in after["pieces"]].count("table") == 1, [p["kind"] for p in after["pieces"]]
        assert (again["revision"], again["changed"]) == (first["revision"], first["changed"]), again
        assert (first["revision"], after["revision"]) == (seen + 1, seen + 1)

        meant = await edited(c, doc, ops, base=first["revision"], sitting="sit_1")
        twice = await read(c, doc)
        assert meant["revision"] == seen + 2 and meant["changed"] != first["changed"], meant
        assert [p["kind"] for p in twice["pieces"]].count("table") == 2, [p["kind"] for p in twice["pieces"]]


async def test_an_agents_edit_that_changes_nothing_is_refused_and_the_editors_is_answered_with_the_revision(
    client: Client,
) -> None:
    """E14. The paragraph is replaced with the words it already holds. In an agent's turn that is refused and nothing
    is stored; from the editor, in a sitting, it is answered with the revision the item is at."""
    async with client() as c:
        doc, seen, (_, education, _) = await memo(c)
        before = await read(c, doc)
        as_it_reads = [{"op": "replace", "id": education, "piece": text(EDUCATION)}]

        refused = await edit(c, doc, as_it_reads, base=seen, turn="turn_2")

        assert refused.status_code == 422, refused.text[:200]
        assert await read(c, doc) == before
        typed = await edited(c, doc, as_it_reads, base=seen, sitting="sit_1")
        assert (typed["revision"], await read(c, doc)) == (seen, before), typed


async def test_a_picture_is_not_deleted_while_an_item_shows_it(client: Client, tenant: str) -> None:
    """E12. Deleting a picture that an item shows would leave a hole in it, so the delete is refused as it is for any
    file a record uses, until no item shows the picture: here one item drops it by an edit and the other is deleted
    by the service.
    Only what an item shows now holds its pictures; an earlier revision does not."""
    async with client() as c:
        logo = await picture(c)
        image = {"kind": "image", "fileId": logo, "alt": "Harbor Pine logo"}
        letter = await create(c, [text(CASH), image])
        deck = await create(c, [slide("Fees", image)], kind="deck", title="Fee deck")

        told = _data(await c.get(f"/v1/files/{logo}", headers=OPS))
        shown_twice = await c.delete(f"/v1/files/{logo}", headers=OPS)
        await edited(c, letter["id"], [{"op": "delete", "id": letter["pieces"][1]["id"]}], base=1)
        shown_once = await c.delete(f"/v1/files/{logo}", headers=OPS)
        kept = await c.get(f"/v1/files/{logo}/content", headers=OPS)
        await removed(c, tenant, deck["id"])
        free = await c.delete(f"/v1/files/{logo}", headers=OPS)

    assert (shown_twice.status_code, shown_once.status_code) == (409, 409), "a picture an item shows was deleted"
    assert told["canDelete"] is False and str(told["deleteBlockedBy"]).startswith("Used by"), told
    assert (kept.status_code, kept.content) == (200, PNG)
    assert free.status_code == 204, free.text[:200]


async def test_markup_in_a_title_or_a_text_is_kept_as_typed(client: Client) -> None:
    """E13. Text is stored exactly as given: whoever draws it makes it safe, so nothing is escaped twice. No file
    route serves the item's bytes."""
    title = "Q3/Q4 <b>x</b> review"
    markup = "Fees: <script>alert(1)</script> & <img src=x onerror=alert(2)> are 1%. &lt;kept&gt;"
    async with client() as c:
        made = await create(c, [text(markup)], title=title)
        kept = await read(c, made["id"])
        served = await c.get(f"/v1/files/{made['id']}/content", headers=OPS)

    assert (made["title"], kept["title"], kept["pieces"][0]["text"]) == (title, title, markup)
    assert served.status_code == 404, served.text[:200]


async def test_a_member_with_no_right_to_files_opens_no_written_item_by_its_id(client: Client) -> None:
    """W1. A role with no right to documents is refused on their routes; the file routes hold no document."""
    async with client() as builder:
        doc, revision, (cash, _, _) = await memo(builder)
        assert by_id(await read(builder, doc))[cash]["text"] == CASH
    async with client(role="chat_user") as chatter:
        refused = [
            await chatter.get(f"{WRITTEN}/{doc}", headers=OPS),
            await chatter.get(WRITTEN, headers=OPS),
            await chatter.get(f"/v1/files/{doc}", headers=OPS),
            await chatter.get(f"/v1/files/{doc}/content", headers=OPS),
            await chatter.post(f"/v1/files/{doc}/download-url", headers=OPS),
            await edit(chatter, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}], base=revision),
        ]
    assert [r.status_code for r in refused] == [403, 403, 404, 404, 404, 403], [r.text[:80] for r in refused]


async def test_another_teams_written_item_is_missing_on_its_own_routes(client: Client) -> None:
    """W2. The file routes are held by test_another_teams_file_is_missing_on_every_route; these are the new ones.
    The list holds the caller's team's items only, newest first, by kind and by a word of the title.

    Two things hide another team's rows: each query's own team filter, and the database's team policy on `files` and
    the written tables (`ops_store.schema.isolation_ddl`). This test proves the two together: with the filters alone
    removed it stays green, because the policy still hides the rows."""
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        deck = (await create(c, [slide("Fees")], kind="deck", title="Fee deck"))["id"]
        refused = [
            await c.get(f"{WRITTEN}/{doc}", headers=SECURITY),
            await edit(
                c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}], base=revision, headers=SECURITY
            ),
        ]
        assert [r.status_code for r in refused] == [404] * 2, [r.text[:80] for r in refused]
        assert by_id(await read(c, doc))[cash]["text"] == CASH
        assert await listed(c, SECURITY) == []
        assert (await listed(c), await listed(c, kind="deck"), await listed(c, search="review")) == (
            [deck, doc],
            [deck],
            [doc],
        )


async def previews(c: httpx.AsyncClient) -> dict[str, Any]:
    """Each listed item's `preview`, by the item's id."""
    r = await c.get(WRITTEN, headers=OPS)
    assert r.status_code == 200, f"GET {WRITTEN} answered {r.status_code}: {r.text[:200]}"
    return {row["id"]: row["preview"] for row in _data(r)["data"]}


async def test_a_listed_documents_preview_is_of_its_newest_version(client: Client) -> None:
    async with client() as c:
        made = await create(c, [text("We met in March.")])
        doc, paragraph = made["id"], made["pieces"][0]["id"]
        assert [p["text"] for p in (await previews(c))[doc]] == ["We met in March."]
        await edited(
            c, doc, [{"op": "replace", "id": paragraph, "piece": text("We met in May.")}], base=made["revision"]
        )
        assert [p["text"] for p in (await previews(c))[doc]] == ["We met in May."]


async def test_the_list_carries_only_the_short_top_of_an_item(client: Client) -> None:
    async with client() as c:
        long = "word " * 400
        letter = await create(c, [text(long), *(text(f"Paragraph {n}.") for n in range(2, 13))])
        paged = await create(c, [text("Page one."), {"kind": "pageBreak"}, text("Page two.")])
        deck = await create(c, [slide("Annual review", text(long))], kind="deck")
        got = await previews(c)
        words = [p["text"] for p in got[letter["id"]]]
        assert words[0].endswith("\u2026") and long.startswith(words[0][:-1]) and len(words[0]) < 300, words[0]
        assert words[1:] == [f"Paragraph {n}." for n in range(2, 9)]
        assert [p.get("text") for p in got[paged["id"]]] == ["Page one."]
        assert got[deck["id"]] == []
