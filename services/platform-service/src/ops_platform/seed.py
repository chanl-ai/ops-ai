"""`uv run python -m ops_platform.seed`: the development tenant, team and people from settings.platform_seed_file,
written to OPS_DATABASE_URL. Every seeded person signs in with the demo password; the people are fictional."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from ops_service_kit.settings import Settings

from .store.seeding import write_seed
from .store.tenancy import TenantDb
from .tenants import install_account, install_tenant, require_not_reserved, require_tenant_allowed


async def seed(
    database_url: str,
    path: Path,
    *,
    security_team: str = "team_security",
    everyone_admin: bool = False,
    only_tenant: str | None = None,
    install: str | None = None,
) -> None:
    """`only_tenant` is a single-tenant install's tenant (`tenants.install_tenant`); a seed of any other is refused, and
    so is a reserved tenant id (422 `reserved_tenant_id`). `install` is the install's own account
    (`tenants.install_account`), whose Owner the seed grants `install.manage`."""
    data = json.loads(path.read_text())  # noqa: ASYNC240
    tenant_id = str(data["tenant"]["id"])
    require_not_reserved(tenant_id, f"The seed file's tenant ({path.name})")
    require_tenant_allowed(only_tenant, tenant_id)
    db = TenantDb.open(database_url)
    try:
        await write_seed(db, data, security_team=security_team, everyone_admin=everyone_admin, install_account=install)
    finally:
        await db.engine.dispose()


def main() -> None:
    settings = Settings()
    if settings.environment != "dev":
        raise SystemExit("seed: refusing outside dev; seeded people share one public password")
    asyncio.run(
        seed(
            settings.database_url,
            settings.platform_seed_file,
            security_team=settings.security_team_id,
            everyone_admin=settings.seed_everyone_admin,
            only_tenant=install_tenant(settings),
            install=install_account(settings),
        )
    )


if __name__ == "__main__":
    main()
