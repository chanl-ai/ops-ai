"""A member's own sign-in on an app never decides anything for the team, through the real routes, by failure mode: a
member signs in on an app the team's admin turned off and it turns on for everyone; a member's private account becomes
the team's default account while the app has none; and, from the other side, an admin's sign-in as the team keeps
turning an off app on and making its account the default. Rig: test_app_turns_on (a system that grants every code)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from .conftest import team_credential
from .test_app_credential_edit import granting
from .test_review_decisions import person
from .test_sign_in_place import APP, TEAM, admin, signin_client
from .test_sign_in_refused import _account, _complete, _started  # pyright: ignore[reportPrivateUsage]

JAMES = "James Richardson"


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> AsyncIterator[httpx.AsyncClient]:
    async with signin_client(engine, seed, tenant, catalog_tools, upstream=granting()) as c:
        yield c


async def _card(client: httpx.AsyncClient, tenant: str) -> dict[str, Any]:
    return (await client.get(f"/v1/apps/{APP}", headers=admin(tenant))).json()["data"]["card"]


async def _left_with_no_default(client: httpx.AsyncClient, tenant: str, **sign_in: str) -> str:
    """The app on with two accounts, then its default account removed: the app is left on with no default. Returns the
    account that is left."""
    credential = await team_credential(client, admin(tenant), APP, "signin-own", "s3cret-value")
    first = await _account(client, tenant, credentialId=credential, **sign_in)
    second = await client.post(
        f"/v1/apps/{APP}/accounts",
        json={"name": "Signin desk · second account", "credentialId": credential, **sign_in},
        headers=admin(tenant),
    )
    assert second.status_code == 201, second.text
    gone = await client.delete(f"/v1/apps/{APP}/accounts/{first}", headers=admin(tenant))
    assert gone.status_code in (200, 204), gone.text
    return str(second.json()["data"]["id"])


async def _turn_off(client: httpx.AsyncClient, tenant: str) -> None:
    off = await client.put(f"/v1/apps/{APP}/team", json={"enabled": False}, headers=admin(tenant))
    assert off.status_code == 200, off.text
    card = await _card(client, tenant)
    assert not card["plugin"]["teamOn"] and card["connectionId"] is None, card


async def test_a_members_own_sign_in_leaves_an_app_the_team_turned_off_off_with_no_default(
    client: httpx.AsyncClient, tenant: str
) -> None:
    account = await _left_with_no_default(client, tenant, signIn="person")
    await _turn_off(client, tenant)

    james = person(tenant, JAMES, {TEAM: "builder"})
    state = await _started(client, james, account, own=True)
    done = await _complete(client, james, account, state=state, code="the-code")
    assert done.status_code == 200, done.text
    card = await _card(client, tenant)
    assert not card["plugin"]["teamOn"], "a member's own sign-in turned the app on for the whole team"
    assert card["connectionId"] is None, f"a member's own sign-in became the team's default account {account}"


async def test_a_members_private_account_does_not_become_the_teams_default_account(
    client: httpx.AsyncClient, tenant: str
) -> None:
    account = await _left_with_no_default(client, tenant, signIn="person")
    before = await _card(client, tenant)
    assert before["plugin"]["teamOn"] and before["connectionId"] is None, before

    james = person(tenant, JAMES, {TEAM: "builder"})
    started = await client.post(f"/v1/me/accounts/{account}/another", headers=james)
    assert started.status_code == 200, started.text
    state = parse_qs(urlsplit(str(started.json()["data"]["authorizeUrl"])).query)["state"][0]
    done = await _complete(client, james, account, state=state, code="the-code")
    assert done.status_code == 200, done.text
    private = done.json()["data"]["accountId"]
    assert private != account, "the sign-in was meant to land on the member's own new account"
    card = await _card(client, tenant)
    assert card["connectionId"] is None, f"a member's private account {private} became the team's default account"


async def test_an_admins_sign_in_as_the_team_still_turns_an_off_app_on_and_sets_the_default(
    client: httpx.AsyncClient, tenant: str
) -> None:
    account = await _left_with_no_default(client, tenant)
    await _turn_off(client, tenant)

    state = await _started(client, admin(tenant), account)
    done = await _complete(client, admin(tenant), account, state=state, code="the-code")
    assert done.status_code == 200, done.text
    card = await _card(client, tenant)
    assert card["plugin"]["teamOn"] and card["connectionId"] == account, card
