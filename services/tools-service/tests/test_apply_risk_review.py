"""An AI Risk review's decision handed back through the gateway, by failure mode: a team's own workflow, or a call with
no approval, handing a decision to AI Risk; the decision recorded under nobody or under the run's requester instead of
the person who decided; the project, assessment or review id lost on the way; and AI Risk's refusal (the decider lacks
the AI Risk permission, or the asker may not decide) lost or retried as if it were a failure of the service. AI Risk
(platform-service) is faked at the HTTP edge; the gateway, its token check and its call log are real.

Pinned here, because the plan does not fix them: the tool `apply_risk_review`, run by the system workflow
`risk_review`, with arguments `reviewId`, `projectId`, `assessmentId`, `decision` and `reason`; the call to
`POST /v1/risk/reviews/{reviewId}/decision` with the body `{projectId, assessmentId, decision, decider, reason}`; and
the gateway's `runner.platform` client (set by the test app builder in conftest, as `__main__` wires its own)."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import input_hash
from ops_policy.approval import Binding
from ops_policy.approval import mint_approval as mint
from ops_service_kit.settings import Settings

from .conftest import REVIEW_KEY, service_headers
from .service_clients import fake_service
from .test_calls import serve_gateway

TOOL = "apply_risk_review"
WORKFLOW = "risk_review"
REVIEW = {"reviewId": "rr_9a3f1c2d4e5b", "projectId": "rp_1a2b3c4d5e6f", "assessmentId": "as_6f5e4d3c2b1a"}


class AiRisk:
    """AI Risk's decision route: records each call and answers with `reply`."""

    def __init__(self, status: int = 200, data: dict[str, Any] | None = None) -> None:
        self.calls: list[httpx.Request] = []
        self.status, self.data = status, data or {"outcome": "applied", "status": "approved"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = "data" if self.status < 400 else "error"
        return httpx.Response(self.status, json={"success": self.status < 400, key: self.data})


def platform(risk: AiRisk) -> Any:
    return fake_service(risk, "platform", Settings().service_scopes.get("tools", []))


async def hand_back(
    client: httpx.AsyncClient,
    tenant: str,
    *,
    decision: str = "approved",
    reason: str | None = None,
    workflow: str = WORKFLOW,
    system: bool = True,
    token: bool = True,
    approvers: list[str] | None = None,
) -> httpx.Response:
    """The call the system workflow's last step sends, with the token the decision in the Reviews queue mints for it."""
    args: dict[str, Any] = {**REVIEW, "decision": decision}
    if reason:
        args["reason"] = reason
    thread = f"wfrun_{uuid4().hex[:12]}"
    step = f"{thread}:apply:1:1"
    people = approvers or ["m.okafor@bank.example"]
    binding = Binding(thread, step, TOOL, input_hash(args), people, workflow=workflow, system=system)
    body = {
        "tool": TOOL,
        "input": args,
        "key": step,
        "runContext": {"thread": thread, "step": step, "act": f"workflow:{workflow}"},
        "approvalToken": mint(binding, REVIEW_KEY, ttl_s=300) if token else None,
    }
    team_token = mint_service_token(
        dev_service_signer(),
        service="agents",
        audience="tools",
        tenant_id=tenant,
        team_id="team_risk",
        scopes=[],
        ttl_s=TEST_TOKEN_TTL_S,
    )
    headers = {**service_headers(tenant), "Authorization": f"Bearer {team_token}"}
    return await client.post("/v1/calls", json=body, headers=headers)


async def test_only_the_system_workflow_hands_a_decision_back_and_it_names_the_person_who_decided(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> None:
    risk = AiRisk()
    async with serve_gateway(engine, seed, tenant, catalog_tools, platform=platform(risk)) as g:
        own = await hand_back(g.client, tenant, workflow="team_reviews", system=False)
        bare = await hand_back(g.client, tenant, token=False)
        assert (own.status_code, own.json()["error"]["code"]) == (403, "system_workflow_only"), own.text
        assert bare.status_code == 403, bare.text
        assert risk.calls == []
        who = ["j.lee@bank.example"]
        done = await hand_back(g.client, tenant, decision="rejected", reason="Vendor terms not signed", approvers=who)
        assert done.status_code == 200 and done.json()["data"]["ok"], done.text
        [call] = risk.calls
        assert (call.method, call.url.path) == ("POST", f"/v1/risk/reviews/{REVIEW['reviewId']}/decision")
        assert call.headers["authorization"].startswith("Bearer "), "AI Risk is called with a service token"
        assert json.loads(call.content) == {
            "projectId": REVIEW["projectId"],
            "assessmentId": REVIEW["assessmentId"],
            "decision": "rejected",
            "decider": "j.lee@bank.example",
            "reason": "Vendor terms not signed",
        }


async def test_ai_risks_refusal_comes_back_as_the_calls_answer_and_is_not_applied_again(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> None:
    risk = AiRisk(403, {"code": "decider_lacks_risk", "message": "The decider does not hold AI Risk."})
    async with serve_gateway(engine, seed, tenant, catalog_tools, platform=platform(risk)) as g:
        refused = await hand_back(g.client, tenant)
        assert refused.status_code == 200 and not refused.json()["data"]["ok"], refused.text
        assert refused.json()["data"]["output"]["code"] == "decider_lacks_risk", refused.text
        assert len(risk.calls) == 1, "a refusal is answered once; only an AI Risk that did not answer is tried again"


class Silent(AiRisk):
    """An AI Risk nothing reaches: each call fails at the connection."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        raise httpx.ConnectError("connection refused", request=request)


# The real waits between the tries are not replaced: the number of tries is what is under test, and the retry waits
# (RISK_RETRY_WAITS_S) set it.
@pytest.mark.parametrize(
    "risk",
    [AiRisk(503, {"code": "unavailable", "message": "AI Risk is restarting."}), Silent()],
    ids=["answers 503", "no connection"],
)
async def test_an_ai_risk_that_never_answers_is_tried_three_times_and_the_decision_is_not_recorded(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], risk: AiRisk
) -> None:
    async with serve_gateway(engine, seed, tenant, catalog_tools, platform=platform(risk)) as g:
        done = await hand_back(g.client, tenant)
        assert done.status_code == 200 and not done.json()["data"]["ok"], done.text
        assert done.json()["data"]["output"]["code"] == "not_recorded", done.text
        assert len(risk.calls) == 3, "tried once, then again after each wait, before the decision is given back"
