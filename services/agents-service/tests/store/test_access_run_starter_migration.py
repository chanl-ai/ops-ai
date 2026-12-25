"""The data migration for tool access requests that already wait, by failure mode: a waiting run still names the asker
as its starter, so its apply step asks for a token for them in the deciding team and the decision is lost; a later
attempt of its event takes the asker from the stored event; a finished run or another event's run is rewritten."""

from __future__ import annotations

import asyncio
from typing import Any

from alembic import command
from alembic.config import Config

from ops_service_kit.ids import new_id, now_iso

from .test_drop_publish_policies import ROOT, _sql  # pyright: ignore[reportPrivateUsage]

BEFORE = "20261224_0300_eval_runs_delete"
ASKER = "james@harborpine.example"
ACCESS = "event:tools/tool_access.requested"
OTHER = "event:tools/risk_review.requested"


def test_a_waiting_access_request_no_longer_runs_as_the_asker(emptied_database: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, BEFORE)
    tenant, at = new_id("ten"), now_iso()
    waiting, finished, other = new_id("run"), new_id("run"), new_id("run")
    run = (
        "INSERT INTO engine_runs (id, tenant_id, team_id, workflow_id, version, digest, run_key, mode, status, "
        "created_by, started_via, started_by_approver, created_at, updated_at) VALUES (:id, :t, 'team_ops', "
        "'tool_access_request', 1, 'd', :id, 'live', :status, :by, :via, false, :at, :at)"
    )
    event = (
        "INSERT INTO service_events (id, tenant_id, team_id, name, event_key, source, actor, payload, status, run_ids, "
        "attempts, recorded_at, updated_at) VALUES (:id, :t, 'team_ops', :name, :id, 'tools', :by, "
        "CAST('{}' AS json), 'started', CAST('[]' AS json), 1, :at, :at)"
    )
    row: dict[str, Any] = {"t": tenant, "by": ASKER, "at": at}
    access_event, other_event = new_id("evt"), new_id("evt")
    asyncio.run(
        _sql(
            emptied_database,
            (run, row | {"id": waiting, "status": "waiting", "via": ACCESS}),
            (run, row | {"id": finished, "status": "succeeded", "via": ACCESS}),
            (run, row | {"id": other, "status": "waiting", "via": OTHER}),
            (event, row | {"id": access_event, "name": "tool_access.requested"}),
            (event, row | {"id": other_event, "name": "risk_review.requested"}),
        )
    )
    command.upgrade(cfg, "head")
    runs, events = asyncio.run(
        _sql(
            emptied_database,
            ("SELECT id, created_by, started_via FROM engine_runs WHERE tenant_id = :t", {"t": tenant}),
            ("SELECT id, actor FROM service_events WHERE tenant_id = :t", {"t": tenant}),
        )
    )
    assert {r[0]: (r[1], r[2]) for r in runs} == {
        waiting: (ACCESS, None),
        finished: (ASKER, ACCESS),
        other: (ASKER, OTHER),
    }
    assert {r[0]: r[1] for r in events} == {access_event: None, other_event: ASKER}
