"""A review whose Reject option asks for a reason is rejected as the console sends it: the text as the decision's
`reason`, not among the option's inputs. By failure mode: the decision is refused, so the review cannot be rejected
from the console at all. Over both shipped workflows whose Reject declares a required `reason`, on the AI Risk
workflow test's stack, whose gateway also serves the tool access request. A reason of only spaces is no reason,
however it is sent. And the typed reason fills only an input that is required and has no value yet: a reason the
option's call already holds is kept, and an optional input named reason is left alone. Those two are read from the
option's call (`option_call`), since no shipped workflow has such an option to decide through the route."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from ops_agents.api.hitl_facade import option_call
from ops_engine.worker import Worker

from . import test_tool_access_workflow as tool_access
from .conftest import Gateway
from .test_risk_review_workflow import (  # noqa: F401
    REVIEWER,
    TEAM,
    AiRisk,
    finish,
    gateway,  # pyright: ignore[reportUnusedImport]
    requested,
    risk,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
)

Asked = Callable[[httpx.AsyncClient, Worker], Awaitable[tuple[str, str]]]
# Each workflow: what asks for its review, and the reason the service behind it was last called with.
WORKFLOWS: dict[str, tuple[Asked, Callable[[Gateway, AiRisk], Any]]] = {
    "tool_access_request": (tool_access.requested, lambda tools, _: tools.decisions.applied[-1]["reason"]),
    "risk_review": (requested, lambda _, ai_risk: ai_risk.calls[-1]["body"].get("reason")),
}


@pytest.mark.parametrize("workflow", list(WORKFLOWS))
async def test_a_rejection_with_the_reason_typed_in_the_console_reaches_the_service_with_it(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,  # noqa: F811
    risk: AiRisk,  # noqa: F811
    workflow: str,
) -> None:
    client, worker = stack
    asked, reached = WORKFLOWS[workflow]

    async def reject(run_id: str, **more: Any) -> httpx.Response:
        return await client.post(
            f"/reviews/{run_id}/decision", json={"decision": "reject", **more}, headers=REVIEWER | TEAM
        )

    run_id, _ = await asked(client, worker)
    assert (await reject(run_id)).status_code == 400, "a rejection with no reason was taken"
    typed = await reject(run_id, reason="The vendor has no data processing agreement")
    assert typed.status_code == 200, f"the console's rejection answered {typed.status_code}: {typed.text}"
    await finish(worker, client, run_id)
    assert reached(gateway, risk) == "The vendor has no data processing agreement"

    # A caller that names the option's input itself is taken at its word.
    other, _ = await asked(client, worker)
    both = await reject(other, reason="typed", inputs={"reason": "Named as the option's input"})
    assert both.status_code == 200, both.text
    await finish(worker, client, other)
    assert reached(gateway, risk) == "Named as the option's input"


@pytest.mark.parametrize("sent_as", ["the_decisions_reason", "the_options_input"])
async def test_a_rejection_whose_reason_is_only_spaces_is_refused(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,  # noqa: F811
    sent_as: str,
) -> None:
    client, worker = stack
    run_id, _ = await tool_access.requested(client, worker)
    reason = {"reason": "   "} if sent_as == "the_decisions_reason" else {"inputs": {"reason": "   "}}
    r = await client.post(f"/reviews/{run_id}/decision", json={"decision": "reject", **reason}, headers=REVIEWER | TEAM)
    assert r.status_code == 400, f"a reason of only spaces answered {r.status_code}: {r.text[:200]}"
    assert gateway.decisions.applied == [], gateway.decisions.applied


def _option(declared: dict[str, Any], **held: Any) -> dict[str, Any]:
    """An option whose call holds `held` and which declares one input, `reason`, as `declared`."""
    call = {"tool": "void_payment", "input": {"paymentId": "pay_1", **held}}
    return {"name": "approve", "call": call, "inputs": [{"name": "reason", **declared}]}


def test_a_reason_the_options_call_already_holds_is_not_replaced_by_the_typed_one() -> None:
    option = _option({"type": "string", "required": True}, reason="Customer asked to void")
    sent: Any = option_call(option, None, None, "Looks fine to me")["input"]
    assert sent["reason"] == "Customer asked to void", sent


@pytest.mark.parametrize(
    "declared",
    [{"type": "string"}, {"type": "number"}, {"type": "string", "enum": ["duplicate", "fraud"]}],
    ids=["text", "number", "fixed_list"],
)
def test_an_optional_input_named_reason_is_left_alone_by_the_typed_one(declared: dict[str, Any]) -> None:
    sent: Any = option_call(_option(declared), None, None, "Looks fine to me")["input"]
    assert "reason" not in sent, sent
