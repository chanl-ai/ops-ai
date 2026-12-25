"""What platform-service hands the shared start: the public listener must not take a caller's address from a header,
and its three background jobs run beside the servers and end when told to."""

from __future__ import annotations

import asyncio

from ops_platform.__main__ import SERVICE
from ops_service_kit.settings import Settings


async def test_the_public_listener_reads_no_forwarded_address_and_the_internal_one_does() -> None:
    # A multi-tenant install with no bootstrap tenant has no install holder to grant, so building reads no row.
    settings = Settings(tenancy_mode="multi", bootstrap_tenant_id=None)
    async with SERVICE.build(settings) as parts:
        listeners = [(each.port, each.proxy_headers) for each in parts.listeners]
    assert listeners == [(settings.platform_port, False), (settings.platform_internal_port, True)]


async def test_the_three_background_jobs_are_handed_over_and_each_ends_when_told_to() -> None:
    """Workspace purge, the sign-in watch and the event relay: a job left out of the list runs nowhere, and nothing
    else fails."""
    settings = Settings(tenancy_mode="multi", bootstrap_tenant_id=None)
    stop = asyncio.Event()
    stop.set()
    async with SERVICE.build(settings) as parts:
        assert len(parts.jobs) == 3
        await asyncio.wait_for(asyncio.gather(*(job(stop) for job in parts.jobs)), 10)
