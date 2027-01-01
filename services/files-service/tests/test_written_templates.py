# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A team's templates: listed, read, composed into the body of a new document, imported, made, changed and deleted. By
failure mode: a chat user, an API key or a service uses or writes them; a member who may not publish writes them; a
team reads another team's; a second import, or two at one moment, writes over what the team changed or fails; two
people change one and the first change is lost; a template is saved that no document can be made from; a template that
changed or went away after the pick still makes something."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_files.store.files import FilesStore, service_outbox, written_templates
from ops_files.written_models import MAX_PARTS
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data, _kb, sign_in  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, listed, picture, text
from tests.test_written_access import _app, _said, _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_theme import NEWER, look, store_newer

client = test_api.client

TEMPLATES = "/v1/files/written/templates"
LOAN, REPORT = "tpl_loan-proposal", "tpl_monthly-report"
CARDS = {"X-Team-Id": "team_cards"}
RISK = {"X-Team-Id": "team_risk"}
ADMIN = "maya@harborpine.example"
VIEWER = "noor@harborpine.example"


# The two shipped templates these tests are about, loaded by name: the folder holds others.
FOLDER = Path(__file__).parents[3] / "scripts/sample-team/templates"
SHIPPED: list[dict[str, Any]] = [
    json.loads((FOLDER / f"{name}.json").read_text()) for name in ("loan-proposal", "monthly-report")
]


def _as(template: str, **changed: Any) -> dict[str, Any]:
    """The shipped template of this id, as its file would read with these keys changed."""
    return {**next(x for x in SHIPPED if x["id"] == template), **changed}


async def _seed(
    c: httpx.AsyncClient, headers: dict[str, str] = OPS, sent: list[dict[str, Any]] | None = None
) -> httpx.Response:
    return await c.post(f"{TEMPLATES}/import", json={"templates": sent or SHIPPED}, headers=headers)


async def _seeded(
    c: httpx.AsyncClient, headers: dict[str, str] = OPS, sent: list[dict[str, Any]] | None = None
) -> dict[str, list[str]]:
    r = await _seed(c, headers, sent)
    assert r.status_code == 200, f"POST {TEMPLATES}/import answered {r.status_code}: {r.text[:200]}"
    return {k: sorted(v) for k, v in _data(r).items()}


async def _one(c: httpx.AsyncClient, template: str, headers: dict[str, str] = OPS, **query: Any) -> httpx.Response:
    return await c.get(f"{TEMPLATES}/{template}", params=query, headers=headers)


async def _compose(c: httpx.AsyncClient, template: str, headers: dict[str, str] = OPS, **body: Any) -> httpx.Response:
    return await c.post(f"{TEMPLATES}/{template}/compose", json=body, headers=headers)


async def _every_route(c: httpx.AsyncClient, headers: dict[str, str] = OPS) -> list[httpx.Response]:
    """List, one, its source and compose, which read, then import, create, replace, change and delete, which
    write."""
    return [
        await c.get(TEMPLATES, headers=headers),
        await _one(c, LOAN, headers),
        await c.get(f"{TEMPLATES}/{LOAN}/source", headers=headers),
        await _compose(c, LOAN, headers),
        await _seed(c, headers),
        await c.post(TEMPLATES, json=_body(LOAN), headers=headers),
        await c.put(f"{TEMPLATES}/{LOAN}", json=_body(LOAN, baseVersion=99), headers=headers),
        await c.patch(f"{TEMPLATES}/{LOAN}", json={"name": "Ours", "baseVersion": 99}, headers=headers),
        await c.delete(f"{TEMPLATES}/{LOAN}", params={"version": 99}, headers=headers),
    ]


READS = 4
ROUTES = 9


def _body(template: str, **changed: Any) -> dict[str, Any]:
    """What a create takes: a template without its id and version."""
    return {k: v for k, v in _as(template, **changed).items() if k not in ("id", "version")}


async def _names(c: httpx.AsyncClient, headers: dict[str, str] = OPS) -> list[str]:
    r = await c.get(TEMPLATES, headers=headers)
    assert r.status_code == 200, f"GET {TEMPLATES} answered {r.status_code}: {r.text[:200]}"
    return [row["id"] for row in _data(r)["data"]]


