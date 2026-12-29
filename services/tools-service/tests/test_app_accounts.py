"""A team keeps several named accounts of one app, by failure mode: a second account replaces the first; a
sign-in on the second account settles the first's instance; a call naming an account runs with another, or with
another team's; and a person's call ignores the account they pinned."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_plugin_sdk.loader import Loaded
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_tools.gateway_calls import _before_policy  # pyright: ignore[reportPrivateUsage]
from ops_tools.modules.seed import load
from ops_tools.modules.service import ModuleService
from ops_tools.modules.tool_users import StaticToolUsers
from ops_tools.plugins.host import PluginHost, module_id_of
from ops_tools.registry import ToolRegistry
from ops_tools.store.connections import ConnectionStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings, plugin_bindings

from .conftest import build_app, response_checker, service_headers, team_credential
from .plugin_desk import plugin as desk
from .test_plugin_credentials import INSTALL
from .test_plugins import ID
from .test_review_decisions import introspect, jwks, person

TEAM = "team_platform"
OTHER = "team_cards"
TOOL = "desk_get_case"
APP = f"plugin:{ID}"


class World:
    def __init__(
        self,
        client: httpx.AsyncClient,
        host: PluginHost,
        registry: ToolRegistry,
        store: ConnectionStore,
        users: StaticToolUsers,
    ):
        self.client, self.host, self.registry, self.store, self.users = client, host, registry, store, users


@pytest.fixture
async def world(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], local_catalog: Any
) -> AsyncIterator[World]:
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    settings = Settings()
    services = ServiceAuth(
        audience="tools", verifiers=service_verifiers(settings, "tools"), scopes=settings.service_scopes
    )
    # A service reaches the public routes too, as agents-service does asking for a person (acting for them).
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0, services=services), services
    )
    store = ConnectionStore(engine, INSTALL)
    host = PluginHost(
        ModuleStore(engine),
        PluginBindings(engine),
        {},
        [Loaded("desk", desk, None)],
        store,
    )
    users = StaticToolUsers()
    app = build_app(engine, seed, tenant, auth=auth, install_clients=INSTALL, plugins=host, users=users)
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tools", event_hooks=hooks
    ) as c:
        yield World(c, host, ToolRegistry(local_catalog, ModuleStore(engine), host), store, users)


def admin(tenant: str, team: str = TEAM) -> dict[str, str]:
    return person(tenant, "Priya Shah", {team: "admin"})


async def connected(w: World, tenant: str, team: str = TEAM) -> str:
    """The team's first Desk account, on with the team's own app; its connection id."""
    credential = await team_credential(w.client, admin(tenant, team), APP)
    on = await w.client.put(
        f"/v1/apps/plugin:{ID}/team", json={"enabled": True, "credentialId": credential}, headers=admin(tenant, team)
    )
    assert on.status_code == 200, on.text
    return str(on.json()["data"]["connectionId"])


async def another(w: World, tenant: str, name: str, team: str = TEAM) -> httpx.Response:
    body = {"name": name, "credentialId": await team_credential(w.client, admin(tenant, team), APP, "eu-app")}
    return await w.client.post(f"/v1/apps/plugin:{ID}/accounts", json=body, headers=admin(tenant, team))


async def signed(w: World, tenant: str, connection_id: str, instance: str, person_id: str = "") -> None:
    """A finished sign-in on the account: the instance its token named, and its token row (the team's or a person's)."""
    await w.host.on_token(tenant, connection_id, {"instance_url": instance})
    await w.store.replace_token(
        tenant,
        connection_id,
        {"access_ct": "ct", "scopes": [], "rotations": 0, "refreshed_at": datetime.now(UTC)},
        person=person_id,
    )


async def test_a_second_named_account_is_made_beside_the_first_which_stays_the_default(
    world: World, tenant: str
) -> None:
    first = await connected(world, tenant)
    made = await another(world, tenant, "EU org")
    assert made.status_code == 201, made.text
    second = made.json()["data"]
    assert second["id"].startswith("ca_") and second["accountName"] == "EU org" and second["appId"] == APP
    page = (await world.client.get(f"/v1/apps/plugin:{ID}", headers=admin(tenant))).json()["data"]
    listed = sorted((a["id"], a["name"], a["default"]) for a in page["accounts"] if a["kind"] == "team")
    assert listed == sorted([(first, "Desk", True), (second["id"], "EU org", False)]), listed
    again = await another(world, tenant, "eu ORG")
    assert again.status_code == 409, again.text


async def test_a_sign_in_on_the_second_account_settles_its_own_instance_and_a_call_naming_it_uses_it(
    world: World, tenant: str
) -> None:
    first = await connected(world, tenant)
    second = (await another(world, tenant, "EU org")).json()["data"]["id"]
    await signed(world, tenant, first, "https://us.my.desk.test")
    await signed(world, tenant, second, "https://eu.my.desk.test")
    default = await world.registry.resolve(TOOL, tenant_id=tenant, team_id=TEAM, run="live")
    named = await world.registry.resolve(TOOL, tenant_id=tenant, team_id=TEAM, run="live", account="EU org")
    assert default is not None and default.module is not None and named is not None and named.module is not None
    assert (default.module["connection_id"], default.module.get("endpoint")) == (
        first,
        "https://us.my.desk.test/api/v1",
    )
    assert (named.module["connection_id"], named.module.get("endpoint")) == (second, "https://eu.my.desk.test/api/v1")


async def test_a_call_naming_an_account_the_team_does_not_hold_is_refused_not_defaulted(
    world: World, tenant: str
) -> None:
    await connected(world, tenant)
    await connected(world, tenant, OTHER)
    assert (await another(world, tenant, "Cards org", OTHER)).status_code == 201
    for name in ("No such org", "Cards org"):
        r = await world.registry.resolve(TOOL, tenant_id=tenant, team_id=TEAM, run="live", account=name)
        assert r is not None and r.module is not None
        assert r.module.get("account_missing") and r.module["connection_id"] is None, (name, r.module)


async def test_a_setting_only_the_default_account_holds_does_not_refuse_a_call_naming_another(
    world: World, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(desk.manifest.headers, "X-Site", "{instance_url}")
    first = await connected(world, tenant)
    second = (await another(world, tenant, "EU org")).json()["data"]["id"]
    await signed(world, tenant, first, "https://us.my.desk.test/{{site")
    await signed(world, tenant, second, "https://eu.my.desk.test")

    async def refused(account: str | None = None) -> str | None:
        r = await world.registry.resolve(TOOL, tenant_id=tenant, team_id=TEAM, run="live", account=account)
        said = _before_policy(r, {"id": "C-1"})
        return said[2] if said else None

    assert "a header cannot carry" in (await refused() or "")
    assert await refused("EU org") is None
    # Asked without an account, the tool is not refused for the whole team: a step may name the other one.
    about = await world.client.get(f"/v1/tools/{TOOL}", headers=service_headers(tenant, team=TEAM))
    assert about.status_code == 200 and about.json()["data"]["unavailable"] is None, about.text

    # A setting no account can change refuses every call, so the tool says so before one is made.
    monkeypatch.setattr(world.host, "locked", {ID: {"instance_url": "https://all.desk.test/{{site"}})
    assert "a header cannot carry" in (await refused("EU org") or "")
    fixed = (await world.client.get(f"/v1/tools/{TOOL}", headers=service_headers(tenant, team=TEAM))).json()["data"]
    assert fixed["unavailable"] and fixed["unavailable"]["code"] == "PLUGIN_DISABLED", fixed
    monkeypatch.setattr(world.host, "locked", {})
    monkeypatch.setitem(desk.manifest.headers, "X-Version", "{api_version}")
    broken = desk.manifest.settings["api_version"].model_copy(update={"default": "1{{"})
    monkeypatch.setitem(desk.manifest.settings, "api_version", broken)
    teams = (await world.client.get(f"/v1/tools/{TOOL}", headers=service_headers(tenant, team=TEAM))).json()["data"]
    assert teams["unavailable"] and teams["unavailable"]["code"] == "PLUGIN_DISABLED", teams


async def test_an_app_the_team_holds_no_account_of_lists_none_rather_than_not_found(world: World, tenant: str) -> None:
    # The agent's and a step's Account picker read this; a 404 drew "Couldn't load the accounts" for a plugin app
    # nobody had signed in to yet. An app id that names nothing stays a 404.
    empty = await world.client.get(f"/v1/apps/{APP}/accounts?usable=1", headers=admin(tenant))
    assert (empty.status_code, empty.json().get("data")) == (200, []), empty.text
    unknown = await world.client.get("/v1/apps/plugin:no.such.app/accounts?usable=1", headers=admin(tenant))
    assert unknown.status_code == 404, unknown.text


async def test_a_persons_call_asks_which_account_until_they_save_a_default(world: World, tenant: str) -> None:
    first = await connected(world, tenant)
    second = (await another(world, tenant, "EU org")).json()["data"]["id"]
    await signed(world, tenant, first, "https://us.my.desk.test")
    await signed(world, tenant, second, "https://eu.my.desk.test")
    await signed(world, tenant, first, "https://us.my.desk.test", "usr_priya")
    await signed(world, tenant, second, "https://eu.my.desk.test", "usr_priya")

    async def used() -> dict[str, Any]:
        r = await world.registry.resolve(TOOL, tenant_id=tenant, team_id=TEAM, run="live", person="usr_priya")
        assert r is not None and r.module is not None
        return dict(r.module)

    async def shown() -> dict[str, bool | None]:
        """Her accounts on the app page: which one it names as her default."""
        page = (await world.client.get(f"/v1/apps/plugin:{ID}", headers=admin(tenant))).json()["data"]
        return {a["name"]: a["myDefault"] for a in page["accounts"] if a["kind"] == "team" if a["mine"]}

    # Two of her sign-ins fit and she saved neither: the call asks which, and the page names no default.
    asked = await used()
    assert asked.get("account_choice") is not None and asked["connection_id"] is None, asked
    assert await shown() == {"Desk": False, "EU org": False}
    pinned = await world.client.put(f"/v1/apps/{APP}/accounts/{first}/default", headers=admin(tenant))
    assert pinned.status_code == 200, pinned.text
    assert (await used())["connection_id"] == first
    assert await shown() == {"Desk": True, "EU org": False}


async def test_a_plugin_tools_page_names_the_teams_account_not_no_connection(
    world: World, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plugin's module row is shared by every team, so it holds no connection; its page shows the calling team's
    default account, the one the gateway signs its calls in through, and another team's stays its own."""
    monkeypatch.setattr(ModuleService, "team_connections", world.host.team_connection)
    ours, theirs = await connected(world, tenant), await connected(world, tenant, OTHER)
    await world.host.ensure(tenant, datetime.now(UTC))
    module_id = module_id_of(desk.manifest)
    for team, conn in ((TEAM, ours), (OTHER, theirs)):
        got = await world.client.get(f"/v1/tool-modules/{module_id}", headers=admin(tenant, team))
        assert got.status_code == 200, got.text
        shown: dict[str, Any] = got.json()["data"]["connection"] or {}
        assert shown.get("id") == conn, shown


