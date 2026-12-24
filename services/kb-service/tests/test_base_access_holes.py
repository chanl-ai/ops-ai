"""Ways a person reached a named knowledge base they should not, by failure mode: attaching a named base's source to
a base of their own; an editor deleting the base or changing its owner; an owner or creator matched by an email the
sign-in provider never verified, or by email on a row that stores the user id; a base list that hides a base from its
owner or creator; and a grant read that fails and lets someone in. Levels are `viewer`, `editor` and `owner`. A token
carries `email_verified`; a row written before owners and creators were stored as the user id holds an email, and
matches only a caller whose email is verified."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access import encode_grid
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.people import StaticPeople
from ops_kb.store.knowledge import outbox_relay
from ops_policy import mint
from ops_service_kit.settings import Settings

from .test_bases_and_sources import data
from .test_ownership import PLATFORM, _jwks, _no_keys  # pyright: ignore[reportPrivateUsage]
from .test_settings_audit import AuditLog

TEAM = "team_ops"
DOMAIN = "harborpine.example"
RISK_ROLE = "role_ai_risk"
RISK_GRID = {RISK_ROLE: encode_grid([("risk", "manage", "all")])}


def _as(
    engine: AsyncEngine,
    tenant: str,
    name: str,
    *,
    sub: str | None = None,
    email: str | None = None,
    verified: bool = True,
    risk: bool = False,
    people: StaticPeople | None = None,
) -> httpx.AsyncClient:
    """kb-service as platform-service would sign in a builder of the team: `sub` and `email` default to the name's,
    `verified` is the token's `email_verified`, and `risk` adds AI Risk manage through a custom role."""
    auth = Auth(
        Identity(audience="kb", jwks=_jwks, introspect=_no_keys, key_cache_s=0),
        ServiceAuth(audience="kb", verifiers=service_verifiers(Settings(), "kb")),
    )
    app = create_kb_app(
        engine,
        auth=auth,
        files=KnowledgeFiles(Path(mkdtemp(prefix="kb-files-"))),
        agents=StaticAgents(),
        people=people,
    )
    claims: dict[str, Any] = {
        "sub": sub or f"usr_{name}",
        "email": email or f"{name}@{DOMAIN}",
        "email_verified": verified,
        "name": name,
        "kind": "person",
        "security_team": "team_security",
        "aud": ["kb"],
        "tenant_id": tenant,
        "team_ids": [TEAM],
        "roles": {TEAM: "builder"},
        "access": {TEAM: ["builder", RISK_ROLE] if risk else ["builder"]},
        "grids": RISK_GRID if risk else {},
        "perm_version": 1,
        "auth_method": "session",
    }
    headers = {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": TEAM}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb", headers=headers)


def _named(*people: tuple[str, str]) -> dict[str, Any]:
    return {"members": {"mode": "named", "principals": [{"id": f"usr_{n}", "level": lv} for n, lv in people]}}


async def _make(client: httpx.AsyncClient, name: str, owner: str, **more: Any) -> str:
    made = data(await client.post("/v1/knowledge-bases", json={"name": name, "owner": owner, **more}), 201)
    page = {"title": "Fees", "text": "Wire fee 25."}
    data(await client.post(f"/v1/knowledge-bases/{made['id']}/pages", json=page), 201)
    return made["id"]


async def _source_of(client: httpx.AsyncClient, kb_id: str) -> str:
    [source] = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["sources"]
    return source["sourceId"]


async def _attach(client: httpx.AsyncClient, kb_id: str, source_id: str) -> httpx.Response:
    return await client.post(f"/v1/knowledge-bases/{kb_id}/sources", json={"sourceIds": [source_id]})


def _refused(r: httpx.Response) -> tuple[int, str | None]:
    body: dict[str, Any] = r.json() if r.content else {}
    error: dict[str, Any] = body.get("error") or {}
    return r.status_code, error.get("code")


