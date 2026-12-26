"""One audit log for every service. A service records a change's audit entry in its own outbox, in the transaction
that makes the change, and its relay delivers the entry to platform-service's POST /v1/audit-events, which keeps the
account's one audit log that the Audit page reads. The change and its entry commit together; the entry reaches the log
once platform-service answers, at least once, and platform-service keeps one row per entry id.

  await record(conn, outbox, tenant_id=..., team_id=..., actor=principal.sub, action="knowledge.source.settings",
               target_kind="knowledge_source", target_id=source_id, summary="Changed ...", detail={...})
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import TypedDict

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from .outbox import add

# The outbox event an audit entry travels as; its key is the entry's id.
AUDIT_EVENT = "audit.recorded"
# Where a relay delivers it on platform-service's internal port.
AUDIT_ROUTE = "/v1/audit-events"
# The scope a relay's service token holds to write the account's audit log.
AUDIT_SCOPE = "audit:create"


class AuditEvent(TypedDict):
    """An audit entry as the keywords of `outbox.add`."""

    tenant_id: str
    team_id: str
    name: str
    key: str
    actor: str
    payload: dict[str, JsonValue]


def entry(
    *,
    tenant_id: str,
    team_id: str,
    actor: str,
    action: str,
    target_kind: str,
    target_id: str,
    summary: str,
    detail: Mapping[str, JsonValue],
    request_id: str | None = None,
) -> AuditEvent:
    """The entry as `outbox.add` keywords, for a store that writes its service events with its own change (a module
    save's `events`); its key is the entry's id. `summary` is the one line the Audit page shows, since
    platform-service cannot word another service's action."""
    entry_id = f"aud_{uuid.uuid4().hex}"
    payload: dict[str, JsonValue] = {
        "action": action,
        "targetKind": target_kind,
        "targetId": target_id,
        "requestId": request_id or entry_id,
        "detail": {**detail, "summary": summary},
    }
    return {
        "tenant_id": tenant_id,
        "team_id": team_id,
        "name": AUDIT_EVENT,
        "key": entry_id,
        "actor": actor,
        "payload": payload,
    }


async def record(
    conn: AsyncConnection,
    outbox: sa.Table,
    *,
    tenant_id: str,
    team_id: str,
    actor: str,
    action: str,
    target_kind: str,
    target_id: str,
    summary: str,
    detail: Mapping[str, JsonValue],
    request_id: str | None = None,
) -> str:
    """Writes the entry on the caller's connection, so it commits with the change it records; returns its id."""
    e = entry(tenant_id=tenant_id, team_id=team_id, actor=actor, action=action, target_kind=target_kind,
              target_id=target_id, summary=summary, detail=detail, request_id=request_id)  # fmt: skip
    await add(conn, outbox, **e)
    return str(e["key"])
