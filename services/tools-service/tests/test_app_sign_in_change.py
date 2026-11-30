"""Saving an app's turn-on again with another sign-in changes how its account signs in, by failure mode: the save was
answered 200 and the account kept its old sign-in, so each person was never asked to connect their own."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from .conftest import team_credential
from .test_app_credential_edit import granting
from .test_sign_in_place import APP, admin, signin_client
from .test_sign_in_refused import _account  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> AsyncIterator[httpx.AsyncClient]:
    async with signin_client(engine, seed, tenant, catalog_tools, upstream=granting()) as c:
        yield c


async def _sign_in(client: httpx.AsyncClient, tenant: str, account: str) -> str:
    page = (await client.get(f"/v1/apps/{APP}", headers=admin(tenant))).json()["data"]
    return next(a["signIn"] for a in page["accounts"] if a["id"] == account and a["kind"] == "team")


async def test_a_second_turn_on_with_each_person_signing_in_changes_the_account(
    client: httpx.AsyncClient, tenant: str
) -> None:
    credential = await team_credential(client, admin(tenant), APP, "signin-own", "s3cret-value")
    account = await _account(client, tenant, credentialId=credential)
    assert await _sign_in(client, tenant, account) == "team"
    again = await client.put(
        f"/v1/apps/{APP}/team",
        json={"enabled": True, "credentialId": credential, "signIn": "person"},
        headers=admin(tenant),
    )
    assert again.status_code == 200, again.text
    assert await _sign_in(client, tenant, account) == "person"
    refused = await client.put(
        f"/v1/apps/{APP}/team", json={"enabled": True, "signIn": "either"}, headers=admin(tenant)
    )
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "sign_in_not_offered", refused.text
