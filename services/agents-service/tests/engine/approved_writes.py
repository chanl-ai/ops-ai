"""The tool gateway as an approved write meets it, for the tests of a write a person approved: it mints a token only
for approvers agents-service lists for the exact call, and runs a write only under a token for that exact call."""

from __future__ import annotations

from typing import Any

from ops_agents.activities.gateway import ApprovalAsk
from ops_agents.api.engine_host import ApprovalMinter, thread_of
from ops_engine.ports import Access, ToolResult
from ops_identity import ServiceCallError, dev_service_signer
from ops_identity.testing import service_token
from ops_policy import input_hash
from ops_policy.approval import binding_of
from tests.approval_minter import KEY, MAX_AGE_S, GatewayMint
from tests.engine.answer_flows import Served
from tests.engine.test_worker import CountingTools

WRITE = "add_customer_note"


async def listed(served: Served, tenant: str, run_id: str, step: str, digest: str) -> list[str]:
    """Who agents-service tells tools-service approved input `digest` of the call `step`."""
    token = service_token(
        dev_service_signer(),
        service="tools",
        audience="agents",
        tenant_id=tenant,
        scopes=["agents:view"],
        team_id="team_a",
    )
    reply = await served.client.get(
        "/v1/review-approvals",
        params={"thread": run_id, "step": step, "inputHash": digest},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["data"]["approvers"]


class ApprovedWrites(CountingTools):
    """`breaks` is what the first calls meet, in order, before they reach the system: an exception they raise or a
    result the gateway gives; `wrote` is what the system took, by key."""

    def __init__(self, served: Served, tenant: str, *breaks: BaseException | ToolResult) -> None:
        super().__init__()
        self.served, self.tenant, self.breaks = served, tenant, list(breaks)
        self.minter = ApprovalMinter(served.engine, self, MAX_AGE_S)
        self.wrote: list[tuple[str, dict[str, Any]]] = []

    async def access(self, operation: str) -> Access:
        return "write"

    async def approval(self, ask: ApprovalAsk) -> str:
        found = await listed(self.served, self.tenant, ask.thread, ask.step, ask.input_hash)
        if not set(ask.approvers) <= set(found):
            raise ServiceCallError(409, "An approver named here approved nothing.", code="approver_not_recorded")
        return await GatewayMint().approval(ask)

    async def approval_lapsed(self, run_id: str, call: dict[str, Any], approval: dict[str, Any]) -> bool:
        return await self.minter.lapsed(run_id, call, approval)

    async def mint(self, run_id: str, call: dict[str, Any], approval: dict[str, Any]) -> str | None:
        return await self.minter.mint(run_id, call, approval)

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        self.calls.append(key)
        if self.breaks:
            met = self.breaks.pop(0)
            if isinstance(met, ToolResult):
                return met
            raise met
        if token is None:
            return ToolResult(False, refused=True, reason="This write needs an approval.")
        bound = binding_of(token, KEY)
        if (bound.thread, bound.step, bound.tool, bound.inputHash) != (
            thread_of(key), key, operation, input_hash(input),
        ):  # fmt: skip
            return ToolResult(False, refused=True, reason="The approval is for another call.")
        self.wrote.append((key, input))
        return ToolResult(True, {"text": input["text"]})

    async def find(self, key: str, operation: str) -> ToolResult | None:
        return next((ToolResult(True, {"text": i["text"]}) for k, i in self.wrote if k == key), None)
