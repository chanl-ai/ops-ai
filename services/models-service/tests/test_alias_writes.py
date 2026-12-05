"""Who changes model aliases, by failure mode: an owner-only rule outside the roles matrix refuses the account admin the
matrix allows; or someone the matrix does not allow (`settings.manage`, as for provider connections) re-points every
agent of the account onto another model."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from ops_identity.fastapi import current_principal, current_tenant_caller
from ops_models.app import create_models_app
from ops_models.catalog import Catalog
from ops_models.store import Aliases, Providers
from ops_service_kit.contract import response_checker
from ops_service_kit.tenancy import SHARED_SCOPE
from ops_store import isolation

from .conftest import PRICE, SERVICE, Models
from .test_provider_keys import people


@pytest.fixture
async def client(models: Models) -> AsyncIterator[httpx.AsyncClient]:
    app = create_models_app(models.engine)
    # The seeded account, whose scripted connection the alias names.
    person = people("local")
    app.dependency_overrides[current_principal] = person
    app.dependency_overrides[current_tenant_caller] = person
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://models", event_hooks=hooks
    ) as c:
        yield c


async def test_the_roles_matrix_decides_who_creates_or_versions_an_alias(client: httpx.AsyncClient) -> None:
    name = f"fast-{uuid4().hex[:6]}"
    version = {"providerId": "prov_scripted", "modelId": "m-1", "clearedSensitivity": "internal", **PRICE}

    # An account admin (Admin of the Security team holds settings.manage) creates and re-points one, not being Owner.
    made = await client.post("/v1/models/aliases", json={"name": name, **version})
    assert made.status_code == 201, made.text
    edit = await client.post(f"/v1/models/aliases/{name}/versions", json={**version, "modelId": "m-2"})
    assert edit.status_code == 201, edit.text

    # A viewer of the Security team lacks the cell: refused as for provider connections, whatever team it names.
    viewer = {"X-Role": "viewer"}
    refused = await client.post("/v1/models/aliases", json={"name": f"{name}-v", **version}, headers=viewer)
    versioned = await client.post(f"/v1/models/aliases/{name}/versions", json=version, headers=viewer)
    assert (refused.status_code, versioned.status_code) == (403, 403), (refused.text, versioned.text)
    assert {refused.json()["error"]["code"], versioned.json()["error"]["code"]} == {"admin_only"}
    listed = await client.get(f"/v1/models/aliases/{name}/versions")
    assert [v["version"] for v in listed.json()["data"]["data"]] == [1, 2], listed.text


async def test_a_service_token_without_settings_manage_changes_no_alias(models: Models) -> None:
    # Through the real caller resolution: agents-service's token reads aliases (settings:view) and changes none.
    version = {"providerId": "prov_scripted", "modelId": "m-1", "clearedSensitivity": "internal", **PRICE}
    made = await models.client.post(
        "/v1/models/aliases", json={"name": f"svc-{uuid4().hex[:6]}", **version}, headers=SERVICE
    )
    versioned = await models.client.post("/v1/models/aliases/default/versions", json=version, headers=SERVICE)
    listed = await models.client.get("/v1/models/aliases", headers=SERVICE)
    assert (made.status_code, versioned.status_code, listed.status_code) == (403, 403, 200), (made.text, versioned.text)
    assert {made.json()["error"]["code"], versioned.json()["error"]["code"]} == {"scope_required"}


async def test_an_alias_version_without_a_known_price_is_refused(client: httpx.AsyncClient) -> None:
    # A version priced at zero lets every budget pass, so a model the catalog does not price needs both prices given.
    owner = {"X-Owner": "yes"}
    name = f"priced-{uuid4().hex[:6]}"
    version = {"providerId": "prov_scripted", "modelId": "house-model-7", "clearedSensitivity": "internal"}
    for body, code in [
        (version, "price_required"),
        ({**version, "inputPerMillion": "2"}, "price_incomplete"),
        ({**version, "inputPerMillion": "0", "outputPerMillion": "0"}, "price_required"),
    ]:
        refused = await client.post("/v1/models/aliases", json={"name": name, **body}, headers=owner)
        assert refused.status_code == 422 and refused.json()["error"]["code"] == code, refused.text
    assert (await client.get(f"/v1/models/aliases/{name}/versions")).status_code == 404
    priced = {**version, "inputPerMillion": "2", "outputPerMillion": "8"}
    assert (await client.post("/v1/models/aliases", json={"name": name, **priced}, headers=owner)).status_code == 201
    again = await client.post(f"/v1/models/aliases/{name}/versions", json=version, headers=owner)
    assert again.status_code == 422 and again.json()["error"]["code"] == "price_required", again.text
    listed = await client.get(f"/v1/models/aliases/{name}/versions")
    assert [v["version"] for v in listed.json()["data"]["data"]] == [1], listed.text


async def test_a_model_the_catalog_lists_as_free_may_be_priced_at_zero(client: httpx.AsyncClient) -> None:
    owner = {"X-Owner": "yes"}
    google = {"name": f"g-{uuid4().hex[:6]}", "type": "google"}
    made = await client.post("/v1/models/providers", json=google, headers=owner)
    assert made.status_code == 201, made.text
    version = {"providerId": made.json()["data"]["id"], "modelId": "gemma-4-31b-it", "clearedSensitivity": "internal"}
    for i, body in enumerate([version, {**version, "inputPerMillion": "0", "outputPerMillion": "0"}]):
        name = f"gemma-{i}-{uuid4().hex[:6]}"
        r = await client.post("/v1/models/aliases", json={"name": name, **body}, headers=owner)
        assert r.status_code == 201, r.text


def test_every_still_served_model_is_in_the_catalog() -> None:
    sync = importlib.util.spec_from_file_location("sync_catalog", Path(__file__).parents[1] / "scripts/sync_catalog.py")
    assert sync is not None and sync.loader is not None
    module = importlib.util.module_from_spec(sync)
    sync.loader.exec_module(module)
    catalog = Catalog.load()
    missing = [(p, m) for p, ms in module.STILL_SERVED.items() for m in ms if catalog.model(p, m) is None]
    assert missing == []


async def test_changing_an_alias_only_the_install_shares_says_it_is_shared_and_names_the_override(
    client: httpx.AsyncClient, models: Models
) -> None:
    name = f"shared-{uuid4().hex[:6]}"
    version = {"providerId": "prov_scripted", "modelId": "m-1", "clearedSensitivity": "internal", **PRICE}
    with isolation.scope(SHARED_SCOPE, None):
        conn = f"prov_{uuid4().hex[:8]}"
        await Providers(models.engine).create(
            {
                "id": conn,
                "name": f"install-{uuid4().hex[:6]}",
                "type": "scripted",
                "base_url": None,
                "key_ref": None,
                "created_at": "2026-11-28T00:00:00+00:00",
            }
        )
        made = await Aliases(models.engine).create(
            name,
            "chat",
            {
                "provider_id": conn,
                "model_id": "m-1",
                "cleared_sensitivity": "internal",
                "input_per_million": Decimal("1"),
                "output_per_million": Decimal("1"),
            },
        )
        assert made, "the install's shared alias was not written"
    refused = await client.post(f"/v1/models/aliases/{name}/versions", json=version)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "alias_shared"), refused.text
    # The override the message names: the account's own alias of the same name, which then takes versions.
    assert (await client.post("/v1/models/aliases", json={"name": name, **version})).status_code == 201
    assert (await client.post(f"/v1/models/aliases/{name}/versions", json=version)).status_code == 201