async def test_the_first_turn_on_names_the_teams_account(world: World, tenant: str) -> None:
    # The Connect window asks for the account's name; without it the account takes the app's title.
    on = await world.client.put(
        f"/v1/apps/plugin:{ID}/team",
        json={"enabled": True, "accountName": "Billing desk"},
        headers=admin(tenant),
    )
    assert on.status_code == 200, on.text
    detail = await world.client.get(
        f"/v1/apps/{APP}/accounts/{on.json()['data']['connectionId']}",
        headers=admin(tenant),
    )
    assert detail.json()["data"]["accountName"] == "Billing desk", detail.text


async def test_an_account_a_step_or_agent_names_is_not_deleted_until_nothing_names_it(
    world: World, tenant: str
) -> None:
    await connected(world, tenant)
    made = await another(world, tenant, "EU org")
    eu = str(made.json()["data"]["id"])
    world.users.account_uses[(APP, "eu org")] = {"drafts": 1, "published": 2, "workflows": ["wf_a"], "agents": ["ag_b"]}
    refused = await world.client.delete(f"/v1/apps/plugin:{ID}/accounts/{eu}", headers=admin(tenant))
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "account_in_use", refused.text
    error = refused.json()["error"]
    assert (error["details"]["published"], error["details"]["drafts"]) == (2, 1), error
    assert "2 published" in error["message"] and "1 draft" in error["message"], error
    world.users.account_uses.clear()
    gone = await world.client.delete(f"/v1/apps/plugin:{ID}/accounts/{eu}", headers=admin(tenant))
    assert gone.status_code == 204, gone.text


