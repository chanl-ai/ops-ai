"""What agents-service hands the shared start: its listener must not take a caller's address from a header."""

from __future__ import annotations

from ops_agents.api.__main__ import SERVICE
from ops_service_kit.settings import Settings


async def test_the_listener_reads_no_forwarded_address() -> None:
    async with SERVICE.build(Settings()) as parts:
        listeners = [(each.port, each.proxy_headers) for each in parts.listeners]
    assert listeners == [(Settings().port, False)]
