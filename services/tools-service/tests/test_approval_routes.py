"""The gateway decides a call before it is made and is the one minter of approval tokens, by failure mode: a decision
sends the write or logs it, a minted token runs a write twice, the person who asked approves their own write while the
two-person rule is on, a step that already sent its write gets a token for another one, a service other than agents
decides or mints, a token names an approver no review recorded, a mint that names no asker skips the own-request
rule, and a policy engine that is away reads as a refusal. Rig: test_calls' gateway and fake bank, where the team asks
a reviewer before a write."""

from __future__ import annotations

import importlib.util
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from ops_identity import Principal, ServiceClient, dev_service_signer
from ops_policy.approval import Binding, mint_approval
from ops_service_kit.errors import ServiceUnavailable
from ops_service_kit.ids import input_hash
from ops_tools.approvals import AgentsReviewApprovals, RecordedReview
from ops_tools.opa import OpaClient

from .conftest import RECORDED_REVIEW, REVIEW_KEY, EveryoneDecides, service_headers
from .test_asker_token_recheck import ASKER, acting_for_asker
from .test_calls import BANK_TEAM, Gateway, gateway

__all__ = ["gateway"]  # the fixture, used by name

ARGS = {"accountId": "CHQ-2219", "hours": 24}
REVIEWER = "m.okafor@bank.test"
# What agents-service claims on its calls to these two routes.
APPROVE = ["tools:view", "tools:approve"]


def call_body(g: Gateway, args: dict[str, Any], step: str, token: str | None = None) -> dict[str, Any]:
    return {
        "tool": g.tool("place_hold"),
        "input": args,
        "key": step,
        "runContext": {"thread": g.thread, "step": step, "act": "agent:dispute_triage"},
        "approvalToken": token,
    }


async def approve(g: Gateway, args: dict[str, Any], step: str, approvers: list[str]) -> Any:
    body = {
        "binding": {"threadId": g.thread, "step": step, "tool": g.tool("place_hold"), "inputHash": input_hash(args)},
        "input": args,
        "approvers": approvers,
    }
    return await g.client.post("/v1/approvals", json=body, headers=acting_for_asker(g.tenant, scopes=APPROVE))


async def test_decide_says_a_write_waits_for_a_person_and_sends_nothing(gateway: Gateway) -> None:
    r = await gateway.client.post(
        "/v1/calls/decide",
        json=call_body(gateway, ARGS, "s1"),
        headers=service_headers(gateway.tenant, scopes=APPROVE, team=BANK_TEAM),
    )
    assert r.status_code == 200, r.text
    got = r.json()["data"]
    assert (got["verdict"], got["inputHash"], got["approversNeeded"]) == ("needs_review", input_hash(ARGS), 1), got
    assert not gateway.received, "a decision never reaches the system"
    logged = await gateway.client.get("/v1/executions", params={"tool": gateway.tool("place_hold")})
    assert logged.json()["data"]["data"] == [], "a decision writes no call row"


