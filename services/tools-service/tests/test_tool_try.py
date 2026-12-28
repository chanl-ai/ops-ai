"""Trying one tool from a skill path or a workflow step (`POST /v1/tool-modules/tries`), by failure mode: a write
is sent without the person's confirm; a confirmed write on the app's test account is sent twice; a read does not run
for real."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.settings import Settings

from .conftest import no_keys
from .test_calls import Gateway, gateway, serve_gateway  # noqa: F401  # pyright: ignore[reportUnusedImport]
from .test_test_run_writes import HOLD, _on_accounts, approver  # pyright: ignore[reportPrivateUsage]
from .test_write_approval_gateway import TeamAsksReviewer

TRY = "/v1/tool-modules/tries"


async def _team_saved_nothing(self: Any, tenant_id: str, team_id: str | None) -> tuple[Any, dict[str, Any]]:
    return {}, {}


@pytest.fixture(autouse=True)
def the_test_run_rule_asks_the_person(monkeypatch: pytest.MonkeyPatch) -> None:
    """The team saved no approval answer, so a test run's write asks the person who tried it, and their confirm is the
    whole approval."""
    monkeypatch.setattr(TeamAsksReviewer, "levels", _team_saved_nothing)


async def _try(g: Gateway, base: str, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
    r = await g.client.post(TRY, json={"tool": g.tool(base), "input": values, **extra}, headers=approver(g))
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _calls(g: Gateway, base: str) -> list[dict[str, Any]]:
    r = await g.client.get("/v1/executions", params={"tool": g.tool(base)}, headers=approver(g))
    return r.json()["data"]["data"]


async def test_a_write_is_only_planned_until_the_person_confirms(gateway: Gateway) -> None:  # noqa: F811
    planned = await _try(gateway, "place_hold", HOLD)
    assert planned["kind"] == "planned", planned
    assert planned["plan"]["request"]["method"] == "POST", planned["plan"]
    assert planned["plan"]["request"]["url"].endswith("/holds"), planned["plan"]
    assert planned["plan"]["input"] == HOLD
    assert gateway.received == [], "the plan sent the write"
    assert await _calls(gateway, "place_hold") == [], "a plan was logged as a call"


async def test_a_confirmed_write_on_the_test_account_is_sent_once(gateway: Gateway, engine: AsyncEngine) -> None:  # noqa: F811
    await _on_accounts(gateway, engine, test_account=True)
    planned = await _try(gateway, "place_hold", HOLD)
    assert (planned["kind"], planned["live"]) == ("planned", False), planned
    changed = await gateway.client.post(
        TRY,
        json={"tool": gateway.tool("place_hold"), "input": {**HOLD, "hours": 48}, "planId": planned["planId"]},
        headers=approver(gateway),
    )
    assert changed.status_code == 409, "values edited after the plan were sent under its confirm"
    sent = await _try(gateway, "place_hold", HOLD, planId=planned["planId"])
    assert (sent["kind"], sent["ok"]) == ("sent", True), sent
    again = await _try(gateway, "place_hold", HOLD, planId=planned["planId"])
    assert again.get("replayOf") == sent["callId"], again
    assert len([r for r in gateway.received if r["path"] == "/v1/holds"]) == 1, gateway.received


async def test_a_read_runs_for_real(gateway: Gateway) -> None:  # noqa: F811
    ran = await _try(gateway, "get_account", {"accountId": "A"})
    assert (ran["kind"], ran["ok"]) == ("ran", True), ran
    assert [x["path"] for x in gateway.received] == ["/v1/accounts/A"]


TEAM_KEY = {"X-API-Key": "ok_maker.k1", "X-Team-Id": "team_platform"}


async def test_an_api_key_tries_no_tool(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> None:
    """A key reads as its maker and holds Tools run for the calling path: the try, whose confirm is a person's yes,
    is not that path."""

    async def made_by_an_admin(key: str) -> dict[str, Any] | None:
        who = {"sub": "usr_maker", "email": "maker@bank.test", "name": "maker"}
        team = {"tenantId": tenant, "teamId": "team_platform", "teamIds": ["team_platform"]}
        key_of = {"scopes": ["read", "write"], "authMethod": "api_key", "apiKey": {"id": "key_maker"}}
        return {**who, **team, **key_of} if key == TEAM_KEY["X-API-Key"] else None

    settings = Settings()
    services = ServiceAuth(
        audience="tools", verifiers=service_verifiers(settings, "tools"), scopes=settings.service_scopes
    )
    auth = Auth(Identity(audience="tools", jwks=no_keys, introspect=made_by_an_admin, key_cache_s=0), services)
    async with serve_gateway(engine, seed, tenant, catalog_tools, auth=auth) as g:
        for tool, values in (("get_account", {"accountId": "A"}), ("place_hold", HOLD)):
            r = await g.client.post(TRY, json={"tool": g.tool(tool), "input": values}, headers=TEAM_KEY)
            assert r.status_code == 403, f"a key tried {tool}: {r.text}"
        assert g.received == [], "a key's try reached the system"
