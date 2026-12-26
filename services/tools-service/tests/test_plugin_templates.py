"""A plugin's templates as a team sees them, through the real route, by failure mode: a team whose plugin is off
sees none of its templates, or sees them with nothing saying the plugin is off for it; a team sees another plugin's or
nothing at all once its plugin is on; a template's body is missing, so agents-service and documents-service have
nothing to make the copy from; a required tool is named as the plugin's short name, not the operation the team's
module serves; a call naming no team gets every team's view; and a body path outside the plugin folder is read.

The test plugin is tests/plugin_templates/templates_desk, loaded the way OPS_PLUGIN_PATHS loads a developer's plugin."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool

from ops_contracts.templates import CopyRef, Installed, TemplateRequires
from ops_identity import Auth, Identity, dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_plugin_sdk import Plugin
from ops_plugin_sdk.loader import discover
from ops_plugin_sdk.validate import validate
from ops_service_kit.settings import Settings
from ops_tools.plugins.host import PluginHost
from ops_tools.plugins.templates import TemplateOutside, body_of, plugin_templates_router
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings

from .conftest import build_app, response_checker
from .test_review_decisions import introspect, jwks, person

ON, OFF = "team_platform", "team_ops"
PLUGIN = "test.templates"
FOLDER = Path(__file__).parent / "plugin_templates" / "templates_desk"


# A second plugin whose workflow runs its own agent and which brings a knowledge source, written per test.
LINKED = "test.linked"
LINKED_MANIFEST = """\
schema: ops-ai/plugin@2
id: test.linked
title: Linked desk
version: 0.1.0
sdk: "1"
connection: { kinds: [none], sign_in: [team] }
egress: ["https://api.linked.test"]
endpoint: "https://api.linked.test"
tools:
  - { name: get_case, access: read, input: { id: { type: string } }, request: { method: GET, path: "/cases/{id}" } }
  - name: list_articles
    access: read
    knowledge: list_items
    input: { since: { type: string, required: false }, cursor: { type: string, required: false } }
    request: { method: GET, path: "/articles" }
  - name: get_article
    access: read
    knowledge: get_item
    input: { id: { type: string } }
    request: { method: GET, path: "/articles/{id}" }
knowledge_sources:
  - { name: articles, title: Help articles, list: list_articles, get: get_article }
templates:
  - { kind: agent, id: helper, version: 1, path: helper.yaml, requires: { tools: [get_case] } }
  - { kind: workflow, id: triage, version: 1, path: triage.yaml, requires: { tools: [get_case], resources: [helper] } }
"""


def linked_desk(parent: Path) -> Path:
    root = parent / "linked_desk"
    root.mkdir()
    (root / "__init__.py").write_text("from ops_plugin_sdk import Plugin\n\nplugin = Plugin.beside(__file__)\n")
    (root / "plugin.yaml").write_text(LINKED_MANIFEST)
    (root / "helper.yaml").write_text("name: Helper\ninstructions: Help.\n")
    (root / "triage.yaml").write_text("schemaVersion: 2\nid: triage\nname: Triage\nnodes: []\nconnections: []\n")
    return root


# A pack: templates only, with no connection, endpoint, egress or tools, as the core pack ships its case and task types.
PACK = "test.pack"
PACK_MANIFEST = """\
schema: ops-ai/plugin@2
id: test.pack
title: Core types
version: 0.1.0
sdk: "1"
templates:
  - { kind: case_type, id: complaint, version: 1, path: complaint.yaml }
  - { kind: task_type, id: callback, version: 1, path: callback.yaml }
  - { kind: guardrail, id: no-advice, version: 1, path: no-advice.yaml }
