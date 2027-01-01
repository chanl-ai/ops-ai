# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A written item is private to the person who made it: one test per way another caller could reach it."""

from __future__ import annotations

from typing import Annotated, Any, cast

import httpx
from fastapi import FastAPI, Header, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access import BUILTIN_GRIDS, Grant, encode_grid
from ops_files.tenant_files import Who
from ops_identity import Principal, current_caller, current_principal
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data, _kb, sign_in  # pyright: ignore[reportPrivateUsage]
from tests.test_file_events import events
from tests.test_written import PNG, WRITTEN, create, edit, listed, memo, picture, read, text

# The files tests' app fixture, defined beside the API tests.
client = test_api.client

NOWHERE = "fil_00000000000000000000000000000000"
MAKER = "james@harborpine.example"


def _app(c: httpx.AsyncClient) -> FastAPI:
    return cast(FastAPI, cast(httpx.ASGITransport, c._transport).app)  # pyright: ignore[reportPrivateUsage]


def _signed_as(
    c: httpx.AsyncClient,
    tenant: str,
    *,
    email: str,
    role: str = "builder",
    cells: list[Grant] | None = None,
    key: bool = False,
    sub: str | None = None,
) -> None:
    """The next calls come from this person holding `role`, with `cells` in place of the role's own when given, or
    from an API key."""

    async def caller(request: Request, x_team_id: Annotated[str | None, Header()] = None) -> Principal:
        team = x_team_id or "team_ops"
        grids = {} if cells is None else {role: encode_grid(cells)}
        p = Principal(
            kind="api_key" if key else "person",
            sub=sub or f"usr_{email.split('@', maxsplit=1)[0].lower()}",
            email=email,
            name=email.split("@", maxsplit=1)[0],
            tenant_id=tenant,
            team_id=team,
            team_ids=[team],
            roles={team: role},
            scopes=[],
            auth_method="api_key" if key else "session",
            security_team="team_security",
            access={team: [role]},
            grids=grids,
            key_id="key_1" if key else None,
        )
        isolation.enter_caller(p, dev=False)
        return p

    _app(c).dependency_overrides[current_caller] = caller
    _app(c).dependency_overrides[current_principal] = caller


def _said(r: httpx.Response) -> tuple[int, str]:
    return r.status_code, r.json()["error"]["code"]


async def test_nobody_but_its_maker_opens_or_changes_an_item_by_its_id(client: Client, tenant: str) -> None:
    """A colleague, a team admin and the maker's address in another case get the answer an id that does not exist
    gets. The last is the same address, so it is the maker's own: only a different person is refused."""
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        gone = _said(await c.get(f"{WRITTEN}/{NOWHERE}", headers=OPS))
        for email, role in (("lena@harborpine.example", "builder"), ("maya@harborpine.example", "admin")):
            _signed_as(c, tenant, email=email, role=role)
            refused = [
                await c.get(f"{WRITTEN}/{doc}", headers=OPS),
                await edit(c, doc, [{"op": "replace", "id": cash, "piece": text("Changed.")}], base=revision),
            ]
            assert [_said(r) for r in refused] == [gone] * 2 == [(404, "not_found")] * 2, (email, refused[0].text)
        sign_in(_app(c), tenant, "builder", email=MAKER.upper())
        assert (await read(c, doc))["revision"] == revision