async def test_a_call_nobody_could_decide_is_not_answered_as_refused(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def away(self: OpaClient, query: Any) -> Any:
        raise httpx.ReadTimeout("the policy engine is away")

    monkeypatch.setattr(OpaClient, "_decide", away)
    asked = await gateway.client.post(
        "/v1/calls/decide",
        json=call_body(gateway, ARGS, "s1"),
        headers=service_headers(gateway.tenant, scopes=APPROVE, team=BANK_TEAM),
    )
    approved = await approve(gateway, ARGS, "s1", [REVIEWER])
    assert (asked.status_code, approved.status_code) == (503, 503), (asked.text, approved.text)


async def test_a_minted_token_lets_the_write_through_once(gateway: Gateway) -> None:
    minted = await approve(gateway, ARGS, "s1", [REVIEWER])
    assert minted.status_code == 200, minted.text
    token = minted.json()["data"]["token"]
    headers = acting_for_asker(gateway.tenant)
    first = await gateway.client.post("/v1/calls", json=call_body(gateway, ARGS, "s1", token), headers=headers)
    again = await gateway.client.post("/v1/calls", json=call_body(gateway, ARGS, "s1", token), headers=headers)
    assert (first.status_code, again.status_code) == (200, 200), (first.text, again.text)
    assert again.json()["data"]["replayOf"] == first.json()["data"]["callId"]
    assert len(gateway.received) == 1, "the system received the write once"


@pytest.mark.usefixtures("asker_lacks_approvals_decide")
async def test_the_askers_own_approval_is_refused_when_they_lack_approvals_decide(gateway: Gateway) -> None:
    refused = await approve(gateway, ARGS, "s1", [ASKER])
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "own_request", refused.text


async def test_a_step_that_already_sent_its_write_is_closed_to_another_approval(gateway: Gateway) -> None:
    token = (await approve(gateway, ARGS, "s1", [REVIEWER])).json()["data"]["token"]
    ran = await gateway.client.post(
        "/v1/calls", json=call_body(gateway, ARGS, "s1", token), headers=acting_for_asker(gateway.tenant)
    )
    assert ran.status_code == 200, ran.text
    closed = await approve(gateway, {**ARGS, "hours": 48}, "s1", [REVIEWER])
    assert closed.status_code == 409, closed.text
    assert closed.json()["error"]["code"] == "interrupt_closed", closed.text


def mint_body(g: Gateway, approvers: list[str]) -> dict[str, Any]:
    binding = {"threadId": g.thread, "step": "s1", "tool": g.tool("place_hold"), "inputHash": input_hash(ARGS)}
    return {"binding": binding, "input": ARGS, "approvers": approvers}


async def test_a_service_without_tools_approve_neither_decides_nor_mints(gateway: Gateway) -> None:
    # Each service with the scopes it may hold toward tools-service, agents included when it claims no tools:approve.
    held: tuple[tuple[str, list[str]], ...] = (
        ("kb", []),
        ("files", ["tools:view", "tools:run"]),
        ("runner", ["tools:run"]),
        ("agents", ["tools:view"]),
    )
    for service, scopes in held:
        headers = service_headers(gateway.tenant, service, scopes)
        decided = await gateway.client.post("/v1/calls/decide", json=call_body(gateway, ARGS, "s1"), headers=headers)
        minted = await gateway.client.post("/v1/approvals", json=mint_body(gateway, [REVIEWER]), headers=headers)
        got = [(r.status_code, r.json()["error"]["code"]) for r in (decided, minted)]
        assert got == [(403, "scope_required")] * 2, (service, decided.text, minted.text)


async def test_an_approver_no_review_recorded_is_refused(gateway: Gateway) -> None:
    refused = await approve(gateway, ARGS, "s1", [REVIEWER, "invented.reviewer@bank.test"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "approver_not_recorded", refused.text


async def test_agents_answering_nothing_gives_no_approval() -> None:
    # The reader at agents-service's HTTP edge: its recorded approvers are read in the caller's team, and a failed
    # answer refuses the mint (503) rather than trusting the approvers the caller named.
    asked: list[httpx.Request] = []

    def agents(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if len(asked) == 1:
            return httpx.Response(200, json={"success": True, "data": {"approvers": [REVIEWER], "askedBy": ASKER}})
        return httpx.Response(500, json={"success": False, "error": {"code": "internal", "message": "down"}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(agents), base_url="http://agents")
    reader = AgentsReviewApprovals(ServiceClient(http, dev_service_signer(), "tools", "agents", ["agents:view"]))
    caller = cast(Principal, SimpleNamespace(tenant_id="local", team_id="team_platform"))
    assert await reader.of_input(caller, "gth_1", "s1", "h1") == RecordedReview(frozenset({REVIEWER}), ASKER)
    assert dict(asked[0].url.params) == {"thread": "gth_1", "step": "s1", "inputHash": "h1"}
    with pytest.raises(ServiceUnavailable) as down:
        await reader.of_input(caller, "gth_1", "s1", "h1")
    assert down.value.code == "review_approvals_unavailable"


@pytest.mark.usefixtures("asker_lacks_approvals_decide")
async def test_a_mint_that_names_no_asker_is_refused(gateway: Gateway) -> None:
    # Without X-Acting-For the gateway cannot tell the asker from a reviewer: the own-request rule has no one to hold.
    headers = service_headers(gateway.tenant, scopes=APPROVE, team=BANK_TEAM)
    refused = await gateway.client.post("/v1/approvals", json=mint_body(gateway, [REVIEWER]), headers=headers)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "asker_required", refused.text


@pytest.mark.usefixtures("asker_lacks_approvals_decide")
async def test_the_no_person_marker_is_refused_for_a_thread_a_person_started(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The marker would skip the own-request rule, so it is taken only where agents-service records no person.
    headers = {**service_headers(gateway.tenant, scopes=APPROVE, team=BANK_TEAM), "X-Acting-For": "no-person"}
    body = mint_body(gateway, [REVIEWER])
    monkeypatch.setattr(RECORDED_REVIEW, "asked_by", ASKER)
    refused = await gateway.client.post("/v1/approvals", json=body, headers=headers)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "asker_required", refused.text
    monkeypatch.setattr(RECORDED_REVIEW, "asked_by", None)
    minted = await gateway.client.post("/v1/approvals", json=body, headers=headers)
    assert minted.status_code == 200, minted.text


@pytest.mark.usefixtures("asker_lacks_approvals_decide")
async def test_a_mint_naming_someone_other_than_the_recorded_asker_is_refused(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Naming another person would let the asker approve their own write past the own-request rule.
    # The record says the reviewer asked; the mint names someone else, so the reviewer's own approval would pass.
    monkeypatch.setattr(RECORDED_REVIEW, "asked_by", REVIEWER)
    refused = await approve(gateway, ARGS, "s1", [REVIEWER])
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "asker_mismatch", refused.text


@pytest.fixture
def asker_lacks_approvals_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    """platform-service's access check answers that the asker holds no Approvals · decide in their team."""

    async def refused(self: Any, path: str, json: Any = None, *, tenant: str, team: str | None = None) -> Any:
        reason = "You asked for this write, so someone else has to decide it."
        return {"allowed": False, "refusedBy": {"code": "own_request", "reason": reason}}

    monkeypatch.setattr(EveryoneDecides, "post", refused)


def _keys_agents_holds() -> tuple[str, ...]:
    """The keys every deployment hands agents-service and its worker (deploy/images/service_keys.py)."""
    path = Path(__file__).parents[3] / "deploy/images/service_keys.py"
    spec = importlib.util.spec_from_file_location("service_keys", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.USES["agents"]


async def test_no_key_agents_holds_signs_a_token_the_gateway_accepts(gateway: Gateway) -> None:
    # A deployment gives each named key its own value; the gateway verifies with OPS_REVIEW_KEY's (REVIEW_KEY here).
    binding = Binding(gateway.thread, "s1", gateway.tool("place_hold"), input_hash(ARGS), [REVIEWER])
    for env in _keys_agents_holds():
        key = REVIEW_KEY if env == "OPS_REVIEW_KEY" else secrets.token_urlsafe(32)
        token = mint_approval(binding, key, ttl_s=300)
        r = await gateway.client.post(
            "/v1/calls", json=call_body(gateway, ARGS, "s1", token), headers=acting_for_asker(gateway.tenant)
        )
        assert r.status_code == 403, f"a token signed with {env}, which agents holds, ran a write: {r.text}"
    assert gateway.received == []
