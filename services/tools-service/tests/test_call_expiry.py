"""A write still running reads as lost only after its operation's run limit, not at a fixed five minutes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.ids import new_id
from ops_tools.store import CallLog


def _row(tenant: str, key: str, started: datetime) -> dict[str, Any]:
    return {
        "id": new_id("call"),
        "tenant_id": tenant,
        "team_id": "team_platform",
        "tool": "bank.place_hold",
        "access": "write",
        "input_hash": key,
        "idempotency_key": key,
        "thread_id": key,
        "step": key,
        "sub": "service:agents",
        "act": "graph",
        "approvers": [],
        "created_at": started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "module_id": None,
        "approval_token_id": None,
        "decision": "allow",
        "reasons": [],
    }


async def test_a_long_write_is_not_lost_while_its_run_limit_has_time_left(engine: AsyncEngine, tenant: str) -> None:
    """Both writes started eight minutes ago: the one with a ten-minute limit is still working, the one with the
    default limit is past the five-minute expiry."""
    log = CallLog(engine)
    started = datetime.now(UTC) - timedelta(minutes=8)
    assert await log.claim(generation=None, run_limit_s=600, **_row(tenant, "slow", started)) is None
    assert await log.claim(generation=None, run_limit_s=35, **_row(tenant, "quick", started)) is None
    await log.expire_running(tenant_id=tenant)
    outcomes = {
        r.idempotency_key: r.outcome for k in ("slow", "quick") for r in await log.for_thread(k, tenant_id=tenant)
    }
    assert outcomes == {"slow": "running", "quick": "lost"}