async def test_an_in_use_answer_with_counts_as_text_or_junk_never_lets_the_delete_through(
    world: World, tenant: str
) -> None:
    # The agents service's counts as a numeric string or a float still count; a count that is no number refuses.
    await connected(world, tenant)
    eu = str((await another(world, tenant, "EU org")).json()["data"]["id"])
    world.users.account_uses[(APP, "eu org")] = {"published": "2", "drafts": 1.0}
    refused = await world.client.delete(f"/v1/apps/plugin:{ID}/accounts/{eu}", headers=admin(tenant))
    assert refused.status_code == 409, refused.text
    assert (refused.json()["error"]["details"]["published"], refused.json()["error"]["details"]["drafts"]) == (2, 1)
    world.users.account_uses[(APP, "eu org")] = {"published": "many", "drafts": None}
    junk = await world.client.delete(f"/v1/apps/plugin:{ID}/accounts/{eu}", headers=admin(tenant))
    assert junk.status_code != 204, junk.text
    still = await world.client.get(f"/v1/apps/plugin:{ID}/accounts/{eu}", headers=admin(tenant))
    assert still.status_code == 200, still.text


async def test_each_account_counts_the_people_signed_in_to_it_and_says_who_signs_in(world: World, tenant: str) -> None:
    """The "Each person signs in" card shows how many people signed in to that account, so a count read off the
    team's default, or off every account of the app, says the wrong number on the second account."""
    first = await connected(world, tenant)
    second = (await another(world, tenant, "EU org")).json()["data"]
    each = await world.client.patch(
        f"/v1/apps/{APP}/accounts/{second['id']}",
        json={"revision": second["revision"], "signIn": "person"},
        headers=admin(tenant),
    )
    assert each.status_code == 200, each.text
    await signed(world, tenant, first, "https://us.my.desk.test", "usr_priya")
    await signed(world, tenant, second["id"], "https://eu.my.desk.test", "usr_priya")
    await signed(world, tenant, second["id"], "https://eu.my.desk.test", "usr_maya")
    page = (await world.client.get(f"/v1/apps/{APP}", headers=admin(tenant))).json()["data"]
    rows = {a["name"]: (a["signIn"], a["peopleSignedIn"]) for a in page["accounts"] if a["kind"] == "team"}
    assert rows == {"Desk": ("team", 1), "EU org": ("person", 2)}, rows


