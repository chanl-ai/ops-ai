"""An AI Risk decision that could not be recorded, because AI Risk did not answer on any of the tool's own tries, keeps
the review open in Reviews with a try-again message, by failure mode: the item closes while AI Risk still shows the
review waiting, so nobody can decide it again; or applying again records the decision twice. Built on the
risk_review workflow test's stack and fakes."""

from __future__ import annotations

import httpx
import pytest

from ops_engine.worker import Worker

from .test_risk_review_workflow import (  # noqa: F401
    APPLIED,
    OPEN,
    REVIEWER,
    TEAM,
    AiRisk,
    approve,
    gateway,  # pyright: ignore[reportUnusedImport]
    requested,
    risk,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
    status_of,
    trail,
)

DOWN = (503, {"code": "unavailable", "message": "AI Risk is restarting."})


async def test_a_decision_ai_risk_never_took_stays_open_and_applies_once_when_tried_again(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    risk: AiRisk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_wait(_: float) -> None:
        return None

    # The waits between tries, the engine's and the tool's own, are not what is tested.
    monkeypatch.setattr("ops_engine.compiler.sleep", no_wait)
    monkeypatch.setattr("ops_tools.tools.RISK_RETRY_WAITS_S", (0.0, 0.0))
    risk.script = [DOWN, DOWN, DOWN, APPLIED]
    client, worker = stack
    run_id, review_id = await requested(client, worker)
    first = await approve(client, worker, run_id)
    assert len(risk.calls) == 3, risk.calls
    assert first["status"] == "waiting" and first["outcome"] is None, trail(first)
    assert await status_of(client, run_id) in OPEN, "the item closed while AI Risk still waits for a decision"
    item = await client.get(f"/reviews/{run_id}", headers=REVIEWER | TEAM)
    assert "Couldn't record the decision in AI Risk" in item.text, item.text[:400]
    done = await approve(client, worker, run_id)
    assert done["outcome"] == "approved", trail(done)
    assert [c["path"] for c in risk.calls] == [f"/v1/risk/reviews/{review_id}/decision"] * 4, risk.calls
    assert await status_of(client, run_id) not in OPEN
