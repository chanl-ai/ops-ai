"""Who may use one knowledge base, by failure mode: a base kept for named people that a team member who is not named
still searches, asks, lists or edits; a person named to read only who can change the base; a base made with no member
list that stops being open to its team; and a stored member list the base's own detail does not show back. A base's
`access.members` is `{"mode": "all" | "named", "principals": [{"id": <user id>, "level": "editor" | "viewer"}]}`;
`all` is every member of the team, as every base was before the list existed. Tokens are minted and verified as
platform-service's are, so the role comes from the token's roles map. PostgreSQL only: most tests search or ask, which
read the PostgreSQL search lanes (conftest.BOTH_DATABASES); the SQL Server run covers the same rules in
test_base_access_holes.py."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store.knowledge import outbox_relay

from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]
from .test_settings_audit import AuditLog

TEAM = "team_ops"
DOMAIN = "harborpine.example"
ROLES = {TEAM: "builder"}
NAMED = {
    "members": {
        "mode": "named",
        "principals": [{"id": "usr_james", "level": "editor"}, {"id": "usr_nadia", "level": "viewer"}],
    }
}


def _person(engine: AsyncEngine, tenant: str, name: str) -> httpx.AsyncClient:
    return _signed_in(engine, tenant, f"{name}@{DOMAIN}", TEAM, ROLES)


async def _named_base(james: httpx.AsyncClient) -> str:
    made = data(
        await james.post("/v1/knowledge-bases", json={"name": "Vendor review", "access": NAMED, "owner": "james"}), 201
    )
    data(
        await james.post(f"/v1/knowledge-bases/{made['id']}/pages", json={"title": "Fees", "text": "Wire fee 25."}), 201
    )
    return made["id"]


async def _uses(client: httpx.AsyncClient, kb_id: str) -> dict[str, int]:
    """The status of each use of one base: search, ask, the documents list and an edit."""
    ask = {"kbIds": [kb_id], "question": "wire fee"}
    return {
        "search": (await client.post("/v1/knowledge-bases/search", json=ask)).status_code,
        "ask": (await client.post("/v1/knowledge-bases/answers", json=ask)).status_code,
        "documents": (await client.get(f"/v1/knowledge-bases/{kb_id}/documents")).status_code,
        "edit": (await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"})).status_code,
    }


async def test_a_team_member_not_named_on_a_base_is_refused_search_ask_documents_and_edit(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _named_base(james)
        shown = data(await james.get(f"/v1/knowledge-bases/{kb_id}"))["access"]["members"]
    assert shown["mode"] == "named" and sorted((p["id"], p["level"]) for p in shown["principals"]) == [
        ("usr_james", "editor"),
        ("usr_nadia", "viewer"),
    ], shown
    async with _person(engine, tenant, "ravi") as ravi:
        assert await _uses(ravi, kb_id) == {"search": 403, "ask": 403, "documents": 403, "edit": 403}
    # The control: a named person with edit reads and edits the same base.
    async with _person(engine, tenant, "james") as james:
        control = await _uses(james, kb_id)
        assert (control["search"], control["documents"], control["edit"]) == (200, 200, 200), control


async def test_a_person_named_to_read_searches_the_base_but_cannot_edit_it(engine: AsyncEngine, tenant: str) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _named_base(james)
    async with _person(engine, tenant, "nadia") as nadia:
        read = await _uses(nadia, kb_id)
        assert (read["search"], read["documents"]) == (200, 200), read
        page = {"title": "Late fees", "text": "Late fee 10."}
        refused = [
            await nadia.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"}),
            await nadia.post(f"/v1/knowledge-bases/{kb_id}/pages", json=page),
            await nadia.delete(f"/v1/knowledge-bases/{kb_id}"),
        ]
        assert [r.status_code for r in refused] == [403, 403, 403], [r.text for r in refused]


async def test_a_base_made_with_no_member_list_stays_open_to_its_whole_team(engine: AsyncEngine, tenant: str) -> None:
    async with _person(engine, tenant, "james") as james:
        made = data(await james.post("/v1/knowledge-bases", json={"name": "Branch manual", "owner": "james"}), 201)
        kb_id = made["id"]
        page = {"title": "Hours", "text": "Open nine to five."}
        data(await james.post(f"/v1/knowledge-bases/{kb_id}/pages", json=page), 201)
        members = data(await james.get(f"/v1/knowledge-bases/{kb_id}"))["access"]["members"]
    assert members == {"mode": "all", "principals": []}, members
    async with _person(engine, tenant, "ravi") as ravi:
        open_to_all = await _uses(ravi, kb_id)
    assert (open_to_all["search"], open_to_all["documents"], open_to_all["edit"]) == (200, 200, 200), open_to_all


def _named(*people: tuple[str, str]) -> dict[str, object]:
    return {"members": {"mode": "named", "principals": [{"id": f"usr_{n}", "level": lv} for n, lv in people]}}


async def _base(client: httpx.AsyncClient, name: str, access: dict[str, object] | None = None) -> str:
    body: dict[str, object] = {"name": name, "owner": "james"}
    if access is not None:
        body["access"] = access
    made = data(await client.post("/v1/knowledge-bases", json=body), 201)
    page = {"title": "Fees", "text": "Wire fee 25."}
    data(await client.post(f"/v1/knowledge-bases/{made['id']}/pages", json=page), 201)
    return made["id"]


async def _searched(client: httpx.AsyncClient, kb_id: str) -> int:
    return (
        await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": "wire fee"})
    ).status_code


async def test_the_owner_replacing_the_member_list_moves_access_and_writes_one_audit_entry(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _base(james, "Vendor review", _named(("james", "editor"), ("nadia", "viewer")))
        swap = {"access": _named(("james", "editor"), ("ravi", "viewer"))}
        data(await james.patch(f"/v1/knowledge-bases/{kb_id}", json=swap))
    async with _person(engine, tenant, "ravi") as ravi, _person(engine, tenant, "nadia") as nadia:
        assert (await _searched(ravi, kb_id), await _searched(nadia, kb_id)) == (200, 403)
    log = AuditLog()
    # A pass takes a capped batch, so rows an earlier test left unsent would fill it: drain until nothing is delivered.
    relay = outbox_relay(engine, {"platform": log.client()})
    while await relay.once():
        pass
    [entry] = [e for e in log.about(kb_id) if e["payload"]["action"] == "knowledge.base.access"]
    members = entry["payload"]["detail"]["changes"]["members"]
    assert [p["id"] for p in members["from"]["principals"]] == ["usr_james", "usr_nadia"], members
    assert [p["id"] for p in members["to"]["principals"]] == ["usr_james", "usr_ravi"], members


async def test_the_base_list_leaves_out_a_named_base_for_a_member_not_on_it(engine: AsyncEngine, tenant: str) -> None:
    async with _person(engine, tenant, "james") as james:
        named = await _base(james, "Vendor review", _named(("james", "editor")))
        open_base = await _base(james, "Branch manual")
        mine = {r["id"] for r in data(await james.get("/v1/knowledge-bases"))["data"]}
    async with _person(engine, tenant, "ravi") as ravi:
        theirs = {r["id"] for r in data(await ravi.get("/v1/knowledge-bases"))["data"]}
    assert (named in mine, open_base in mine) == (True, True), mine
    assert (named in theirs, open_base in theirs) == (False, True), theirs


async def test_a_contributor_named_on_one_base_searches_it_and_reaches_no_other_base_and_makes_none(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _person(engine, tenant, "james") as james:
        mine = await _base(james, "Vendor review", _named(("james", "editor"), ("nadia", "viewer")))
        other = await _base(james, "Payroll review", _named(("james", "editor")))
    async with _signed_in(engine, tenant, f"nadia@{DOMAIN}", TEAM, {TEAM: "viewer"}) as nadia:
        assert (await _searched(nadia, mine), await _searched(nadia, other)) == (200, 403)
        made = await nadia.post("/v1/knowledge-bases", json={"name": "Mine", "owner": "nadia"})
        assert made.status_code == 403, made.text


async def test_a_member_not_on_a_named_base_is_refused_its_sources_items_and_runs(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _base(james, "Vendor review", _named(("james", "editor")))
        [source] = data(await james.get(f"/v1/knowledge-bases/{kb_id}"))["sources"]
        path = f"/v1/sources/{source['sourceId']}"
        control = [(await james.get(f"{path}{tail}")).status_code for tail in ("", "/items", "/runs")]
        assert control == [200, 200, 200], control
    async with _person(engine, tenant, "ravi") as ravi:
        seen = [(await ravi.get(f"{path}{tail}")).status_code for tail in ("", "/items", "/runs")]
    assert seen == [403, 403, 403], seen


async def test_an_editor_cannot_change_the_member_list_but_an_owner_can(engine: AsyncEngine, tenant: str) -> None:
    people = (("james", "owner"), ("maya", "owner"), ("nadia", "editor"), ("ravi", "viewer"))
    async with _person(engine, tenant, "james") as james:
        kb_id = await _base(james, "Vendor review", _named(*people))
    swap = {"access": _named(*people, ("leo", "viewer"))}
    async with _person(engine, tenant, "nadia") as nadia:
        own = await nadia.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"})
        refused = await nadia.patch(f"/v1/knowledge-bases/{kb_id}", json=swap)
        assert (own.status_code, refused.status_code) == (200, 403), (own.text, refused.text)
    # Maya is an owner and not the creator, so it is the level that lets her through.
    async with _person(engine, tenant, "maya") as maya:
        changed = await maya.patch(f"/v1/knowledge-bases/{kb_id}", json=swap)
        assert changed.status_code == 200, changed.text


async def test_an_unlisted_team_admin_joins_a_named_base_by_one_audited_action(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _base(james, "Vendor review", _named(("james", "editor")))
    async with _signed_in(engine, tenant, f"priya@{DOMAIN}", TEAM, {TEAM: "admin"}) as priya:
        before = await priya.get(f"/v1/knowledge-bases/{kb_id}")
        body: dict[str, Any] = before.json()
        error: dict[str, Any] = body.get("error") or {}
        assert (before.status_code, error.get("code")) == (403, "not_shared"), before.text
        first = await priya.post(f"/v1/knowledge-bases/{kb_id}/admin-join")
        again = await priya.post(f"/v1/knowledge-bases/{kb_id}/admin-join")
        assert (first.status_code, again.status_code) == (200, 200), (first.text, again.text)
        shown = data(await priya.get(f"/v1/knowledge-bases/{kb_id}"))["access"]["members"]["principals"]
    assert ("usr_priya", "viewer") in [(p["id"], p["level"]) for p in shown], shown
    log = AuditLog()
    relay = outbox_relay(engine, {"platform": log.client()})
    while await relay.once():
        pass
    joins = [e for e in log.about(kb_id) if "join" in e["payload"]["action"]]
    assert len(joins) == 1, [e["payload"]["action"] for e in log.about(kb_id)]