async def test_an_item_stays_with_its_maker_when_an_address_changes_hands(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        _signed_as(c, tenant, email="j.new@harborpine.example", sub="usr_james")
        assert await listed(c) == [doc]
        change = [{"op": "replace", "id": cash, "piece": text("Changed.")}]
        assert (await edit(c, doc, change, base=revision)).status_code == 200
        assert (await read(c, doc))["revision"] == revision + 1
        _signed_as(c, tenant, email=MAKER, sub="usr_newcomer")
        refused = [
            await c.get(f"{WRITTEN}/{doc}", headers=OPS),
            await edit(c, doc, change, base=revision + 1),
            await c.get(f"{WRITTEN}/{doc}/versions", headers=OPS),
        ]
        assert [_said(r) for r in refused] == [(404, "not_found")] * 3
        assert await listed(c) == []


async def test_a_list_holds_the_readers_own_items_only(client: Client, tenant: str) -> None:
    async with client() as c:
        mine = (await create(c, [text("Cash is 18%.")], title="Harbor review"))["id"]
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        theirs = (await create(c, [text("Fees.")], title="Fee note"))["id"]
        assert await listed(c) == [theirs]
        assert await listed(c, search="Harbor") == []
        sign_in(_app(c), tenant, "builder", email=MAKER)
        assert await listed(c) == [mine]


async def test_the_general_file_routes_treat_a_written_item_as_missing(client: Client) -> None:
    """Its maker too: an item is reached by its own routes, which ask who made it."""
    async with client(role="admin") as c:
        doc, _, _ = await memo(c)
        refused = [
            await c.get(f"/v1/files/{doc}", headers=OPS),
            await c.get(f"/v1/files/{doc}/content", headers=OPS),
            await c.post(f"/v1/files/{doc}/download-url", headers=OPS),
            await c.delete(f"/v1/files/{doc}", headers=OPS),
        ]
        assert [r.status_code for r in refused] == [404] * 4, [r.text[:80] for r in refused]
        bulk = _data(await c.post("/v1/files/bulk-delete", json={"ids": [doc]}, headers=OPS))
        assert (bulk["updated"], bulk["skipped"]) == ([], [{"id": doc, "reason": "not found"}]), bulk
        for params in ({}, {"purpose": "written_document"}):
            shown = _data(await c.get("/v1/files", params=params, headers=OPS))
            assert (shown["data"], shown["pagination"]["total"]) == ([], 0), (params, shown)
        assert _data(await c.get("/v1/files/options", headers=OPS))["data"] == []
        held = await c.post(
            "/v1/files/legal-hold", json={"ids": [doc], "hold": True, "reason": "a complaint"}, headers=OPS
        )
        assert _data(held)["updated"] == [doc], held.text
        assert (await read(c, doc))["id"] == doc


async def test_an_api_key_reaches_no_written_item(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        _signed_as(c, tenant, email=MAKER, key=True)
        refused = [
            await c.get(f"{WRITTEN}/{doc}", headers=OPS),
            await c.get(WRITTEN, headers=OPS),
            await edit(c, doc, [{"op": "replace", "id": cash, "piece": text("Changed.")}], base=revision),
            await c.post(WRITTEN, json={"kind": "document", "title": "Letter"}, headers=OPS),
        ]
        assert [r.status_code for r in refused] == [403] * 4, [r.text[:80] for r in refused]


async def test_a_picture_its_maker_may_no_longer_read_leaves_the_item_theirs(client: Client, tenant: str) -> None:
    """The item opens and takes edits with the picture's part as stored; its bytes are refused on the file routes,
    and it cannot be put in again."""
    async with client() as c:
        logo = await picture(c)
        image = {"kind": "image", "fileId": logo, "alt": "Logo"}
        made = await create(c, [image, text("Fees.")])
        doc, words = made["id"], made["pieces"][1]["id"]
        used = {"type": "source", "refId": "src_1", "name": "Policy"}
        kb = _kb(tenant, "team_ops", ["files:edit"])
        attached = await c.post(f"/v1/files/{logo}/references", json=used, headers=kb)
        assert attached.status_code in (200, 201), attached.text
        cells = [cell for cell in BUILTIN_GRIDS["builder"] if cell[0] != "knowledge"]
        _signed_as(c, tenant, email=MAKER, role="custom_writer", cells=cells)
        assert (await read(c, doc))["pieces"][0]["fileId"] == logo
        saved = await edit(c, doc, [{"op": "replace", "id": words, "piece": text("Changed.")}], base=1)
        assert saved.status_code == 200, saved.text
        put_in = await c.post(WRITTEN, json={"kind": "document", "title": "Note", "pieces": [image]}, headers=OPS)
        assert _said(put_in) == (422, "bad_picture"), put_in.text
        assert (await c.get(f"/v1/files/{logo}/content", headers=OPS)).status_code == 403


async def test_no_custom_role_widens_reading_past_ones_own(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, _, _ = await memo(c)
        cells: list[Grant] = [
            *(cell for cell in BUILTIN_GRIDS["builder"] if cell[0] == "files"),
            ("written", "view", "all"),
            ("written", "edit", "all"),
            ("written", "delete", "all"),
        ]
        _signed_as(c, tenant, email="lena@harborpine.example", role="custom_reader", cells=cells)
        assert _said(await c.get(f"{WRITTEN}/{doc}", headers=OPS)) == (404, "not_found")
        assert await listed(c) == []


async def _private(c: httpx.AsyncClient, name: str = "logo.png", purpose: str = "written_picture") -> dict[str, Any]:
    """A picture uploaded as this caller, with the same bytes every time: the completed upload's answer."""
    body = {"name": name, "size": len(PNG), "mime": "image/png", "purpose": purpose}
    ticket = _data(await c.post("/v1/files/uploads", json=body, headers=OPS))
    put = await c.put(ticket["uploadUrl"], content=PNG, headers={**OPS, **ticket["headers"]})
    assert put.status_code == 204, put.text
    return _data(await c.post(f"/v1/files/uploads/{ticket['fileId']}/complete", headers=OPS))


async def test_a_picture_uploaded_from_a_document_is_its_uploaders_alone(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        logo = (await _private(c, "harbor-board.png"))["file"]["id"]
        assert (await c.get(f"/v1/files/{logo}/content", headers=OPS)).status_code == 200
        assert logo in [f["id"] for f in _data(await c.get("/v1/files", headers=OPS))["data"]]
        image = {"kind": "image", "fileId": logo, "alt": "Logo"}
        await create(c, [image])
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        refused = [
            await c.get(f"/v1/files/{logo}", headers=OPS),
            await c.get(f"/v1/files/{logo}/content", headers=OPS),
            await c.post(f"/v1/files/{logo}/download-url", headers=OPS),
            await c.delete(f"/v1/files/{logo}", headers=OPS),
        ]
        assert [r.status_code for r in refused] == [404] * 4, [r.text[:80] for r in refused]
        for params in ({}, {"purpose": "written_picture"}):
            shown = await c.get("/v1/files", params=params, headers=OPS)
            assert "harbor-board" not in shown.text and logo not in shown.text, shown.text[:300]
            assert _data(shown)["pagination"]["total"] == 0, shown.text[:300]
        swept = await c.post("/v1/files/bulk-delete", json={"ids": [logo]}, headers=OPS)
        assert _data(swept)["updated"] == [] and "harbor-board" not in swept.text, swept.text
        picked = await c.get("/v1/files/options", params={"ids": logo}, headers=OPS)
        assert _data(picked)["data"] == [], picked.text
        put_in = await c.post(WRITTEN, json={"kind": "document", "title": "Note", "pieces": [image]}, headers=OPS)
        assert _said(put_in) == (422, "bad_picture"), put_in.text
        held = await c.post(
            "/v1/files/legal-hold", json={"ids": [logo], "hold": True, "reason": "a complaint"}, headers=OPS
        )
        assert _data(held)["updated"] == [logo], held.text


async def test_a_service_with_no_person_reaches_no_picture_uploaded_from_a_document(
    client: Client, tenant: str
) -> None:
    async with client() as c:
        logo = (await _private(c))["file"]["id"]
        service = _kb(tenant, "team_ops", ["files:view", "files:edit"])
        used = {"type": "case", "refId": "case_1", "name": "Case"}
        refused = [
            await c.get(f"/v1/files/{logo}", headers=service),
            await c.get(f"/v1/files/{logo}/content", headers=service),
            await c.post(f"/v1/files/{logo}/references", json=used, headers=service),
        ]
        assert [r.status_code for r in refused] == [404] * 3, [r.text[:80] for r in refused]
        listed_to_it = await c.get("/v1/files", headers=service)
        assert logo not in listed_to_it.text, listed_to_it.text[:300]


async def test_a_private_picture_is_never_one_file_with_another(client: Client, tenant: str) -> None:
    """The same bytes, uploaded before and after it as a team file and as another person's picture."""
    async with client() as c:
        team_first = (await _private(c, "team.png", "chat_attachment"))["file"]["id"]
        mine = await _private(c, "mine.png")
        _signed_as(c, tenant, email="lena@harborpine.example")
        theirs = await _private(c, "theirs.png")
        sign_in(_app(c), tenant, "builder", email=MAKER)
        assert (mine["deduplicated"], mine["file"]["name"], mine["file"]["purpose"]) == (
            False,
            "mine.png",
            "written_picture",
        )
        assert theirs["deduplicated"] is False
        assert len({team_first, mine["file"]["id"], theirs["file"]["id"]}) == 3
        assert _data(await c.get(f"/v1/files/{team_first}", headers=OPS))["purpose"] == "chat_attachment"
    async with client() as c:
        private = (await _private(c, "alone.png", "written_picture"))["file"]["id"]
        _signed_as(c, tenant, email="lena@harborpine.example")
        after = await _private(c, "after.png", "email_body")
        assert after["file"]["id"] != private and after["file"]["name"] != "alone.png", after


async def test_the_other_ways_in_by_id_open_no_private_picture_or_document(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    """A read request, the read's data, an upload finished by someone else, one version, a reference and an API key."""
    read_as = {"documentTypeId": "dt_1"}
    found = {"path": "model", "fieldsToCheck": 0, "extractionId": "ext_1", "readAt": "2026-10-17T09:00:00Z"}
    used = {"type": "case", "refId": "case_1", "name": "Case"}
    body = {"name": "half.png", "size": len(PNG), "mime": "image/png", "purpose": "written_picture"}
    async with client(role="admin") as c:
        half = _data(await c.post("/v1/files/uploads", json=body, headers=OPS))
        logo = (await _private(c, "harbor-board.png"))["file"]["id"]
        doc, _, _ = await memo(c)
        await create(c, [{"kind": "image", "fileId": logo, "alt": "Logo"}])
        shown = _data(await c.get(f"/v1/files/{logo}", headers=OPS))["references"]
        assert [r["name"] for r in shown] == ["A document"], shown
        # The picture read by its maker, so the refusal below is of a request that is there. A document takes none.
        route = f"/v1/files/{logo}/read-requests"
        asked = await c.post(route, json=read_as, headers={**OPS, "Idempotency-Key": "k1"})
        keys = {"picture": _data(asked)["key"], "document": "k1"}
        _data(await c.get(f"{route}/{keys['picture']}", headers=OPS))
        service = _kb(tenant, "team_ops", ["files:view", "files:edit"])
        for file_id in (doc, logo):
            got = await c.post(f"/v1/files/{file_id}/references", json=used, headers=service)
            assert _said(got) == (404, "not_found"), (file_id, got.text)
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        put = await c.put(half["uploadUrl"], content=PNG, headers={**OPS, **half["headers"]})
        ways = {
            "upload content": put,
            "complete": await c.post(f"/v1/files/uploads/{half['fileId']}/complete", headers=OPS),
            "version": await c.get(f"/v1/files/{logo}/content", params={"version": 1}, headers=OPS),
        }
        for name, file_id in (("picture", logo), ("document", doc)):
            ways |= {
                f"{name} read request": await c.post(f"/v1/files/{file_id}/read-requests", json=read_as, headers=OPS),
                f"{name} read request by key": await c.get(
                    f"/v1/files/{file_id}/read-requests/{keys[name]}", headers=OPS
                ),
                f"{name} data": await c.put(f"/v1/files/{file_id}/data", json=found, headers=OPS),
            }
        _signed_as(c, tenant, email=MAKER, role="admin", key=True)
        ways |= {
            "api key file": await c.get(f"/v1/files/{logo}", headers=OPS),
            "api key bytes": await c.get(f"/v1/files/{logo}/content", headers=OPS),
        }
        # A key may record no read on any file: the refusal is the one an id that does not exist gets.
        refused = [await c.put(f"/v1/files/{i}/data", json=found, headers=OPS) for i in (logo, NOWHERE)]
        assert [_said(r) for r in refused] == [_said(refused[1])] * 2, refused[0].text
        assert {name: r.status_code for name, r in ways.items()} == dict.fromkeys(ways, 404)
        # What is told of a deletion names neither.
        sign_in(_app(c), tenant, "admin", email=MAKER)
        spare = (await _private(c, "harbor-board-2.png"))["file"]["id"]
        assert (await c.delete(f"/v1/files/{spare}", headers=OPS)).status_code == 204
        who = Who(tenant_id=tenant, team="team_ops", actor=MAKER)
        with isolation.scope(tenant, "team_ops"):
            await _app(c).state.files.delete(who, doc, written=True)
    sent = {str(e["event_key"]): cast(dict[str, Any], e["payload"]) for e in await events(engine, tenant)}
    told = {key: payload["name"] for key, payload in sent.items() if "name" in payload}
    assert told == {spare: "A picture", doc: "A document"}, told
