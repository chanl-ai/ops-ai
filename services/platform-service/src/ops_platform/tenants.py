"""Whether this install may hold a tenant. `tenancy_mode` is the only difference between a single-tenant and a
multi-tenant install: in `single` every tenant but the install's own is refused where tenants are created (the dev seed
today, the provisioner's create-tenant route), with 409 `single_tenant`. Nothing else reads the mode, which
`tests/test_tenancy_mode.py` holds. Wherever a tenant id is made, a reserved one (`ops_service_kit.tenancy`) is refused
with 422 `reserved_tenant_id`."""

from __future__ import annotations

from ops_identity.fastapi import DEV_TENANT
from ops_service_kit.errors import Conflict, Unprocessable
from ops_service_kit.settings import Settings
from ops_service_kit.tenancy import reserved_problem

SINGLE_TENANT = "single_tenant"
RESERVED_TENANT_ID = "reserved_tenant_id"


def install_account(settings: Settings) -> str | None:
    """The install's own account, whose Owner alone holds `install.manage` (roles page, E59): the bootstrap tenant in
    either mode, else the development tenant on a single-tenant install; None on a multi-tenant install with no
    bootstrap tenant, which then has no install holder."""
    if settings.bootstrap_tenant_id:
        return settings.bootstrap_tenant_id
    return DEV_TENANT if settings.tenancy_mode == "single" else None


def install_tenant(settings: Settings) -> str | None:
    """The one tenant a single-tenant install holds (the bootstrap tenant, else the dev seed's); None when it holds
    many."""
    if settings.tenancy_mode == "multi":
        return None
    return settings.bootstrap_tenant_id or DEV_TENANT


def require_not_reserved(tenant_id: str, where: str) -> None:
    """Refuses a tenant id an account can never take (`ops_service_kit.tenancy`): 422 `reserved_tenant_id`."""
    if problem := reserved_problem(tenant_id, where):
        raise Unprocessable(f"{problem}; choose another id.", code=RESERVED_TENANT_ID, details={"tenant": tenant_id})


def require_tenant_allowed(only: str | None, tenant_id: str) -> None:
    """Refuses `tenant_id` on a single-tenant install whose tenant is `only`."""
    if only is not None and tenant_id != only:
        raise Conflict(
            f"This install holds one tenant ({only}); it cannot create {tenant_id}. Set OPS_TENANCY_MODE=multi to "
            "hold several.",
            code=SINGLE_TENANT,
            details={"tenant": only},
        )
