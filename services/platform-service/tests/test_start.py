"""What platform-service hands the shared start: the public listener must not take a caller's address from a header."""

from __future__ import annotations

from ops_platform.__main__ import SERVICE
from ops_service_kit.settings import Settings


async def test_the_public_listener_reads_no_forwarded_address_and_the_internal_one_does() -> None:
    # A multi-tenant install with no bootstrap tenant has no install holder to grant, so building reads no row.
    settings = Settings(tenancy_mode="multi", bootstrap_tenant_id=None)
    async with SERVICE.build(settings) as parts:
        listeners = [(each.port, each.proxy_headers) for each in parts.listeners]
    assert listeners == [(settings.platform_port, False), (settings.platform_internal_port, True)]
