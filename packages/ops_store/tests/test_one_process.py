"""Several services in one process, by failure mode: a task one service starts landing on another service's lifespan,
so it is cancelled when that other service stops; one service's /health/background answering with another's loops;
and every service connecting with the wait and retries of whichever service asked first. None needs a database."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Mapping

import pytest

from ops_service_kit import settings as kit_settings
from ops_store import background
from ops_store.background import LOCAL, Heartbeat, NoSupervisor
from ops_store.database import connect_policy

# The longest any step may take, so a task that never ends fails its test instead of hanging the run.
WAIT_S = 10.0
# A process on the list, which a started task must name.
LISTED = "document_reading"


def service(name: str, environment: Mapping[str, str] | None = None) -> contextvars.Context:
    """The context one service's tasks run in when several share a process."""
    made = contextvars.copy_context()
    made.run(kit_settings.enter_scope, name, environment or {})
    return made


async def test_a_task_one_service_starts_runs_on_its_own_lifespan_and_never_on_another_services() -> None:
    ledger, billing, audit = service("ledger-lifespan"), service("billing-lifespan"), service("audit-lifespan")
    running = asyncio.Event()
    ended: list[str] = []

    async def lifespan(entered: asyncio.Event, leave: asyncio.Event) -> None:
        async with background.supervisor():
            entered.set()
            await leave.wait()

    async def export() -> None:
        running.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ended.append("cancelled")
            raise

    async def nothing() -> None:
        return None

    async def held(context: contextvars.Context) -> tuple[asyncio.Task[None], asyncio.Event]:
        entered, leave = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(lifespan(entered, leave), context=context.copy())
        await asyncio.wait_for(entered.wait(), WAIT_S)
        return task, leave

    ledger_lifespan, ledger_leaves = await held(ledger)
    # Entered later, so it is the last lifespan the process holds.
    billing_lifespan, billing_leaves = await held(billing)
    try:
        # As a request handler does: another task of the same service than the one that holds the lifespan.
        await asyncio.create_task(background.start(export(), key=LISTED), context=ledger.copy())
        await asyncio.wait_for(running.wait(), WAIT_S)
        with pytest.raises(NoSupervisor):
            await asyncio.create_task(background.start(nothing(), key=LISTED), context=audit.copy())
        billing_leaves.set()
        await asyncio.wait_for(billing_lifespan, WAIT_S)
        assert ended == [], "the task ended with another service's lifespan"
        ledger_leaves.set()
        await asyncio.wait_for(ledger_lifespan, WAIT_S)
        assert ended == ["cancelled"]
    finally:
        for task in (ledger_lifespan, billing_lifespan):
            task.cancel()
        await asyncio.gather(ledger_lifespan, billing_lifespan, return_exceptions=True)


async def test_the_heartbeats_one_service_writes_are_not_read_by_another() -> None:
    ledger, billing = service("ledger-heartbeats"), service("billing-heartbeats")

    async def beat(process: str) -> None:
        await LOCAL.write(Heartbeat(process=process, instance="one", started_at=1.0))

    async def read() -> list[str]:
        return [each.process for each in await LOCAL.read()]

    await asyncio.create_task(beat("ledger.sweep"), context=ledger.copy())
    await asyncio.create_task(beat("billing.sweep"), context=billing.copy())
    seen = (
        await asyncio.create_task(read(), context=ledger.copy()),
        await asyncio.create_task(read(), context=billing.copy()),
    )
    assert seen == (["ledger.sweep"], ["billing.sweep"])


def test_each_service_connects_with_its_own_wait_and_number_of_attempts() -> None:
    patient = service("ledger-connects", {"OPS_DATABASE_CONNECT_TIMEOUT_S": "45", "OPS_DATABASE_CONNECT_ATTEMPTS": "5"})
    hasty = service("billing-connects", {"OPS_DATABASE_CONNECT_TIMEOUT_S": "2", "OPS_DATABASE_CONNECT_ATTEMPTS": "1"})
    assert (patient.run(connect_policy), hasty.run(connect_policy)) == ((45.0, 5), (2.0, 1))
