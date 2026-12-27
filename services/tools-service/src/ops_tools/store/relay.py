"""The relay of tools-service's outbox, wired through `ops_store.outbox.relay()`: each event goes out as this service,
for the event's tenant and team; while its receiver is down it waits in the outbox and goes out once it is back. A
tool's answer changed (`policy.changed`) goes to agents-service's platform-events route, as platform-service's does;
an audit entry (`audit.recorded`, a tool made to ask first at once) goes to platform-service's audit log on its
internal port; every other event is a workflow trigger on agents-service's /v1/events.

ROUTES is the one list of who hears what."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access.platform_events import POLICY_CHANGED
from ops_store.audit import AUDIT_EVENT, AUDIT_ROUTE
from ops_store.outbox import Poster, Relay, relay

from .modules import service_outbox
from .tenancy import SYSTEM_ROLE

PLATFORM, AGENTS, AUDIT = "platform_events", "agents", "audit"
ROUTES: dict[str, tuple[str, ...]] = {POLICY_CHANGED: (PLATFORM,), AUDIT_EVENT: (AUDIT,), "*": (AGENTS,)}
PATHS = {PLATFORM: "/v1/platform-events", AUDIT: AUDIT_ROUTE}
KEY = "tools_relay"


def tools_relay(engine: AsyncEngine, agents: Poster, audit: Poster | None = None) -> Relay:
    """The outbox's relay, reading and marking every tenant's events as the system role, each posted for its own
    tenant and team. Without `audit` (no platform-service internal address) audit entries are not delivered."""
    targets: dict[str, Poster] = {PLATFORM: agents, AGENTS: agents}
    if audit is not None:
        targets[AUDIT] = audit
    # platform-service's audit route takes the team from the token, as models-service's relay sends it.
    return relay(
        engine,
        service_outbox,
        routes=ROUTES,
        targets=targets,
        role=SYSTEM_ROLE,
        path_by_target=PATHS,
        team_in_token=frozenset({AUDIT}),
    )
