"""A set spending cap holds against calls still in flight, by failure mode: two calls that each fit the key's budget
alone but not together both pass, because each reads what is spent before the other's provider answer is written; a
hold that a failed provider call leaves behind shuts the key out; and one that a crashed process leaves behind does
the same for good."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa

from ops_models.providers import ProviderError, ScriptedProvider
from ops_models.store.calls import HOLD_TTL
from ops_models.store.tables import model_key_spend as spend

from .conftest import Models

# A call is held at its ceiling (4,096 reply tokens at 10 per million, about 0.041): this budget fits one, not two.
BUDGET = "0.05"


class Gated:
    """The provider answers only when told to, so a second call can reach the gate while the first is in flight."""

    def __init__(self) -> None:
        self.started, self.go = asyncio.Event(), asyncio.Event()


@pytest.fixture
def gated(monkeypatch: pytest.MonkeyPatch) -> Gated:
    gate = Gated()
    answer: Any = ScriptedProvider.complete

    async def slow(self: ScriptedProvider, model_id: str, body: Any) -> Any:
        gate.started.set()
        await gate.go.wait()
        return await answer(self, model_id, body)

    monkeypatch.setattr(ScriptedProvider, "complete", slow)
    return gate


async def test_a_call_that_could_pass_the_budget_with_another_in_flight_is_refused(
    models: Models, gated: Gated
) -> None:
    _, secret = await models.key(budget=BUDGET)
    first = asyncio.ensure_future(models.complete(secret))
    await asyncio.wait_for(gated.started.wait(), 10)
    try:
        # Unfixed, the second call passes the gate and waits on the provider with the first: a timeout is the failure.
        refused = await asyncio.wait_for(models.complete(secret), 5)
    except TimeoutError:
        gated.go.set()
        pytest.fail("the second call passed the gate while the first was in flight and the budget fits only one")
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "key_budget_exhausted"), refused.text
    gated.go.set()
    assert (await first).status_code == 200
    again = await models.complete(secret)
    assert again.status_code == 200, "the first call's hold was not released when it settled: " + again.text


async def test_a_provider_failure_releases_the_calls_hold(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    _, secret = await models.key(budget=BUDGET)

    async def fail(self: ScriptedProvider, model_id: str, body: Any) -> Any:
        raise ProviderError(why="the provider is down")

    answer: Any = ScriptedProvider.complete
    monkeypatch.setattr(ScriptedProvider, "complete", fail)
    assert (await models.complete(secret)).status_code == 502
    monkeypatch.setattr(ScriptedProvider, "complete", answer)
    assert (await models.complete(secret)).status_code == 200, "a failed call's hold shut the key out"


async def test_a_hold_a_dead_process_left_behind_expires(models: Models) -> None:
    key_id, secret = await models.key(budget=BUDGET)
    started = datetime.now(UTC) - HOLD_TTL - timedelta(seconds=5)
    async with models.engine.begin() as c:
        await c.execute(
            spend.insert().values(
                key_id=key_id,
                period="hold:key:mc_dead",
                amount=Decimal("0.045"),
                calls=1,
                starts_at=started,
                last_call_s=started.timestamp(),
            )
        )
    assert (await models.complete(secret)).status_code == 200, "a hold past its time still counts against the budget"
    async with models.engine.begin() as c:
        left = (
            await c.execute(sa.select(spend.c.period).where(spend.c.key_id == key_id, spend.c.period.like("hold:%")))
        ).all()
    assert left == [], "the expired hold was not removed"
