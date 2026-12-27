"""A v2 workflow called as a tool, by failure mode: a reply sent again with the same call key starts a second run."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from httpx import AsyncClient

from ops_agents.api import child_runs
from ops_agents.api.child_runs import ChildRuns
from ops_agents.api.deps import Runtime
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.store.tables import engine_runs
from tests.api.test_engine_workflow_tool import BASIC, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]


async def test_the_same_call_sent_again_meets_the_run_it_started(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, rt = stack
    assert (await client.post("/v1/workflows/definitions", json={"yaml": BASIC.read_text()})).status_code == 201
    published = await client.post("/v1/workflows/definitions/refund_check/publish-requests", json={})
    assert published.status_code == 201, published.text
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
    seen: list[object] = []
    for _ in range(2):
        with tenant_scope(LOCAL_TENANT):
            outcome = await ChildRuns(rt).run(
                workflow="refund_check",
                arguments={"customerId": "C-1", "amount": 250},
                key="turn_1:call_1",
                parent_thread_id="th_none",
                parent_run_id=None,
            )
        seen.append(outcome.output["runId"])
    async with rt.db.connect() as conn:
        runs = (await conn.execute(sa.select(sa.func.count()).select_from(engine_runs))).scalar_one()
    assert seen[0] == seen[1] and runs == 1, (seen, runs)
