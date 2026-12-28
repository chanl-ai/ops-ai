"""A team granted another team's tool still gets the tool's test answer in a test run: the refusal naming the account is
given only where the call would leave for the system."""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.store.modules import ModuleStore

from .conftest import service_headers
from .test_apply_tool_access import apply_access
from .test_calls import MODULE, Gateway, gateway  # noqa: F401  # pyright: ignore[reportUnusedImport]
from .test_mocks import _mock  # pyright: ignore[reportPrivateUsage]
from .test_module_roles import ACCESS, MODULES


async def test_a_granted_teams_test_run_gets_the_tools_test_answer(
    gateway: Gateway,  # noqa: F811
    engine: AsyncEngine,
) -> None:
    g = gateway
    sample = {"name": "Sample", "default": True, "body": {"accountId": "CHQ-0001", "balance": 10}}
    assert (await _mock(g, sample)).status_code == 201
    asked = {**ACCESS, "operations": [g.tool("get_account")], "workflowId": "wf_dispute"}
    r = await g.client.post(f"{MODULES}/{MODULE}/approvals", json=asked)
    assert r.status_code == 201, r.text
    assert (await apply_access(g.client, g.tenant, {"id": r.json()["data"]["id"], "moduleId": MODULE})).is_success
    m = await ModuleStore(engine).get_any(g.tenant, MODULE)
    assert m is not None
    [team] = {a["workflow_team_id"] for a in m["approvals"] if a["workflow_id"] == "wf_dispute"}
    assert team != m["team_id"]
    step = f"wfrun_{uuid4().hex[:12]}:read:1:1"
    body = {
        "tool": g.tool("get_account"),
        "input": {"accountId": "A"},
        "key": step,
        "runContext": {"thread": step, "step": step, "act": "workflow:wf_dispute", "environment": "test"},
    }
    res = await g.client.post("/v1/calls", json=body, headers=service_headers(g.tenant, team=team))
    out = res.json()["data"]
    assert out["ok"] and out["output"]["accountId"] == "CHQ-0001", out
    assert not g.received
