"""A tool call runs for one team, by failure mode: a service token that names no team reaches a team's module, because
the gateway lists every team's modules when the token names none. The refusal is 403 `team_required`, before the
module's system is asked anything."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from .conftest import service_headers
from .test_calls import Gateway, gateway

__all__ = ["gateway"]  # the fixture, used by name

# The team of the bank module the gateway rig registers (test_calls.bank_module).
MODULE_TEAM = "team_platform"


def read_of_the_modules_system(g: Gateway, step: str) -> dict[str, Any]:
    return {
        "tool": g.tool("get_account"),
        "input": {"accountId": "CHQ-2219"},
        "key": step,
        "runContext": {"thread": g.thread, "step": step, "act": "agent:dispute_triage"},
    }


async def call_as(g: Gateway, team: str | None, step: str) -> httpx.Response:
    headers = service_headers(g.tenant, team=team)
    return await g.client.post("/v1/calls", json=read_of_the_modules_system(g, step), headers=headers)


# Strict: it passes, and so fails the run, the moment a call with no team is refused; the marker goes with that change.
@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="a call naming no team still reaches every team's modules"
)
async def test_a_call_naming_no_team_is_refused_before_it_reaches_a_teams_module(gateway: Gateway) -> None:
    refused = await call_as(gateway, None, "s1")
    error: dict[str, Any] = refused.json().get("error") or {}
    assert (refused.status_code, error.get("code")) == (403, "team_required"), refused.text
    assert not gateway.received, "the module's system received a call that named no team"
    named = await call_as(gateway, MODULE_TEAM, "s2")
    assert named.status_code == 200, f"the module's own team is refused too: {named.text}"
