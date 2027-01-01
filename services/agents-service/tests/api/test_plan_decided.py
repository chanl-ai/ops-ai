"""An agent's plan that waits for its review where the tools service is attached, by failure mode: approving it asks
that service for a pass it does not give, so the plan never starts; the list or the review asks it about the plan,
which it does not know; the step a rejected plan holds runs; somebody who may not decide the plan does, or by
the approvals route; and a tool that is named like the plan goes out without its approval."""

from __future__ import annotations

import pytest

from ops_agent_kernel.contract import DECLINED
from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names, trailing_tool_results
from ops_agents.activities.catalog import SpecLoop
from ops_agents.api import hitl_facade
from ops_service_kit.http import Json
from tests import conftest
from tests.api.test_action_roles import REVIEWER
from tests.api.test_handed_on_kind import Office, office  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_team_default_agent import say
from tests.api.test_whom_a_tool_call_acts_for import AGENT
from tests.conftest import SCRIPTED_PLAN
from tests.engine.test_lifecycle_rights import ADMIN, VIEWER


def _plans_then_reads(messages: list[Json], offered: list[Json]) -> Answer:
    if any("Maria Lopez" in r or r.startswith(DECLINED) for r in trailing_tool_results(messages)):
        return "Done."
    if "plan" in tool_names(offered):
        return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN)])
    return Reply(tool_calls=[ToolCall("lookup_customer", {"query": "C-1042"})])


@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_a_plan_is_decided_without_asking_the_tools_service(
    office: Office,  # noqa: F811
    decision: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conftest, "scripted", _plans_then_reads)
    async with office.open() as (app, c):
        agents = app.state.runtime.catalog.agents
        at = next(i for i, a in enumerate(agents) if a.id == AGENT)
        loop = SpecLoop.model_validate({"kind": "plan_execute", "reviewPlan": True})
        agents[at] = agents[at].model_copy(update={"loop": loop})
        made = await c.post("/v1/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=ADMIN)
        thread = str(made.json()["data"]["id"])
        await say(c, thread, "Check the customer.", ADMIN)
        office.tools.policies.clear()
        listed = (await c.get("/reviews", params={"view": "open"}, headers=REVIEWER)).json()["data"]["data"]
        assert [r["id"] for r in listed] == [thread], listed
        assert (await c.get(f"/reviews/{thread}", headers=REVIEWER)).json()["data"]["status"] == "pending"
        body = {"decision": decision, "reason": "Go on."}
        # Who may decide a plan is who may decide a change, by both routes.
        for path, sent in ((f"/reviews/{thread}/decision", body), (f"/v1/threads/{thread}/approvals", {})):
            refused = await c.post(path, json=sent, headers=VIEWER)
            assert refused.status_code == 403, f"{path}: {refused.text}"
        early = await c.post(f"/v1/threads/{thread}/approvals", json={}, headers=REVIEWER)
        assert early.status_code == 409 and early.json()["error"]["code"] == "nothing_to_approve", early.text
        for _ in range(2):
            decided = await c.post(f"/reviews/{thread}/decision", json=body, headers=REVIEWER)
            assert decided.status_code == 200 and decided.json()["data"]["status"] == decision, decided.text
        assert office.tools.what() == (["lookup_customer"] if decision == "approved" else []), office.tools.seen
        assert "plan" not in office.tools.policies, "the tools service holds no plan"
    # A team's own tool of that name is a change like any other.
    assert hitl_facade.sent_by_tools({"server": "mod_bank", "call": {"tool": "plan"}})