async def test_attaching_a_named_bases_source_to_your_own_base_needs_a_right_to_read_it(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james") as james:
        named = await _make(james, "Vendor review", "usr_james", access=_named(("james", "owner"), ("nadia", "viewer")))
        source = await _source_of(james, named)
    async with _as(engine, tenant, "ravi") as ravi:
        mine = await _make(ravi, "Ravi notes", "usr_ravi")
        refused = await _attach(ravi, mine, source)
        assert _refused(refused) == (403, "not_shared")
        assert source not in {s["sourceId"] for s in data(await ravi.get(f"/v1/knowledge-bases/{mine}"))["sources"]}
    # The control: someone the base lists attaches the same source to their own base.
    async with _as(engine, tenant, "nadia") as nadia:
        hers = await _make(nadia, "Nadia notes", "usr_nadia")
        allowed = await _attach(nadia, hers, source)
        assert allowed.status_code == 200


async def test_an_ai_risk_manager_attaches_only_a_risk_bases_source_to_a_risk_base(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james", risk=True) as james:
        risk_base = await _make(james, "Vendor review", "usr_james", app="risk", access=_named(("james", "owner")))
        plain = await _make(james, "Payroll review", "usr_james", access=_named(("james", "owner")))
        risk_source, plain_source = await _source_of(james, risk_base), await _source_of(james, plain)
    async with _as(engine, tenant, "leo", risk=True) as leo:
        own = await _make(leo, "Leo review", "usr_leo", app="risk", access=_named(("leo", "owner")))
        refused = await _attach(leo, own, plain_source)
        assert _refused(refused) == (403, "not_shared")
        allowed = await _attach(leo, own, risk_source)
        assert allowed.status_code == 200


async def test_an_editor_cannot_delete_a_named_base_but_an_owner_can(engine: AsyncEngine, tenant: str) -> None:
    async with _as(engine, tenant, "james") as james:
        kb_id = await _make(james, "Vendor review", "usr_james", access=_named(("james", "owner"), ("nadia", "editor")))
    async with _as(engine, tenant, "nadia") as nadia:
        refused = await nadia.delete(f"/v1/knowledge-bases/{kb_id}")
        assert _refused(refused) == (403, "not_shared")
    async with _as(engine, tenant, "james") as james:
        assert (await james.get(f"/v1/knowledge-bases/{kb_id}")).status_code == 200
        assert (await james.delete(f"/v1/knowledge-bases/{kb_id}")).status_code == 204


async def test_an_editor_cannot_make_themself_the_owner_of_a_named_base(engine: AsyncEngine, tenant: str) -> None:
    async with _as(engine, tenant, "james") as james:
        kb_id = await _make(james, "Vendor review", "usr_james", access=_named(("james", "owner"), ("nadia", "editor")))
    async with _as(engine, tenant, "nadia") as nadia:
        refused = await nadia.patch(f"/v1/knowledge-bases/{kb_id}", json={"owner": "usr_nadia"})
        assert _refused(refused) == (403, "not_shared")
    async with _as(engine, tenant, "james") as james:
        assert data(await james.get(f"/v1/knowledge-bases/{kb_id}"))["owner"] == "usr_james"
        changed = await james.patch(f"/v1/knowledge-bases/{kb_id}", json={"owner": "usr_maya"})
        assert changed.status_code == 200


async def test_an_owner_stored_as_an_email_matches_only_a_caller_whose_email_is_verified(
    engine: AsyncEngine, tenant: str
) -> None:
    """A row written before owners were stored as the user id holds an email."""
    async with _as(engine, tenant, "james") as james:
        kb_id = await _make(james, "Vendor review", f"maya@{DOMAIN}", access=_named(("james", "owner")))
    async with _as(engine, tenant, "mallory", email=f"maya@{DOMAIN}", verified=False) as mallory:
        refused = await mallory.get(f"/v1/knowledge-bases/{kb_id}")
        assert _refused(refused) == (403, "not_shared")
    async with _as(engine, tenant, "mallory", email=f"maya@{DOMAIN}", verified=True) as maya:
        assert (await maya.get(f"/v1/knowledge-bases/{kb_id}")).status_code == 200


async def test_a_new_base_names_its_creator_by_user_id_so_an_email_alone_reaches_nothing(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james") as james:
        kb_id = await _make(james, "Vendor review", "usr_leo", access=_named(("nadia", "viewer")))
        assert (await james.get(f"/v1/knowledge-bases/{kb_id}")).status_code == 200
    async with _as(engine, tenant, "impostor", email=f"james@{DOMAIN}", verified=True) as impostor:
        refused = await impostor.get(f"/v1/knowledge-bases/{kb_id}")
        assert _refused(refused) == (403, "not_shared")


async def test_the_base_list_shows_a_named_base_to_its_owner_and_creator_though_unlisted(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james") as james:
        kb_id = await _make(james, "Vendor review", "usr_maya", access=_named(("nadia", "viewer")))
        by_creator = {r["id"] for r in data(await james.get("/v1/knowledge-bases"))["data"]}
    async with _as(engine, tenant, "maya") as maya:
        by_owner = {r["id"] for r in data(await maya.get("/v1/knowledge-bases"))["data"]}
    async with _as(engine, tenant, "ravi") as ravi:
        by_other = {r["id"] for r in data(await ravi.get("/v1/knowledge-bases"))["data"]}
    assert (kb_id in by_creator, kb_id in by_owner, kb_id in by_other) == (True, True, False)


async def test_a_risk_only_reader_cannot_attach_a_risk_bases_source_to_a_plain_base(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james", risk=True) as james:
        risk_base = await _make(james, "Vendor review", "usr_james", app="risk", access=_named(("james", "owner")))
        source = await _source_of(james, risk_base)
    async with _as(engine, tenant, "leo", risk=True) as leo:
        plain = await _make(leo, "Leo notes", "usr_leo")
        refused = await _attach(leo, plain, source)
        assert _refused(refused) == (403, "not_shared")


async def test_a_named_base_made_the_console_way_stays_fully_usable_by_its_creator(
    engine: AsyncEngine, tenant: str
) -> None:
    """The console sends the creator's own email as the owner, with a member list that does not name them; their token's
    email is unverified, so only a grant by user id lets them in."""
    people = StaticPeople({f"maya@{DOMAIN}": "Maya", "usr_maya": "Maya"})
    async with _as(engine, tenant, "maya", verified=False, people=people) as maya:
        kb_id = await _make(maya, "Vendor review", f"maya@{DOMAIN}", access=_named(("nadia", "viewer")))
        got = await maya.get(f"/v1/knowledge-bases/{kb_id}")
        listed = {r["id"] for r in data(await maya.get("/v1/knowledge-bases"))["data"]}
        changed = await maya.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"})
        assert (got.status_code, kb_id in listed, changed.status_code) == (200, True, 200)
        assert (await maya.delete(f"/v1/knowledge-bases/{kb_id}")).status_code == 204


async def test_a_named_bases_owner_email_that_names_a_person_gives_that_person_an_owner_grant(
    engine: AsyncEngine, tenant: str
) -> None:
    people = StaticPeople({f"ravi@{DOMAIN}": "Ravi", "usr_ravi": "Ravi"})
    async with _as(engine, tenant, "maya", people=people) as maya:
        kb_id = await _make(maya, "Vendor review", f"ravi@{DOMAIN}", access=_named(("nadia", "viewer")))
    async with _as(engine, tenant, "ravi", verified=False, people=people) as ravi:
        assert (await ravi.get(f"/v1/knowledge-bases/{kb_id}")).status_code == 200


async def test_changing_a_bases_owner_to_an_email_that_names_a_person_makes_them_an_owner(
    engine: AsyncEngine, tenant: str
) -> None:
    people = StaticPeople({f"ravi@{DOMAIN}": "Ravi", "usr_ravi": "Ravi"})
    async with _as(engine, tenant, "maya", people=people) as maya:
        kb_id = await _make(maya, "Vendor review", "usr_maya", access=_named(("nadia", "viewer")))
        moved = await maya.patch(f"/v1/knowledge-bases/{kb_id}", json={"owner": f"ravi@{DOMAIN}"})
        assert moved.status_code == 200
    async with _as(engine, tenant, "ravi", verified=False, people=people) as ravi:
        got = await ravi.get(f"/v1/knowledge-bases/{kb_id}")
        changed = await ravi.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"})
        assert (got.status_code, changed.status_code) == (200, 200)


async def test_changing_a_bases_owner_to_an_email_nobody_has_grants_no_one(engine: AsyncEngine, tenant: str) -> None:
    people = StaticPeople({"usr_maya": "Maya"})
    async with _as(engine, tenant, "maya", people=people) as maya:
        kb_id = await _make(maya, "Vendor review", "usr_maya", access=_named(("nadia", "viewer")))
        moved = await maya.patch(f"/v1/knowledge-bases/{kb_id}", json={"owner": f"ravi@{DOMAIN}"})
        assert moved.status_code == 200
    async with _as(engine, tenant, "ravi", verified=False, people=people) as ravi:
        assert _refused(await ravi.get(f"/v1/knowledge-bases/{kb_id}")) == (403, "not_shared")


async def test_an_open_base_made_named_keeps_its_owner_email_person_able_to_use_it(
    engine: AsyncEngine, tenant: str
) -> None:
    people = StaticPeople({f"maya@{DOMAIN}": "Maya", "usr_maya": "Maya"})
    async with _as(engine, tenant, "james", people=people) as james:
        kb_id = await _make(james, "Vendor review", f"maya@{DOMAIN}")
        named = await james.patch(f"/v1/knowledge-bases/{kb_id}", json={"access": _named(("james", "editor"))})
        assert named.status_code == 200
    async with _as(engine, tenant, "maya", verified=False, people=people) as maya:
        got = await maya.get(f"/v1/knowledge-bases/{kb_id}")
        listed = {r["id"] for r in data(await maya.get("/v1/knowledge-bases"))["data"]}
        assert (got.status_code, kb_id in listed) == (200, True)


async def test_an_owner_transfer_writes_one_access_entry_naming_the_base_the_new_owner_and_the_actor(
    engine: AsyncEngine, tenant: str
) -> None:
    people = StaticPeople({f"ravi@{DOMAIN}": "Ravi", "usr_ravi": "Ravi"})
    async with _as(engine, tenant, "maya", people=people) as maya:
        kb_id = await _make(maya, "Vendor review", "usr_maya", access=_named(("nadia", "viewer")))
        assert (await maya.patch(f"/v1/knowledge-bases/{kb_id}", json={"owner": f"ravi@{DOMAIN}"})).status_code == 200
    log = AuditLog()
    relay = outbox_relay(engine, {"platform": log.client()})
    while await relay.once():
        pass
    [entry] = [e for e in log.about(kb_id) if e["payload"]["action"] == "knowledge.base.access"]
    assert entry["actor"] == "usr_maya", entry
    assert "usr_ravi" in json.dumps(entry["payload"]["detail"]), entry


async def test_an_owner_given_as_a_user_id_the_workspace_does_not_know_gets_no_grant(
    engine: AsyncEngine, tenant: str
) -> None:
    people = StaticPeople({"usr_maya": "Maya"})
    async with _as(engine, tenant, "maya", people=people) as maya:
        kb_id = await _make(maya, "Vendor review", "usr_ghost", access=_named(("nadia", "viewer")))
    async with _as(engine, tenant, "ghost", verified=False, people=people) as ghost:
        got = _refused(await ghost.get(f"/v1/knowledge-bases/{kb_id}"))
        listed = {r["id"] for r in data(await ghost.get("/v1/knowledge-bases"))["data"]}
        assert (got, kb_id in listed) == ((403, "not_shared"), False)


async def test_a_base_is_still_made_when_the_people_directory_is_down_and_only_its_creator_is_granted(
    engine: AsyncEngine, tenant: str
) -> None:
    down = StaticPeople(down=True)
    async with _as(engine, tenant, "maya", verified=False, people=down) as maya:
        kb_id = await _make(maya, "Vendor review", f"ravi@{DOMAIN}", access=_named(("nadia", "viewer")))
        assert (await maya.get(f"/v1/knowledge-bases/{kb_id}")).status_code == 200
    async with _as(engine, tenant, "ravi", verified=False, people=down) as ravi:
        assert _refused(await ravi.get(f"/v1/knowledge-bases/{kb_id}")) == (403, "not_shared")
