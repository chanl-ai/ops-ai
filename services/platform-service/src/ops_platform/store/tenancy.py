"""platform-service's binding of `ops_store.isolation`: its database role and the reasons a lookup runs before
the tenant is known.

Every store class extends `TenantDb`, which is `ops_store.Store` with platform's role. `tenant_tx(tenant_id)` is how
every tenant read and write runs: the base's `tx()` as `ops_platform_tenant` inside that tenant's scope, so
row-level security (migration 0001) on PostgreSQL and the security policies on SQL Server show and accept only that
tenant's rows, whatever the query says. The tenant is the verified session's, key's or invite's, or the one a pre-tenant
lookup returned; platform-service issues tokens and resolves its own sessions, so it names the tenant per transaction
instead of entering a request context. Its governance tables are workspace-level (TENANT_SCOPED, no team). No tenant
raises `NoTenantError`.

`system_tx(reason)` runs as the tenant role with no tenant set, so it reads no table rows at all. It exists for the
lookups that come before the tenant is known (sign-in by email, a session by id, a key by prefix, an invite by token
hash), which call the lookup functions of `lookups.py` and get back only the columns those need; each names a reason
below, listed in `packages/ops_store/tests/test_isolation_sites.py`. On PostgreSQL that is `SET ROLE` to
`ops_platform_tenant`; on SQL Server the tenant role is the runtime login's own user, so nothing is impersonated.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_store import isolation
from ops_store.database import open_database
from ops_store.dialect import dialect_of
from ops_store.store import Store

ROLE = "ops_platform_tenant"

# Why a lookup runs before its tenant is known.
SIGNIN_LOOKUP = "signin_lookup"  # people by email, a sign-in domain, an SSO flow by its state or handoff
SESSION_LOOKUP = "session_lookup"  # a session by id
KEY_LOOKUP = "key_lookup"  # an API key by its id
INVITE_LOOKUP = "invite_lookup"  # an invitation by its token hash
# Failed sign-ins counted by email hash: `signin_email_failures` is the install's own table (`system(...)`), reached
# through `install_tx` with no tenant.
SIGNIN_LOCKOUT = "signin_lockout"
RESET_LOOKUP = "reset_lookup"  # a password reset by its token hash
SIGNIN_WATCH = "signin_watch"  # the SAML providers of open workspaces, for the daily certificate watch
PURGE_LOOKUP = "purge_lookup"  # workspaces closed longer than the restore window, for the purge loop
RISK_HANDOVER_LOOKUP = "risk_handover_lookup"  # the teams holding AI Risk intakes no start has handed over yet
SEED_ID_CHECK = "seed_id_check"  # whether another tenant holds a seeded id, as the dev seed's login (seeding.py)


class TenantDb(Store):
    role = ROLE
    # The lookups before a tenant is known run as the same role with no tenant: they read rows only through the
    # lookup functions (`lookups.py`).
    system_role = ROLE

    def __init__(self, db: AsyncEngine | Store) -> None:
        """From an engine, or from another store sharing its engine (a store built beside `IdentityStore`)."""
        super().__init__(db.engine if isinstance(db, Store) else db)

    def system_tx(self, reason: str) -> AbstractAsyncContextManager[AsyncConnection]:
        """The base's `system_tx` as the tenant role. SQL Server has no user of the PostgreSQL role's name to
        impersonate: there the runtime login's own user is the tenant role, so the block runs as the login."""
        role = self.system_role if dialect_of(self.engine) == "postgresql" else None
        return isolation.system_tx(self.engine, reason, role=role)

    @classmethod
    def open(cls, url: str) -> TenantDb:
        return cls(open_database(url))

    @asynccontextmanager
    async def tenant_tx(self, tenant_id: str | None) -> AsyncGenerator[AsyncConnection]:
        """The base's `tx()` as `tenant_id`, workspace-level (no team); None raises `NoTenantError`. platform-service
        names the tenant per transaction (a session, key or invite finds it), so the scope is entered here."""
        with isolation.scope(tenant_id or "", None):
            async with self.tx() as c:
                yield c

    @asynccontextmanager
    async def team_tx(self, tenant_id: str, team_id: str) -> AsyncGenerator[AsyncConnection]:
        """`tenant_tx` in one team, for the platform's team-owned tables (risk_projects): the team policy on
        PostgreSQL and SQL Server shows and accepts only that team's rows. The acting team is not entered by the
        request (platform's `acting` names it per call), so the store enters it here."""
        with isolation.scope(tenant_id, team_id):
            async with self.tx() as c:
                yield c