"""


def type_pack(parent: Path) -> Path:
    root = parent / "type_pack"
    root.mkdir()
    (root / "__init__.py").write_text("from ops_plugin_sdk import Plugin\n\nplugin = Plugin.beside(__file__)\n")
    (root / "plugin.yaml").write_text(PACK_MANIFEST)
    (root / "complaint.yaml").write_text("name: Complaint\nfields: []\n")
    (root / "callback.yaml").write_text("name: Call back\nfields: []\n")
    (root / "no-advice.yaml").write_text("name: No advice\ntopics: [investment advice]\n")
    return root


class FakeCopies:
    """agents-service's and documents-service's template lists for the linked desk, as their own tests prove them:
    the helper agent is added, the triage workflow is not."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []

    async def of(self, tenant_id: str, team_id: str, source: str) -> list[dict[str, Any]]:
        self.asked.append((tenant_id, team_id, source))
        # Each part is built from the shape agents-service sends, so the fake never holds fewer fields than a real
        # answer.
        requires = TemplateRequires(tools=[], bind=[]).model_dump(by_alias=True)
        base: dict[str, Any] = {"source": source, "version": 1, "requires": requires}
        none = Installed(copies=0, version=None, newer_available=False).model_dump(by_alias=True)
        copy = CopyRef(
            id="tcp_1", kind="agent", record_id="ag_1", source=source, template_id="helper", version=1
        ).model_dump(by_alias=True)
        return [
            base
            | {
                "kind": "agent",
                "id": "helper",
                "title": "Helper",
                "state": "added",
                "copy": copy,
                "installed": none | {"copies": 1, "version": 1},
                "addCell": {"area": "agents", "action": "create"},
                "removeCell": {"area": "agents", "action": "delete"},
            },
            base
            | {
                "kind": "workflow",
                "id": "triage",
                "title": "Triage",
                "state": "available",
                "copy": None,
                "installed": none,
                "addCell": {"area": "workflows", "action": "create"},
            },
        ]

    # Whether the team has made a source of the desk's articles yet.
    made = False

    async def sources(self, tenant_id: str, team_id: str, plugin: str) -> list[dict[str, Any]]:
        return [{"id": "src_1", "name": "Help articles", "source": "articles", "kbIds": ["kb_1"]}] if self.made else []


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    loaded = discover(found=[], folders=[str(FOLDER), str(linked_desk(tmp_path)), str(type_pack(tmp_path))])
    assert all(item.ok for item in loaded), [item.error for item in loaded if not item.ok]
    host = PluginHost(ModuleStore(engine), PluginBindings(engine), {}, loaded)
    bindings = PluginBindings(engine)
    await bindings.put(tenant, ON, PLUGIN, enabled=True, connection_id=None, settings={}, by="test")
    await bindings.put(tenant, OFF, PLUGIN, enabled=False, connection_id=None, settings={}, by="test")
    await bindings.put(tenant, ON, LINKED, enabled=True, connection_id=None, settings={}, by="test")
    await bindings.put(tenant, ON, PACK, enabled=True, connection_id=None, settings={}, by="test")
    # People sign in with the platform's tokens; services with the dev service key, as the tools tests sign them.
    dev = Auth.for_dev(Settings(), audience="tools", name="dev", email="dev", tenant_id=tenant)
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0, services=dev.services), dev.services
    )
    app = build_app(engine, seed, tenant, auth=auth)
    app.include_router(plugin_templates_router(host, FakeCopies()))
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tools", event_hooks=hooks
    ) as c:
        yield c


def service(tenant: str, team: str | None, name: str = "agents", scopes: list[str] | None = None) -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service=name,
        audience="tools",
        tenant_id=tenant,
        team_id=team,
        scopes=scopes if scopes is not None else ["tools:view"],
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