async def _audited(engine: AsyncEngine, tenant: str) -> list[str]:
    """The template each audit entry of the account names, one for each time one was written."""
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            t = service_outbox.c
            rows = (await c.execute(sa.select(t.name, t.payload))).all()
    return sorted(p["targetId"] for n, p in rows if n == "audit.recorded" and p["action"].startswith("files.template."))


async def test_who_may_use_and_write_a_teams_templates(client: Client, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        assert (await _seeded(c))["added"] == [LOAN, REPORT]
        # Each role that may have a document lists, reads and composes; only those who publish write.
        for role, writes in (("viewer", False), ("reviewer", False), ("builder", True)):
            _signed_as(c, tenant, email=VIEWER, role=role)
            used = await _every_route(c)
            assert [r.status_code for r in used[:READS]] == [200] * READS, (role, [r.text[:120] for r in used[:READS]])
            assert sorted(row["id"] for row in _data(used[0])["data"]) == [LOAN, REPORT], role
            # The list says so before they try.
            offered = [_data(used[0])["can"]["create"], *_data(used[0])["data"][0]["can"].values()]
            assert [x["ok"] for x in offered] == [writes] * 3, role
            assert (_data(used[1])["id"], _data(used[3])["typeId"]) == (LOAN, LOAN), role
            if writes:
                assert _data(used[4])["kept"] == [LOAN, REPORT], role
                # The name is taken and the version is not the one offered: let in, and refused for what was sent.
                said = [_said(r) for r in used[5:]]
                assert said == [(409, "name_taken"), *[(409, "template_changed")] * 3], role
            else:
                assert [_said(r) for r in used[READS:]] == [(403, "role_required")] * (ROUTES - READS), role
        _signed_as(c, tenant, email="sam@harborpine.example", role="chat_user")
        assert [_said(r) for r in await _every_route(c)] == [(403, "role_required")] * ROUTES
        _signed_as(c, tenant, email=ADMIN, role="admin", key=True)
        assert [_said(r) for r in await _every_route(c)] == [(403, "role_required")] * ROUTES
        # A service, a workflow's token included, whatever scopes it holds.
        sign_in(_app(c), tenant, "admin", email=ADMIN)
        service = _kb(tenant, "team_ops", ["files:view", "files:edit"])
        assert [_said(r) for r in await _every_route(c, service)] == [(403, "scope_required")] * ROUTES
        # None of the refused calls seeded a team or made a document.
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        assert (await _names(c, CARDS), await listed(c)) == ([], [])


async def test_a_second_import_never_writes_over_the_team(client: Client, engine: AsyncEngine, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        first = await _seeded(c)
        assert first == {"added": [LOAN, REPORT], "updated": [], "kept": [], "nameTaken": []}
        ours = _data(await _one(c, LOAN))
        again = await _seeded(c)
        assert again == {"added": [], "updated": [], "kept": [LOAN, REPORT], "nameTaken": []}
        assert _data(await _one(c, LOAN)) == ours
        assert await _audited(engine, tenant) == [LOAN, REPORT]

        # A team that was never seeded has none, and the other team's id is no template there.
        assert await _names(c, RISK) == []
        assert _said(await _one(c, LOAN, RISK)) == (404, "not_found")
        assert _said(await _compose(c, LOAN, RISK)) == (404, "not_found")

        # Two runs at one moment in a new team: neither fails, and each starter is added once.
        both = await asyncio.gather(_seed(c, CARDS), _seed(c, CARDS))
        assert [r.status_code for r in both] == [200, 200], [r.text[:200] for r in both]
        one, two = (_data(r) for r in both)
        assert sorted(one["added"] + two["added"]) == [LOAN, REPORT], (one, two)
        assert sorted(one["kept"] + two["kept"] + one["added"] + two["added"]) == [LOAN, LOAN, REPORT, REPORT]
        assert await _names(c, CARDS) == [LOAN, REPORT]
        assert await _audited(engine, tenant) == [LOAN, LOAN, REPORT, REPORT]

        # A template the team changed stays as it is, and the other team reads its own copy.
        ours_now = _body(LOAN, description="Our own words.", baseVersion=ours["version"])
        assert (await c.put(f"{TEMPLATES}/{LOAN}", json=ours_now, headers=OPS)).status_code == 200
        newer = [_as(LOAN, version=99), _as(REPORT)]
        assert (await _seeded(c, OPS, newer))["kept"] == [LOAN, REPORT]
        assert _data(await _one(c, LOAN))["description"] == "Our own words."
        assert _data(await _one(c, LOAN, CARDS))["description"] == ours["description"]

        # An unchanged one takes a newer version's text, once, with one audit entry, and never an older one's.
        was = _data(await _one(c, REPORT))["version"]
        newer = [_as(LOAN), _as(REPORT, version=was + 5, description="Newer words.")]
        assert await _seeded(c, OPS, newer) == {"added": [], "updated": [REPORT], "kept": [LOAN], "nameTaken": []}
        assert [(await _seeded(c, OPS, x))["updated"] for x in (newer, SHIPPED)] == [[], []]
        newest = _data(await _one(c, REPORT))
        assert (newest["version"], newest["description"]) == (was + 5, "Newer words."), "its number is the file's"
        assert await _audited(engine, tenant) == [LOAN, LOAN, LOAN, REPORT, REPORT, REPORT]

        # A template whose name another of the team has is not added beside it, and the rest of the import is.
        others = [_as(REPORT, id="tpl_other"), _as(REPORT, id="tpl_new", name="Quarterly report")]
        cards = await _seeded(c, CARDS, others)
        assert cards == {"added": ["tpl_new"], "updated": [], "kept": [], "nameTaken": ["tpl_other"]}
        # One bad template and nothing of the import is saved; the answer says which.
        half = [_as(REPORT, id="tpl_good", name="Good"), _as(REPORT, id="tpl_bad", name="Bad", options=[{"id": "x"}])]
        refused = await _seed(c, CARDS, half)
        assert _said(refused) == (422, "invalid_piece"), refused.text[:200]
        assert refused.json()["error"]["details"]["piece"] == "templates[1]", refused.text
        assert await _names(c, CARDS) == [LOAN, REPORT, "tpl_new"]


async def test_a_template_is_made_changed_and_deleted_over_what_was_read(client: Client, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        letter = {
            "kind": "document",
            "name": "Renewal letter",
            "parts": [
                {"key": "hello", "piece": {"kind": "text", "text": "Dear {client}, your policy {policy} ends soon."}},
                {"key": "price", "piece": {"kind": "text", "text": "It costs {price} a year."}},
            ],
            "needs": [
                {"name": "client", "label": "Client", "required": True},
                {"name": "policy", "label": "Policy number"},
                {"name": "price", "label": "Price", "type": "money"},
            ],
            "options": [{"id": "price", "label": "Price", "on": True, "parts": ["price"]}],
        }
        made = await c.post(TEMPLATES, json=letter, headers=OPS)
        assert made.status_code == 201, made.text[:300]
        uid = _data(made)["id"]
        assert _said(await c.post(TEMPLATES, json=letter, headers=OPS)) == (409, "name_taken")
        body = _data(await _compose(c, uid, fields={"client": "Oak Clinic"}))
        document = await c.post("/v1/files/written", json=body, headers=OPS)
        assert document.status_code == 201, document.text[:300]

        # Its source, changed and sent back, is the next version. A second change over the same version is refused.
        source = _data(await c.get(f"{TEMPLATES}/{uid}/source", headers=OPS))
        base = source.pop("version")
        source.pop("id")
        source["parts"][1]["piece"]["text"] = "It costs {price} a month."
        changed = await c.put(f"{TEMPLATES}/{uid}", json={**source, "baseVersion": base}, headers=OPS)
        assert (changed.status_code, _data(changed)["version"]) == (200, base + 1), changed.text[:300]
        late = await c.put(f"{TEMPLATES}/{uid}", json={**source, "name": "Late", "baseVersion": base}, headers=OPS)
        assert _said(late) == (409, "template_changed") and late.json()["error"]["details"]["version"] == base + 1
        now = _data(await c.get(f"{TEMPLATES}/{uid}/source", headers=OPS))
        assert (now["name"], now["parts"][1]["piece"]["text"]) == ("Renewal letter", "It costs {price} a month.")
        await _seeded(c)
        clash = await c.put(f"{TEMPLATES}/{uid}", json=_body(LOAN, baseVersion=base + 1), headers=OPS)
        assert _said(clash) == (409, "name_taken")

        # A new name or description alone, over what was read; the rest stays.
        async def patch(**sent: Any) -> httpx.Response:
            return await c.patch(f"{TEMPLATES}/{uid}", json=sent, headers=OPS)

        renamed = await patch(name="Renewal offer", baseVersion=base + 1)
        assert renamed.status_code == 200, renamed.text[:300]
        assert _said(await patch(name="Late", baseVersion=base + 1)) == (409, "template_changed")
        assert _said(await patch(name="LOAN proposal", baseVersion=base + 2)) == (409, "name_taken")
        assert (await patch(baseVersion=base + 2)).status_code == 400, "nothing to change"
        told = await patch(description="For renewals.", baseVersion=base + 2)
        assert (_data(told)["name"], _data(told)["version"]) == ("Renewal offer", base + 3), told.text[:300]
        # The source goes back as it came, its own id and version with it, and only over its own template.
        whole = _data(await c.get(f"{TEMPLATES}/{uid}/source", headers=OPS))
        assert (whole["description"], whole["parts"]) == ("For renewals.", now["parts"])
        back = await c.put(f"{TEMPLATES}/{uid}", json=whole, headers=OPS)
        assert (back.status_code, _data(back)["version"]) == (200, base + 4), back.text[:300]
        elsewhere = {**whole, "id": LOAN, "version": base + 4}
        assert (await c.put(f"{TEMPLATES}/{uid}", json=elsewhere, headers=OPS)).status_code == 422
        slide: dict[str, Any] = {"kind": "slide", "layout": "blank", "elements": []}
        deck: dict[str, Any] = {**whole, "version": base + 4, "kind": "deck", "needs": [], "options": []}
        deck["parts"] = [{"key": "a", "piece": slide}]
        other = await c.put(f"{TEMPLATES}/{uid}", json=deck, headers=OPS)
        assert (_said(other), other.json()["error"]["details"]["field"]) == ((422, "invalid_piece"), "kind")

        # The list by name either way, of one kind, and with a search no database takes as it is.
        async def ids(**query: str) -> list[str]:
            r = await c.get(TEMPLATES, params=query, headers=OPS)
            assert r.status_code == 200, (query, r.text[:200])
            return [row["id"] for row in _data(r)["data"]]

        assert await ids() == [LOAN, REPORT, uid]
        assert await ids(sortBy="name", sortOrder="desc") == [uid, REPORT, LOAN]
        assert (await ids(kind="deck"), await ids(kind="document", search="renewal\x00")) == ([], [uid])
        documents = await c.get(WRITTEN, params={"search": "\x00"}, headers=OPS)
        assert documents.status_code == 200, "the list of documents too"
        base += 3

        # What no document could be made from is not saved, whichever of its passages are kept.
        cover = {"kind": "cover", "title": "Offer"}
        bad: list[dict[str, Any]] = [
            {"parts": [{"key": "a", "piece": {"kind": "nothing"}}], "options": []},
            {"parts": [{"key": k, "piece": cover} for k in ("a", "b")], "options": []},
            {"parts": [{"key": "a", "piece": {"kind": "image", "fileId": "fil_1", "alt": "x"}}], "options": []},
            {"needs": [{"name": "client", "label": "Client", "value": "Oak Clinic"}]},
            {"needs": [{"name": "client", "label": x} for x in ("Client", "Buyer")]},
        ]
        for wrong in bad:
            refused = await c.post(TEMPLATES, json={**letter, "name": "Wrong", **wrong}, headers=OPS)
            assert _said(refused) == (422, "invalid_piece"), (wrong, refused.text[:200])

        gone = [await c.delete(f"{TEMPLATES}/{uid}", params={"version": v}, headers=OPS) for v in (base, base + 1)]
        assert (_said(gone[0]), gone[1].status_code) == ((409, "template_changed"), 200), gone[1].text
        assert _said(await _one(c, uid)) == (404, "not_found")
        kept = await c.get(f"/v1/files/written/{_data(document)['id']}", headers=OPS)
        assert kept.status_code == 200 and "Dear {client}" in kept.text, "the document keeps its own words"
        assert await _names(c) == [LOAN, REPORT]


async def test_a_template_changed_or_gone_makes_nothing(client: Client, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        await _seeded(c)
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        picked = _data(await _one(c, LOAN))
        body = _data(await _compose(c, LOAN, version=picked["version"], title="Proposal for Alder Street Bakery"))
        assert (body["typeId"], body["typeVersion"], body["title"]) == (
            LOAN,
            picked["version"],
            "Proposal for Alder Street Bakery",
        )
        # What the dialog did not offer is refused by its name and composes nothing.
        unknown: list[dict[str, Any]] = [
            {"fields": {"nobody": "x"}},
            {"options": ["no-such-passage"]},
            {"fields": {"client": "x" * 5000}},
        ]
        for bad in unknown:
            refused = await _compose(c, LOAN, **bad)
            assert _said(refused) == (422, "invalid_piece"), (bad, refused.text[:200])
            assert refused.json()["error"]["details"]["field"], refused.text

        # It changed after the pick: the version the person saw is no longer the one offered.
        was, new = picked["version"], picked["version"] + 1
        _signed_as(c, tenant, email=ADMIN, role="admin")
        moved = await c.put(f"{TEMPLATES}/{LOAN}", json=_body(LOAN, baseVersion=was), headers=OPS)
        assert moved.status_code == 200, moved.text[:200]
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        for late in (await _compose(c, LOAN, version=was), await _one(c, LOAN, version=was)):
            assert _said(late) == (409, "template_changed"), late.text[:200]
            assert late.json()["error"]["details"]["version"] == new, late.text
        assert _data(await _compose(c, LOAN))["typeVersion"] == new, "no version asks for the newest"

        # It went away after the pick.
        _signed_as(c, tenant, email=ADMIN, role="admin")
        assert (await c.delete(f"{TEMPLATES}/{LOAN}", params={"version": new}, headers=OPS)).status_code == 200
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        gone = [await _compose(c, LOAN, version=new), await _one(c, LOAN), await _one(c, "tpl_never")]
        assert [_said(r) for r in gone] == [(404, "not_found")] * 3
        assert await _names(c) == [REPORT]
        assert await listed(c) == [], "composing saves nothing"


async def _save_as(c: httpx.AsyncClient, document: str, headers: dict[str, str] = OPS, **body: Any) -> httpx.Response:
    sent = {"name": "Our own proposal", **body}
    return await c.post(f"{WRITTEN}/{document}/save-as-template", json=sent, headers=headers)


async def _document(c: httpx.AsyncClient, template: str, **given: Any) -> dict[str, Any]:
    """A document made from a template, as its maker reads it."""
    made = await c.post(WRITTEN, json=_data(await _compose(c, template, **given)), headers=OPS)
    assert made.status_code == 201, made.text[:300]
    return _data(made)


def _offer(template: dict[str, Any]) -> dict[str, Any]:
    """What a template offers, without the names its parts and passages have inside it."""
    inside = ("id", "option", "parent")
    return {
        "pieces": [{k: v for k, v in piece.items() if k not in inside} for piece in template["pieces"]],
        "needs": sorted(template["needs"], key=lambda n: n["name"]),
        "page": template["page"],
        "theme": template["theme"],
    }


async def test_a_document_saved_as_a_template_leaves_its_own_facts_behind(client: Client, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        await _seeded(c)
        # Untouched, it is the template it came from again: nothing of the layout, look or questions is lost.
        blank = await _document(c, LOAN)
        same = await _save_as(c, blank["id"], name="The same again")
        assert same.status_code == 201, same.text[:300]
        assert _offer(_data(same)) == _offer(_data(await _one(c, LOAN)))

        # Filled in, with a picture in the text, on the cover and in the header, and figures in a chart.
        facts = {"client": "Oak Clinic LLC", "amount": "$480,000"}
        doc = await _document(c, LOAN, fields=facts)
        shown = await picture(c)
        at = {piece["kind"]: piece for piece in doc["pieces"]}
        cover = at["cover"]["id"]
        chart = {**at["chart"], "categories": ["2031"], "series": [{"name": "Sales", "values": [918273]}]}
        chart["target"] = {"value": 564738, "label": "Goal"}
        words = {"kind": "text", "text": "[Say why.] It is urgent.", "toConfirm": ["[Say why.]", "urgent"]}
        header = {"left": [[{"kind": "image", "fileId": shown, "widthMm": 30, "alt": "Logo"}]]}
        ops: list[dict[str, Any]] = [
            {"op": "replace", "id": at["chart"]["id"], "piece": chart},
            {"op": "replace", "id": cover, "piece": {**at["cover"], "logoFileId": shown}},
            {"op": "insert", "after": cover, "piece": {"kind": "image", "fileId": shown, "alt": "Shop"}},
            {"op": "insert", "after": cover, "piece": words},
            {"op": "setPage", "page": {"header": header}},
        ]
        saved = await edit(c, doc["id"], ops, base=doc["revision"])
        assert saved.status_code == 200, saved.text[:300]
        made = await _save_as(c, doc["id"], description="For clinics.")
        assert made.status_code == 201, made.text[:300]
        uid = _data(made)["id"]
        source = await c.get(f"{TEMPLATES}/{uid}/source", headers=OPS)
        everything = source.text + (await c.get(TEMPLATES, headers=OPS)).text
        private = [*facts.values(), shown, "918273", "564738", "2031", doc["id"]]
        assert [x for x in private if x in everything] == []
        kept = next(x["piece"] for x in _data(source)["parts"] if "urgent" in x["piece"].get("text", ""))
        assert kept["toConfirm"] == ["[Say why.]"], "a word to check is no place to fill in"

        # A colleague starts from it: one note, the facts asked for and empty. Another team does not reach it.
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        left = (await _document(c, uid))["toFill"]["items"]
        assert [i["kind"] for i in left].count("note") == 1
        assert facts.keys() <= {i.get("name") for i in left}
        assert _said(await _one(c, uid, CARDS)) == (404, "not_found")


async def test_who_may_save_a_document_as_a_template_and_when_it_is_refused(client: Client, tenant: str) -> None:
    async with client() as c:
        # A person who may not publish is refused with their own document, and is told so before they try.
        theirs = ""
        for role in ("viewer", "reviewer"):
            _signed_as(c, tenant, email=VIEWER, role=role)
            own = await create(c, [text("Fees.")])
            theirs = own["id"]
            assert not own["can"]["saveAsTemplate"]["ok"], role
            assert _said(await _save_as(c, theirs)) == (403, "role_required"), role
        _signed_as(c, tenant, email=ADMIN, role="admin", key=True)
        assert _said(await _save_as(c, theirs)) == (403, "role_required")

        _signed_as(c, tenant, email=ADMIN, role="admin")
        assert _said(await _save_as(c, theirs)) == (404, "not_found"), "another person's document"
        doc = await create(c, [text("Dear {client}, thank you."), text("Oak Clinic has 7 rooms.")])
        assert doc["can"]["saveAsTemplate"]["ok"]
        fact = {"op": "setField", "name": "client", "label": "Client", "value": "Oak Clinic"}
        assert (await edit(c, doc["id"], [fact], base=doc["revision"])).status_code == 200

        # A value still typed is named and nothing is saved, until the person says to keep it.
        typed = await _save_as(c, doc["id"])
        assert _said(typed) == (422, "literal_values"), typed.text[:300]
        where = {"words": "Oak Clinic has 7 rooms.", "pieceId": doc["pieces"][1]["id"]}
        assert typed.json()["error"]["details"]["places"] == [{"name": "client", "label": "Client", **where}]
        assert await _names(c) == []
        assert (await _save_as(c, doc["id"], confirm=True)).status_code == 201
        assert _said(await _save_as(c, doc["id"], confirm=True)) == (409, "name_taken")

        # Nothing is left once its picture is out, a sheet is no template, and a deleted document is gone.
        only = await create(c, [{"kind": "image", "fileId": await picture(c), "alt": "Shop"}])
        assert _said(await _save_as(c, only["id"], name="Picture")) == (422, "invalid_piece")
        sheet = await create(c, [{"kind": "sheet", "name": "Fees", "cells": {"A1": 1}}], kind="sheet")
        assert _said(await _save_as(c, sheet["id"], name="Sheet")) == (422, "invalid_piece")
        # A document may hold one part more than a template, whose documents start with a note.
        full = await create(c, [text("Fees.")] * MAX_PARTS)
        assert _said(await _save_as(c, full["id"], name="Full")) == (422, "invalid_piece")
        assert (await c.delete(f"{WRITTEN}/{doc['id']}", headers=OPS)).status_code == 200
        assert (await _save_as(c, doc["id"], name="Gone", confirm=True)).status_code == 404
        assert len(await _names(c)) == 1


async def test_a_template_keeps_a_look_from_a_newer_version(client: Client, engine: AsyncEngine, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        doc = await create(c, [text("Dear reader.")])
        assert (await edit(c, doc["id"], [look(textFont="Arial")], base=doc["revision"])).status_code == 200
        await store_newer(engine, tenant, doc["id"])

        made = await _save_as(c, doc["id"])
        assert made.status_code == 201, made.text[:300]
        uid = _data(made)["id"]
        renamed = await c.patch(f"{TEMPLATES}/{uid}", json={"name": "Ours", "baseVersion": 1}, headers=OPS)
        assert renamed.status_code == 200, renamed.text[:300]
        with isolation.scope(tenant, "team_ops"):
            async with FilesStore(engine).tx() as tx:
                t = written_templates.c
                body, small = (await tx.execute(sa.select(t.body, t.preview).where(t.id == uid))).one()
        assert (body["theme"], small["theme"]) == (NEWER, NEWER)

        # It is listed, read and composed with what is known, so a document can still be made from it.
        shown = _data(await c.get(TEMPLATES, headers=OPS))["data"][0]["theme"]
        assert shown == _data(await _one(c, uid))["theme"] and shown["colors"]["brand"] == "7A1F1F"
        assert (await _document(c, uid))["theme"] == shown


async def test_a_document_saved_over_a_template_changes_that_one_only(client: Client, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        doc = (await create(c, [text("Dear reader, our fees rose.")]))["id"]
        first = _data(await _save_as(c, doc, name="Fee letter", description="For fees."))
        uid = first["id"]
        newer = (await create(c, [text("Dear reader, our fees fell.")]))["id"]

        # The refusal says which template has the name, so it can be replaced.
        taken = await _save_as(c, newer, name="FEE letter")
        assert _said(taken) == (409, "name_taken")
        held = {"id": uid, "version": first["version"], "kind": "document", "name": "Fee letter"}
        assert taken.json()["error"]["details"] == held

        over = {"id": uid, "baseVersion": first["version"]}
        saved = await _save_as(c, newer, name="Fee letter", replaces=over)
        assert saved.status_code == 201, saved.text[:300]
        now = _data(await _one(c, uid))
        assert (now["version"], now["description"]) == (first["version"] + 1, "For fees."), "left out, it stays"
        assert "fell" in str(now["pieces"]) and "rose" not in str(now["pieces"])
        assert await _names(c) == [uid], "no second template"

        # Someone else saved it meanwhile: nothing is written, and the refusal says what it is now.
        late = await _save_as(c, doc, name="Fee letter", replaces=over)
        assert _said(late) == (409, "template_changed")
        assert late.json()["error"]["details"] == {**held, "version": first["version"] + 1}

        # A template keeps its kind, one of another team is not reached, and a viewer replaces none.
        over = {"id": uid, "baseVersion": first["version"] + 1}
        slide: dict[str, Any] = {"kind": "slide", "layout": "blank", "elements": []}
        deck = (await create(c, [slide], kind="deck", title="Fees"))["id"]
        other = await _save_as(c, deck, name="Fee letter", replaces=over)
        assert (_said(other), other.json()["error"]["details"]["field"]) == ((422, "invalid_piece"), "kind")
        there = await create(c, [text("Cards.")], headers=CARDS)
        assert _said(await _save_as(c, there["id"], CARDS, replaces=over)) == (404, "not_found")
        _signed_as(c, tenant, email=VIEWER, role="viewer")
        own = (await create(c, [text("Mine.")]))["id"]
        assert _said(await _save_as(c, own, name="Fee letter", replaces=over)) == (403, "role_required")
        assert _data(await _one(c, uid))["version"] == first["version"] + 1
