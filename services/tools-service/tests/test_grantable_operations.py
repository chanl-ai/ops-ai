"""GET /v1/grantable-operations, what agents-service grants and hands a run from, and GET /v1/tools/{name},
how many approvers a call needs, by failure mode: an operation that /v1/calls would refuse (hidden, unpublished,
drifted) offered to an agent, a model handed no usable input schema, another tenant's operations listed, a person
or a token without `tools:view` reading the list, a registry operation's access class reported as unknown, and a
tool listed without its module's data class or the registry's own rows (what the MCP adapter lists from) gaining it."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.registry import ToolRegistry
from ops_tools.store.modules import ModuleStore

from .conftest import Api, service_headers, team_of


async def grantable(api: Api, tenant: str | None = None, team: str | None = None) -> list[dict[str, Any]]:
    r = await api.client.get("/v1/grantable-operations", headers=service_headers(tenant or api.tenant, team=team))
    assert r.status_code == 200, r.text
    return list(r.json()["data"])


async def callable_names(store: ModuleStore, tenant: str, team: str | None) -> set[str]:
    """What /v1/calls would run for `team`: enabled operations of its own and workspace-level published modules that
    have not drifted."""
    return {
        op["name"]
        for m in await store.all(tenant)
        if m["status"] == "published" and not m["drift"] and m["team_id"] in (team, None)
        for op in m["operations"]
        if op["enabled"]
    }


async def test_only_operations_the_gateway_would_run_are_offered(api: Api, engine: AsyncEngine) -> None:
    store = ModuleStore(engine)
    core = await store.get(api.tenant, "mod_core_banking")
    cards = await store.get(api.tenant, "mod_card_platform")
    assert core and cards and core["status"] == "published" and cards["status"] == "published"
    hidden = core["operations"][0]["name"]
    ops = [{**o, "enabled": o["name"] != hidden} for o in core["operations"]]
    await store.put({**core, "operations": ops}, expected_revision=core["revision"])  # pyright: ignore[reportArgumentType]
    await store.put({**cards, "drift": True}, expected_revision=cards["revision"])

    team = core["team_id"]
    names = {o["name"] for o in await grantable(api, team=team)}

    assert names == await callable_names(store, api.tenant, team)
    assert hidden not in names
    assert not names & {o["name"] for o in cards["operations"]}
    in_review = [m for m in await store.all(api.tenant) if m["status"] != "published"]
    assert in_review and not names & {o["name"] for m in in_review for o in m["operations"]}


async def test_each_operation_carries_a_json_schema_for_its_input(api: Api, engine: AsyncEngine) -> None:
    by_name = {o["name"]: o for o in await grantable(api, team=await team_of(engine, api.tenant, "mod_core_banking"))}
    profile = by_name["get_customer_profile"]
    assert profile["description"] == "Name, contact details and products held by a customer"
    assert profile["access"] == "read" and profile["requiresApproval"] is False
    assert profile["moduleId"] == "mod_core_banking"
    assert profile["inputSchema"] == {
        "type": "object",
        "properties": {"customerId": {"type": "string", "description": "Customer number", "examples": ["CUS-118842"]}},
        "required": ["customerId"],
        "additionalProperties": False,
    }
    # A write waits by its own answer, else its app's and the team's (effective_answer); the seed gives a declared wait
    # the answer "reviewer".
    assert by_name["send_reply"]["requiresApproval"] is True


async def test_another_tenants_operations_are_not_listed(api: Api) -> None:
    assert await grantable(api)
    # A tenant nobody seeded holds the platform's own tools alone (ensure_platform_tools), none of the seeded tenant's.
    # The file and knowledge tools are built-ins every tenant is written, so they are left out of the
    # comparison: built-ins become per-team declared defaults with provisioning (PV1), and this test is about leakage.
    built_in = {"read_file", "read_document", "search_knowledge"}
    assert {t["name"] for t in await grantable(api, "tenant_nobody_seeded")} - built_in == {
        "send_reply",
        "open_case",
        "send_acknowledgement",
    }


@pytest.mark.parametrize("path", ["/v1/grantable-operations", "/v1/tools/update_address"])
async def test_the_registry_reads_are_for_services_holding_tools_view(api: Api, engine: AsyncEngine, path: str) -> None:
    team = await team_of(engine, api.tenant, "mod_core_banking")
    r = await api.client.get(path, headers={"X-Dev-User": "Maya Okafor"})
    assert r.status_code == 401, r.text
    unscoped = await api.client.get(path, headers=service_headers(api.tenant, scopes=[], team=team))
    assert unscoped.status_code == 403 and unscoped.json()["error"]["code"] == "scope_required", unscoped.text
    assert (await api.client.get(path, headers=service_headers(api.tenant, team=team))).status_code == 200


async def test_a_registry_operations_access_class_is_known(api: Api, engine: AsyncEngine) -> None:
    team = await team_of(engine, api.tenant, "mod_core_banking")
    r = await api.client.get("/v1/tools/update_address", headers=service_headers(api.tenant, team=team))
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (data["name"], data["access"]) == ("update_address", "write")
    assert data["approval"]["approvers"] == 1 and "selfApproval" not in data["approval"]
    missing = await api.client.get("/v1/tools/no_such_tool", headers=service_headers(api.tenant))
    assert missing.status_code == 404


async def test_a_tool_carries_its_modules_data_class_and_the_registrys_own_rows_do_not(
    api: Api, engine: AsyncEngine, local_catalog: Any
) -> None:
    store = ModuleStore(engine)
    # The list is asked first: the first request of a workspace makes its built-in modules.
    rows = await grantable(api, team=await team_of(engine, api.tenant, "mod_core_banking"))
    classes = {str(m["id"]): m["data_classification"] for m in await store.all_teams(api.tenant)}
    expected = {r["name"]: classes.get(r["moduleId"]) for r in rows}
    assert len(set(expected.values())) > 1, "the seed offers tools of modules with different classes"
    assert {r["name"]: r.get("dataClassification") for r in rows} == expected

    # The registry's rows are what the MCP adapter lists from: they stay as they were, and a tool of the catalogue,
    # which has no module, has no class to carry.
    own = await ToolRegistry(local_catalog, store).grantable(api.tenant, lambda m, operation=None: True)
    bare = await ToolRegistry(local_catalog).grantable(api.tenant)
    assert own and bare and not [r["name"] for r in [*own, *bare] if "data_classification" in r]