async def listed(c: httpx.AsyncClient, headers: dict[str, str], **params: str) -> list[dict[str, Any]]:
    r = await c.get("/v1/plugin-templates", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return list(r.json()["data"])


async def test_every_team_sees_every_installed_plugins_templates_and_an_off_one_says_why(
    client: httpx.AsyncClient, tenant: str
) -> None:
    on = [t for t in await listed(client, person(tenant, "Priya Shah", {ON: "builder"})) if t["plugin"]["id"] == PLUGIN]
    off = [
        t for t in await listed(client, person(tenant, "Maya Okafor", {OFF: "builder"})) if t["plugin"]["id"] == PLUGIN
    ]
    want = [
        ("agent", "case-helper"),
        ("document_type", "case-letter"),
        ("skill", "close-politely"),
        ("workflow", "case-review"),
    ]
    assert sorted((t["kind"], t["id"]) for t in on) == want
    assert sorted((t["kind"], t["id"]) for t in off) == want
    # The team switch decides what runs, so a copy's install can say why it cannot be made yet.
    assert all(t["off"] is None for t in on)
    assert all(t["off"] == "Case desk is off for this team; a team admin turns it on." for t in off)


async def test_each_template_carries_its_body_source_version_and_the_teams_operations(
    client: httpx.AsyncClient, tenant: str
) -> None:
    [agent] = [t for t in await listed(client, service(tenant, ON), kind="agent") if t["plugin"]["id"] == PLUGIN]
    assert agent["source"] == f"plugin:{PLUGIN}"
    assert agent["plugin"] == {"id": PLUGIN, "title": "Case desk", "version": "0.2.0"}
    assert agent["version"] == 2 and agent["title"] == "Case helper"
    assert agent["body"]["role"].startswith("Reads a case")
    # The tools are the operations the team's plugin module serves, so the copy grants what the gateway calls.
    assert agent["requires"]["tools"] == ["templates_get_case", "templates_close_case"]
    assert agent["requires"]["bind"] == [{"knowledge_base": "Case articles"}, {"model_alias": "chat"}]
    # The digest is the body's fingerprint: a copy keeps it, so a changed template shows as changed since install.
    body = json.dumps(agent["body"], sort_keys=True, separators=(",", ":")).encode()
    assert agent["digest"] == hashlib.sha256(body).hexdigest()
    [workflow] = [t for t in await listed(client, service(tenant, ON), kind="workflow") if t["plugin"]["id"] == PLUGIN]
    assert workflow["body"]["schemaVersion"] == 2 and workflow["body"]["id"] == "case_review"


async def test_a_call_naming_no_team_or_without_tools_view_is_refused(client: httpx.AsyncClient, tenant: str) -> None:
    # The identity layer refuses a service token naming no team before the route runs; the route refuses any other
    # caller with no team, so no call gets every team's view.
    no_team = await client.get("/v1/plugin-templates", headers=service(tenant, None))
    assert no_team.status_code == 403 and no_team.json()["error"]["code"] == "team_required", no_team.text
    unscoped = await client.get("/v1/plugin-templates", headers=service(tenant, ON, "documents", scopes=[]))
    assert unscoped.status_code == 403, unscoped.text


async def test_a_workflow_names_the_resources_it_needs_and_a_knowledge_source_is_a_resource(
    client: httpx.AsyncClient, tenant: str
) -> None:
    mine = {t["id"]: t for t in await listed(client, service(tenant, ON)) if t["plugin"]["id"] == LINKED}
    # Named as the copy route names a resource, so a preview and an add find the team's copy of it.
    assert mine["triage"]["requires"]["resources"] == [f"plugin:{LINKED}:helper"]
    assert mine["helper"]["requires"]["resources"] == []
    articles = mine["articles"]
    assert articles["kind"] == "knowledge_source" and articles["title"] == "Help articles"
    assert articles["requires"]["tools"] == ["linked_list_articles", "linked_get_article"]
    assert articles["requires"]["bind"] == [{"knowledge_base": "Help articles"}]
    only = await listed(client, service(tenant, ON), kind="knowledge_source")
    assert [t["id"] for t in only] == ["articles"]


async def test_the_apps_resources_say_who_may_add_each_and_hold_its_knowledge_source(
    client: httpx.AsyncClient, tenant: str
) -> None:
    async def tab(roles: dict[str, str]) -> dict[str, dict[str, Any]]:
        r = await client.get(f"/v1/apps/plugin:{LINKED}/resources", headers=person(tenant, "Ravi Menon", roles))
        assert r.status_code == 200, r.text
        return {row["id"]: row for row in r.json()["data"]}

    viewer, builder = await tab({ON: "viewer"}), await tab({ON: "builder"})
    assert sorted(viewer) == ["articles", "helper", "triage"]
    # Added already: nothing to add, and Open finds the team's copy.
    assert (viewer["helper"]["canAdd"], viewer["helper"]["copy"]["recordId"]) == (False, "ag_1")
    assert viewer["helper"]["reason"] is None and viewer["helper"]["service"] == "agents"
    # A viewer's role cannot create workflows or edit knowledge: told who can, in words.
    assert (viewer["triage"]["canAdd"], viewer["triage"]["reason"]) == (False, "A builder adds this.")
    assert (viewer["articles"]["kind"], viewer["articles"]["canAdd"]) == ("knowledge_source", False)
    assert builder["triage"]["canAdd"] is True and builder["triage"]["reason"] is None
    # The linked desk signs in with nothing, so its knowledge source can be added at once.
    assert (builder["articles"]["state"], builder["articles"]["canAdd"]) == ("available", True)
    assert builder["articles"]["service"] == "kb"
    # Remove is offered only to a role whose delete the API would take.
    assert (viewer["helper"]["canRemove"], builder["helper"]["canRemove"]) == (False, True)
    # Once the team made a source of it, the knowledge source reads added, its copy that source.
    FakeCopies.made = True
    try:
        added = (await tab({ON: "builder"}))["articles"]
    finally:
        FakeCopies.made = False
    assert (added["state"], added["canAdd"], added["copy"]["recordId"]) == ("added", False, "src_1")
    assert added["canRemove"] is True


def test_a_body_outside_the_plugin_folder_is_never_read(tmp_path: Path) -> None:
    plugin = Plugin.beside(str(FOLDER / "__init__.py"))
    [agent] = [t for t in plugin.manifest.templates if t.kind == "agent"]
    escaped = agent.model_copy(update={"path": "../../../conftest.py"})
    with pytest.raises(TemplateOutside):
        body_of(plugin, escaped)


async def test_a_pack_with_no_connection_loads_lists_its_templates_and_needs_no_sign_in(
    client: httpx.AsyncClient, tenant: str, tmp_path: Path
) -> None:
    _, problems = validate(tmp_path / "type_pack")
    assert problems == [], [str(p) for p in problems]
    on = [t for t in await listed(client, service(tenant, ON)) if t["plugin"]["id"] == PACK]
    assert sorted((t["kind"], t["id"]) for t in on) == [
        ("case_type", "complaint"),
        ("guardrail", "no-advice"),
        ("task_type", "callback"),
    ]
    assert next(t for t in on if t["id"] == "no-advice")["body"]["topics"] == ["investment advice"]


async def test_no_connection_is_held_while_the_resources_tab_asks_for_the_teams_copies(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The copies are asked of agents-service and documents-service: no connection is held while they answer.
    checked_out: list[int] = []
    asked = FakeCopies.of

    async def watched(self: FakeCopies, *args: str) -> list[dict[str, Any]]:
        pool = engine.pool
        assert isinstance(pool, QueuePool)
        checked_out.append(pool.checkedout())
        return await asked(self, *args)

    listed = FakeCopies.sources

    async def watched_sources(self: FakeCopies, *args: str) -> list[dict[str, Any]]:
        pool = engine.pool
        assert isinstance(pool, QueuePool)
        checked_out.append(pool.checkedout())
        return await listed(self, *args)

    monkeypatch.setattr(FakeCopies, "of", watched)
    monkeypatch.setattr(FakeCopies, "sources", watched_sources)
    r = await client.get(f"/v1/apps/plugin:{LINKED}/resources", headers=person(tenant, "Ravi Menon", {ON: "builder"}))
    assert (r.status_code, checked_out) == (200, [0, 0]), r.text
