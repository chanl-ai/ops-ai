"""The audit entries of changes in the install's shared scope (the shared default model): written to models_outbox in
the transaction of the change, and relayed to platform-service's audit log of the install's own account
(ops_store.audit), where the Govern > Activity page reads them."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_store import background
from ops_store.audit import AUDIT_EVENT, AUDIT_ROUTE
from ops_store.audit import record as record_audit
from ops_store.outbox import Poster, Relay, relay
from ops_store.store import Store

from .provider_keys import ROLE
from .tables import models_outbox

RELAY_KEY = background.register(
    background.Process(
        "models_relay",
        "models",
        "Models hand-off",
        "Sends changes to the install's shared default model to the install account's audit log.",
        2.0,
        "Every entry is the install account's, for a change in the shared scope no account owns.",
    )
).key


class SharedAudit(Store):
    # Written as the request's role, inside the transaction of the change it records.
    role = ROLE

    async def record(
        self,
        *,
        account: str,
        team: str,
        actor: str,
        action: str,
        target_kind: str,
        target_id: str,
        summary: str,
        detail: Mapping[str, JsonValue] | None = None,
    ) -> str:
        """One entry in `account`'s audit log, committed with the open transaction's change."""
        async with self.tx() as c:
            return await record_audit(
                c,
                models_outbox,
                tenant_id=account,
                team_id=team,
                actor=actor,
                action=action,
                target_kind=target_kind,
                target_id=target_id,
                summary=summary,
                detail=dict(detail or {}),
            )


def outbox_relay(engine: AsyncEngine, platform: Poster | None) -> Relay:
    """models_outbox's relay to platform-service's audit log, the entry's team in the token. The table carries no
    tenant policy, so the relay reads it as the service's own login. With no platform-service the entries wait."""
    targets = {"platform": platform} if platform is not None else {}
    return relay(
        engine,
        models_outbox,
        routes={AUDIT_EVENT: ("platform",)},
        targets=targets,
        role=None,
        team_in_token=frozenset({"platform"}),
        path_by_target={"platform": AUDIT_ROUTE},
    )