async def test_a_deleted_account_leaves_the_team_with_no_account_to_connect_again(
    world: World, engine: AsyncEngine, tenant: str
) -> None:
    async def linked() -> str | None:
        page = (await world.client.get(f"/v1/apps/plugin:{ID}", headers=admin(tenant))).json()["data"]
        assert not [a for a in page["accounts"] if a["kind"] == "team"], page["accounts"]
        binding = await PluginBindings(engine).get(tenant, TEAM, ID)
        assert binding is not None
        return binding.connection_id

    first = await connected(world, tenant)
    at = f"/v1/apps/plugin:{ID}/accounts/{first}"
    assert (await world.client.delete(at, headers=admin(tenant))).status_code == 204
    assert (await world.client.delete(at, headers=admin(tenant))).status_code == 404
    assert await linked() is None, "the deleted account is still the team's"
    # An install that already kept the link: it reads as none, and the next turn-on makes an account.
    with isolation.scope(tenant, TEAM):
        async with engine.begin() as c:
            where = (plugin_bindings.c.tenant_id == tenant, plugin_bindings.c.team_id == TEAM)
            await c.execute(plugin_bindings.update().where(*where).values(connection_id="con_gone"))
    assert await linked() is None, "a link to an account that is gone reads as a link"
    listed = await world.client.get("/v1/tool-modules?pageSize=100", headers=admin(tenant))
    assert listed.status_code == 200, listed.text
    links = {r["templateId"]: r.get("connectionId") for r in listed.json()["data"]["data"]}
    assert f"plugin:{ID}" in links and links[f"plugin:{ID}"] is None, links
    assert await connected(world, tenant) not in (first, "con_gone")


async def test_the_links_of_many_teams_are_checked_with_one_query(
    world: World, engine: AsyncEngine, tenant: str
) -> None:
    await connected(world, tenant)
    bindings = PluginBindings(engine)
    for team in ("team_one", "team_two", "team_three"):
        with isolation.scope(tenant, team):
            async with engine.begin() as c:
                await c.execute(
                    plugin_bindings.insert().values(**await _copied(engine, tenant, team, f"con_gone_{team}"))
                )
    seen: list[str] = []

    def note(*args: object) -> None:
        seen.append(str(args[2]))

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    try:
        found = await bindings.of_plugin(tenant, ID)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", note)
    assert sorted(b.connection_id or "" for b in found if b.team_id != TEAM) == ["", "", ""], found
    assert len([q for q in seen if q.startswith("SELECT connections.")]) == 1, seen


async def _copied(engine: AsyncEngine, tenant: str, team: str, connection_id: str) -> dict[str, Any]:
    """The first team's binding, as `team`'s with `connection_id`."""
    with isolation.scope(tenant, TEAM):
        async with engine.begin() as c:
            of_first = sa.select(plugin_bindings).where(
                plugin_bindings.c.tenant_id == tenant,
                plugin_bindings.c.team_id == TEAM,
                plugin_bindings.c.plugin_id == ID,
            )
            found = await c.execute(of_first)
            row = dict(found.mappings().one())
    return row | {"team_id": team, "connection_id": connection_id}
