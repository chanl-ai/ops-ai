"""AI Risk saying it is busy (429) or that the request timed out (408) is retried like a failure of the service, by
failure mode: either one read as a refusal ends the review although AI Risk never looked at the decision. Built on the
apply tool test's gateway and fake."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools import tools

from .test_apply_risk_review import AiRisk, hand_back, platform
from .test_calls import serve_gateway


class Busy(AiRisk):
    """Answers each status of `first` in turn, then accepts the decision."""

    def __init__(self, *first: int) -> None:
        super().__init__()
        self.first = list(first)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.first:
            self.calls.append(request)
            status = self.first.pop(0)
            return httpx.Response(status, json={"success": False, "error": {"code": "busy", "message": "Try later"}})
        return super().__call__(request)


async def test_busy_and_timed_out_answers_are_tried_again(
    engine: AsyncEngine,
    seed: dict[str, Any],
    tenant: str,
    catalog_tools: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tools, "RISK_RETRY_WAITS_S", (0.0, 0.0))
    risk = Busy(429, 408)
    async with serve_gateway(engine, seed, tenant, catalog_tools, platform=platform(risk)) as g:
        done = await hand_back(g.client, tenant)
    assert done.status_code == 200 and done.json()["data"]["ok"], done.text
    assert len(risk.calls) == 3, "429 and 408 are each tried again"
