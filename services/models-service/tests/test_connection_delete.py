"""Deleting a model connection (DELETE /v1/models/providers/{id}), by failure mode: someone who does not hold
settings.manage deletes one; an account deletes another account's, or an account admin the install's shared one; a
connection an alias is served from is deleted and chat breaks; retired alias versions stay behind and hold the
connection with a foreign key; its saved key outlives its last connection, or is removed while another connection signs
in with it; and the service's own database role has no right to delete the row."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import current_principal, current_tenant_caller
from ops_models.app import create_models_app
from ops_models.store import Providers
from ops_service_kit.ids import now_iso
from ops_service_kit.tenancy import SHARED_SCOPE
from ops_store import isolation

from .conftest import PRICE, Models, as_account
from .test_provider_keys import people

OWNER = {"X-Owner": "yes"}
INSTALL = {"scope": "install"}


@dataclass
class Account:
    tenant: str
    client: httpx.AsyncClient
    engine: AsyncEngine

    async def connect(self, key_ref: str | None = None, secret: str | None = None) -> str:
        body: dict[str, object] = {"name": f"harbor-{uuid4().hex[:8]}", "type": "openai"}
        if key_ref:
            body["keyRef"] = key_ref
        if secret:
            body["secrets"] = {"apiKey": secret}
        made = await self.client.post("/v1/models/providers", json=body)
        assert made.status_code == 201, made.text
        return str(made.json()["data"]["id"])

    async def alias(self, connection: str) -> str:
        name = f"harbor-chat-{uuid4().hex[:8]}"
        body = {"name": name, "providerId": connection, "modelId": "gpt-4.1-mini", "clearedSensitivity": "internal"}
        assert (await self.client.post("/v1/models/aliases", json={**body, **PRICE})).status_code == 201
        return name

    async def repoint(self, alias: str, connection: str) -> None:
        body = {"providerId": connection, "modelId": "gpt-4.1-mini", "clearedSensitivity": "internal", **PRICE}
        assert (await self.client.post(f"/v1/models/aliases/{alias}/versions", json=body)).status_code == 201

    async def connections(self) -> list[str]:
        listed = await self.client.get("/v1/models/providers", params={"pageSize": 100})
        return [c["id"] for c in listed.json()["data"]["data"]]

    async def versions(self, alias: str) -> list[int]:
        listed = await self.client.get(f"/v1/models/aliases/{alias}/versions")
        return [v["version"] for v in listed.json()["data"]["data"]]

    async def keys(self) -> list[str]:
        listed = await self.client.get("/v1/provider-keys", params={"pageSize": 100})
        return [k["name"] for k in listed.json()["data"]["data"]]


@pytest.fixture
async def accounts(models: Models) -> AsyncIterator[tuple[Account, Account]]:
    made: list[Account] = []
    for _ in range(2):
        tenant = f"t_{uuid4().hex[:8]}"
        app = create_models_app(models.engine)
        # The account's admin, who is not its Owner: settings.manage deletes its own connections.
        app.dependency_overrides[current_principal] = people(tenant)
        app.dependency_overrides[current_tenant_caller] = people(tenant)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://models")
        made.append(Account(tenant, client, models.engine))
    try:
        yield made[0], made[1]
    finally:
        for a in made:
            await a.client.aclose()


async def test_an_account_admin_deletes_its_own_connection_and_a_viewer_or_builder_cannot(
    accounts: tuple[Account, Account],
) -> None:
    a, _ = accounts
    connection = await a.connect()
    for role in ("viewer", "builder"):
        refused = await a.client.delete(f"/v1/models/providers/{connection}", headers={"X-Role": role})
        assert refused.status_code == 403, f"{role}: {refused.status_code} {refused.text}"
        assert connection in await a.connections(), f"{role} deleted the connection"
    deleted = await a.client.delete(f"/v1/models/providers/{connection}")
    assert deleted.status_code == 204, deleted.text
    assert connection not in await a.connections()


async def test_another_accounts_connection_is_not_found_and_stays(accounts: tuple[Account, Account]) -> None:
    a, b = accounts
    connection = await a.connect()
    refused = await b.client.delete(f"/v1/models/providers/{connection}")
    assert refused.status_code == 404, refused.text
    assert connection in await a.connections(), "another account deleted the connection"


async def test_the_shared_connection_is_deleted_only_by_a_holder_of_the_install_right(
    accounts: tuple[Account, Account],
) -> None:
    a, _ = accounts
    shared = f"prov_shared_{uuid4().hex[:8]}"
    providers = Providers(a.engine)
    with isolation.scope(SHARED_SCOPE, None):
        row = {"id": shared, "name": f"install-{shared}", "type": "scripted", "base_url": None, "key_ref": None}
        assert await providers.create({**row, "created_at": now_iso()})  # type: ignore[typeddict-item]

    async def held() -> bool:
        with isolation.scope(SHARED_SCOPE, None):
            return await providers.get(shared) is not None

    for who, headers in {"admin": {}, "viewer": {"X-Role": "viewer"}, "builder": {"X-Role": "builder"}}.items():
        refused = await a.client.delete(f"/v1/models/providers/{shared}", params=INSTALL, headers=headers)
        assert refused.status_code == 403, f"{who}: {refused.status_code} {refused.text}"
        assert await held(), f"{who} deleted the shared connection"
    deleted = await a.client.delete(f"/v1/models/providers/{shared}", params=INSTALL, headers=OWNER)
    assert deleted.status_code == 204, deleted.text
    assert not await held()


async def test_an_owner_without_the_install_right_cannot_delete_the_shared_connection(
    accounts: tuple[Account, Account],
) -> None:
    """Owner alone does not carry install.manage (the built-in grid leaves it out); only the install account's Owner,
    whose stored grid has it, deletes the install's shared connection."""
    a, _ = accounts
    shared = f"prov_shared_{uuid4().hex[:8]}"
    providers = Providers(a.engine)
    with isolation.scope(SHARED_SCOPE, None):
        row = {"id": shared, "name": f"install-{shared}", "type": "scripted", "base_url": None, "key_ref": None}
        assert await providers.create({**row, "created_at": now_iso()})  # type: ignore[typeddict-item]
    app = create_models_app(a.engine)
    app.dependency_overrides[current_principal] = people(a.tenant, owner=True)
    app.dependency_overrides[current_tenant_caller] = people(a.tenant, owner=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://models") as owner:
        refused = await owner.delete(f"/v1/models/providers/{shared}", params=INSTALL)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "install_only", refused.text
    with isolation.scope(SHARED_SCOPE, None):
        assert await providers.get(shared) is not None, "an Owner without install.manage deleted the shared connection"


async def test_a_connection_an_alias_is_served_from_is_refused_naming_the_aliases(
    accounts: tuple[Account, Account],
) -> None:
    a, _ = accounts
    used, other = await a.connect(), await a.connect()
    serving = [await a.alias(used), await a.alias(used)]
    elsewhere = await a.alias(other)
    refused = await a.client.delete(f"/v1/models/providers/{used}")
    assert refused.status_code == 409, refused.text
    error = refused.json()["error"]
    assert error["code"] == "connection_in_use", error
    assert all(name in error["message"] for name in serving), error["message"]
    assert elsewhere not in error["message"], error["message"]
    assert used in await a.connections(), "the connection was deleted while aliases are served from it"
    assert [await a.versions(n) for n in serving] == [[1], [1]]


async def test_retired_alias_versions_on_the_connection_go_with_it(accounts: tuple[Account, Account]) -> None:
    a, _ = accounts
    old, new = await a.connect(), await a.connect()
    alias = await a.alias(old)
    await a.repoint(alias, new)
    assert await a.versions(alias) == [1, 2]
    deleted = await a.client.delete(f"/v1/models/providers/{old}")
    assert deleted.status_code == 204, deleted.text
    assert await a.versions(alias) == [2], "the retired version was left holding the deleted connection"
    assert new in await a.connections()


async def test_the_saved_key_goes_with_its_last_connection_and_not_before(accounts: tuple[Account, Account]) -> None:
    a, _ = accounts
    key = f"HARBOR_{uuid4().hex[:8]}"
    first = await a.connect(key, secret="sk-harbor")
    second = await a.connect(key)
    assert key in await a.keys()
    assert (await a.client.delete(f"/v1/models/providers/{first}")).status_code == 204
    assert key in await a.keys(), "the key was removed while another connection signs in with it"
    assert (await a.client.delete(f"/v1/models/providers/{second}")).status_code == 204
    assert key not in await a.keys(), "the key stays stored after its last connection is gone"


async def test_the_services_database_role_may_delete_a_connection_row(models: Models) -> None:
    tenant = f"t_{uuid4().hex[:8]}"
    pid = f"prov_{uuid4().hex[:8]}"
    with isolation.scope(tenant, None):
        row = {"id": pid, "name": f"harbor-{pid}", "type": "scripted", "base_url": None, "key_ref": None}
        assert await Providers(models.engine).create({**row, "created_at": now_iso()})  # type: ignore[typeddict-item]
    async with as_account(models.engine, tenant) as c:
        gone = await c.execute(sa.text("DELETE FROM provider_connections WHERE id = :pid"), {"pid": pid})
        assert gone.rowcount == 1


ROUNDS = 25


async def test_an_alias_bound_while_its_connection_is_deleted_is_refused_or_blocks_the_delete(
    accounts: tuple[Account, Account],
) -> None:
    """The bind and the delete race for the connection: the one that loses answers 409 or 404, never a 500, and no
    alias is left bound to a connection that is gone."""
    a, _ = accounts
    for n in range(ROUNDS):
        victim, base = await a.connect(), await a.connect()
        alias = await a.alias(base)
        body = {"providerId": victim, "modelId": "gpt-4.1-mini", "clearedSensitivity": "internal", **PRICE}
        bound, deleted = await asyncio.gather(
            a.client.post(f"/v1/models/aliases/{alias}/versions", json=body),
            a.client.delete(f"/v1/models/providers/{victim}"),
        )
        assert bound.status_code < 500 and deleted.status_code < 500, (n, bound.text, deleted.text)
        held = await a.connections()
        assert (victim in held) == (deleted.status_code != 204), (n, deleted.status_code, bound.status_code)
        listed = await a.client.get(f"/v1/models/aliases/{alias}/versions")
        bound_to = {v["providerId"] for v in listed.json()["data"]["data"]}
        assert bound_to <= set(held), f"round {n}: the alias is bound to a deleted connection: {bound_to - set(held)}"


async def test_two_deletes_of_connections_sharing_a_key_leave_no_key_behind(accounts: tuple[Account, Account]) -> None:
    a, _ = accounts
    for n in range(ROUNDS):
        key = f"HARBOR_{uuid4().hex[:8]}"
        first, second = await a.connect(key, secret="sk-harbor"), await a.connect(key)
        both = await asyncio.gather(
            a.client.delete(f"/v1/models/providers/{first}"), a.client.delete(f"/v1/models/providers/{second}")
        )
        assert [r.status_code for r in both] == [204, 204], (n, [r.text for r in both])
        assert key not in await a.keys(), f"round {n}: the key stays stored after its last connection is gone"
