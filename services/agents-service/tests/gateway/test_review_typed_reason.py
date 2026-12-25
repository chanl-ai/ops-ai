"""A review whose Reject option asks for a reason is rejected as the console sends it: the text as the decision's
`reason`, not among the option's inputs. By failure mode: the decision is refused, so the review cannot be rejected
from the console at all. Over both shipped workflows whose Reject declares a required `reason`, on the AI Risk
workflow test's stack, whose gateway also serves the tool access request."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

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
