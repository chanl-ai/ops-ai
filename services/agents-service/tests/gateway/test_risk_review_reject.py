"""A rejected AI Risk review reaches AI Risk with the reviewer's reason, by failure mode: the reason asked for in
Reviews is dropped on the way, so AI Risk records a rejection nobody can explain. Built on the risk_review workflow
test's stack and fakes."""

from __future__ import annotations

import httpx

from ops_engine.worker import Worker

from .test_risk_review_workflow import (  # noqa: F401
    REVIEWER,
    TEAM,
    AiRisk,
    finish,
    gateway,  # pyright: ignore[reportUnusedImport]
    requested,
    risk,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
    trail,
)


async def test_a_rejection_reaches_ai_risk_with_its_reason(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    risk: AiRisk,  # noqa: F811
) -> None:
    client, worker = stack
    run_id, review_id = await requested(client, worker)
    body = {"decision": "reject", "inputs": {"reason": "The vendor has no data processing agreement"}}
    r = await client.post(f"/reviews/{run_id}/decision", json=body, headers=REVIEWER | TEAM)
    assert r.status_code == 200, r.text
    done = await finish(worker, client, run_id)
    assert done["outcome"] == "rejected", trail(done)
    [call] = risk.calls
    assert call["path"] == f"/v1/risk/reviews/{review_id}/decision", call
    sent = call["body"]
    assert (sent["decision"], sent.get("reason")) == ("rejected", "The vendor has no data processing agreement"), sent
