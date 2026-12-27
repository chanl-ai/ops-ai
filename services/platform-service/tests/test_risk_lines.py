"""A team's business lines through the risk routes, by failure mode: Settings and the routes disagreeing on the list; a
second add of the same line (any case) making a duplicate; one team's line showing in another; and a person without
team.manage adding one."""

from __future__ import annotations

import pytest

from .conftest import SignInRig
from .test_risk import member_of_own_team

LINES = "/v1/risk/business-lines"


@pytest.fixture
def risk_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "sample")


async def test_a_line_added_here_is_the_one_settings_keeps_and_is_kept_once(risk_on: None, signin: SignInRig) -> None:
    saved = await signin.public.put(
        "/v1/policies/riskBusinessLines", json={"value": ["Retail lending"]}, headers=signin.admin
    )
    assert saved.status_code == 200, saved.text
    listed = await signin.public.get(LINES, headers=signin.admin)
    assert (listed.status_code, listed.json()["data"]) == (200, {"data": ["Retail lending"]}), listed.text

    added = await signin.public.post(LINES, json={"name": "  Wealth   advisory "}, headers=signin.admin)
    assert (added.status_code, added.json()["data"]["data"]) == (201, ["Retail lending", "Wealth advisory"]), added.text
    again = await signin.public.post(LINES, json={"name": "wealth advisory"}, headers=signin.admin)
    assert (again.status_code, again.json()["data"]["data"]) == (200, ["Retail lending", "Wealth advisory"]), again.text

    policies = (await signin.public.get("/v1/policies", headers=signin.admin)).json()["data"]
    held = next(p["value"] for p in policies if p["key"] == "riskBusinessLines")
    assert held[signin.security_team] == ["Retail lending", "Wealth advisory"]
    # The other team's list is its own.
    ops = {**signin.admin, "X-Team-Id": signin.ops_team}
    assert (await signin.public.get(LINES, headers=ops)).json()["data"]["data"] == []


async def test_a_member_cannot_add_a_line(risk_on: None, signin: SignInRig) -> None:
    token = await member_of_own_team(signin, f"risk-lines@{signin.zone}", "viewer")
    refused = await signin.public.post(LINES, json={"name": "Cards"}, headers=token)
    assert refused.status_code == 403, refused.text
