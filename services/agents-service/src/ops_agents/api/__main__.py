"""`python -m ops_agents.api`: builds Settings once at boot (a bad value stops the process) and serves."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from ops_identity import collector_client
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_store.schema_version import require_current_schema

from .app import create_app

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"


@asynccontextmanager
async def build(settings: Settings) -> AsyncGenerator[Parts]:
    # The app's lifespan opens the runtime and seeds it, and closes its database on the way out. The caller's address
    # is read only through the install's own proxies (client_address).
    yield Parts(listeners=(Listener(create_app(settings), settings.port, proxy_headers=False),))


SERVICE = Service(
    name="agents-service",
    build=build,
    endpoints=lambda settings: settings.identity_endpoints,
    keys=("session_token_key",),
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
