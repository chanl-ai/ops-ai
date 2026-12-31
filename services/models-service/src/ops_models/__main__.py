"""`uv run python -m ops_models`: models-service on settings.models_port (8730), with the install's shared default
model written from its settings, and seeded in development."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from ops_identity import Auth, collector_client
from ops_service_kit.credentials import credential_store
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_store.database import open_database
from ops_store.schema_version import require_current_schema

from .app import create_models_app
from .connection_settings import ModelConnectionSettings
from .providers import litellm_module
from .seed import seed
from .shared_default import write_shared_default
from .store import ProviderKeyStore

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


async def _start(settings: Settings) -> None:
    """Seeds development's keys and writes the install's shared default, on a pool closed before serving."""
    engine = open_database(settings.database_url)
    try:
        if settings.environment == "dev":
            await seed(engine, kb_daily_cap=settings.kb_ai_daily_cap)
        keys = ProviderKeyStore(engine, credential_store(settings))
        await write_shared_default(engine, settings, ModelConnectionSettings(), keys)
    finally:
        await engine.dispose()


def dev_provider_keys(settings: Settings) -> dict[str, str]:
    """The dev stack's provider keys from settings, behind the ones an account admin saves. Outside dev a key still in
    settings stops start-up, naming the key to save on Settings > Model providers instead."""
    in_settings = {k: v.get_secret_value() for k, v in settings.model_provider_keys.items()}
    if in_settings and settings.environment != "dev":
        names = ", ".join(sorted(in_settings))
        raise SystemExit(
            f"Model provider keys are saved on Settings > Model providers: add {names} there and unset "
            "OPS_MODEL_PROVIDER_KEYS."
        )
    return in_settings


def check(settings: Settings) -> None:
    # The install's model connection: a value that cannot work stops models-service here, naming the variable.
    ModelConnectionSettings()
    dev_provider_keys(settings)
    # Loaded here, before any event loop runs: its import takes seconds, and in a process that runs several services
    # the loop it would hold is every service's.
    litellm_module()


@asynccontextmanager
async def build(settings: Settings) -> AsyncGenerator[Parts]:
    engine = open_database(settings.database_url)
    try:
        app = create_models_app(
            engine,
            auth=Auth.from_settings(settings, audience="models"),
            provider_secrets=dev_provider_keys(settings),
            overlap_seconds=settings.model_key_overlap_seconds,
        )
        yield Parts(listeners=(Listener(app, settings.models_port),))
    finally:
        await engine.dispose()


SERVICE = Service(
    name="models-service",
    build=build,
    endpoints=lambda settings: settings.identity_endpoints,
    check=check,
    # Provider keys are sealed with it: the public dev default would let anyone with the database read them.
    keys=("secrets_key",),
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
    seed=_start,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
