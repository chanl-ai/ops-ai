"""Workspace policies read live from platform-service (`GET /v1/policies/{key}`) through `ServiceClient`, for the
current tenant. Read on every call, never cached, for a policy whose change must apply at once (publishReview). A read
that fails raises PolicyUnread, so each caller decides what an unread policy means for it; so does a
process with no service signing key (no client), which still starts."""

from __future__ import annotations

from typing import Any, Protocol, cast

from ops_access import team_on
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.http import Json

from ..store.tenancy import NoTenantError


class PolicyUnread(Exception):
    """platform-service did not answer the policy."""


class PolicySource(Protocol):
    async def value(self, key: str) -> Any:
        """The current tenant's value for `key`; raises PolicyUnread when it cannot be read."""
        ...


class PlatformPolicies:
    def __init__(self, platform: ServiceClient | None) -> None:
        self.platform = platform

    async def value(self, key: str) -> Any:
        if self.platform is None:
            raise PolicyUnread(f"{key}: no service signing key to read platform-service with")
        try:
            data = await self.platform.get(f"/v1/policies/{key}")
        except (ServiceCallError, ServiceUnreachable) as e:
            raise PolicyUnread(f"{key}: {e}") from e
        return cast(Json, data or {}).get("value")


async def team_switch(policies: PolicySource | None, key: str, team: str | None) -> bool | None:
    """Whether `team` turned the per-team switch `key` on, read live; None when it could not be read. Off with no
    platform configured or no tenant yet (the start-up seed)."""
    if team is None or policies is None:
        return False
    try:
        return team_on(await policies.value(key), team)
    except NoTenantError:
        return False
    except PolicyUnread:
        return None
