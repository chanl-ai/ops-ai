"""Development's start-up in the install's shared scope: with no model configured the fake OpenAI stands in, keyless,
under `default` and an `assistant` alias of its own with no reasoning effort; a change made to the stored default
survives the next start with the same settings."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from ops_models.connection_settings import ModelConnectionSettings
from ops_models.shared_default import SHARED_CONNECTION, write_shared_default
from ops_models.store import ProviderKeyStore, provider_connections
from ops_models.store.tables import model_aliases
from ops_service_kit.credentials import credential_store
from ops_service_kit.settings import Settings
from ops_service_kit.tenancy import SHARED_SCOPE

from .conftest import as_account

FAKE = "http://127.0.0.1:6199/v1"
NAMES = ("OPENAI_API_TYPE", "OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_API_VERSION", "OPENAI_API_REGION")


def _dev(monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, ModelConnectionSettings]:
    for name in (*NAMES, "OPS_PROVIDER_MODEL_ID", "OPS_PROVIDER_KEY_NAME"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings().model_copy(
        update={"environment": "dev", "models_fake_openai_url": FAKE, "prices": {}, "model_provider_keys": {}}
    )
    return settings, ModelConnectionSettings()


async def test_the_fake_serves_default_and_its_own_assistant_alias_with_no_reasoning_effort(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The team assistant ran on `default`, so moving its model moved every agent's; and gpt-5.5 refuses function
    # tools with any reasoning effort on chat completions, so a written effort would refuse every assistant turn.
    engine = create_async_engine(database_url)
    settings, connection = _dev(monkeypatch)
    await write_shared_default(engine, settings, connection, ProviderKeyStore(engine, credential_store(settings)))
    async with as_account(engine, SHARED_SCOPE) as c:
        q = sa.select(model_aliases.c.name, model_aliases.c.provider_id, model_aliases.c.reasoning_effort).where(
            model_aliases.c.name.in_(("default", "assistant")), model_aliases.c.status == "current"
        )
        rows = {r.name: (r.provider_id, r.reasoning_effort) for r in await c.execute(q)}
        base = sa.select(provider_connections.c.base_url).where(provider_connections.c.id == SHARED_CONNECTION)
        assert (await c.execute(base)).scalar_one() == FAKE
    assert rows == {"default": (SHARED_CONNECTION, None), "assistant": (SHARED_CONNECTION, None)}, rows
    await engine.dispose()


async def test_a_restart_with_the_same_settings_keeps_a_change_to_the_stored_default(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The page's change is a change to the stored row; start-up rewrites only when its own settings changed.
    engine = create_async_engine(database_url)
    settings, connection = _dev(monkeypatch)
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, connection, keys)
    moved = "https://api.openai.com/v1"
    async with as_account(engine, SHARED_SCOPE) as c:
        q = provider_connections.update().where(provider_connections.c.id == SHARED_CONNECTION)
        await c.execute(q.values(base_url=moved))
    assert not await write_shared_default(engine, settings, connection, keys)
    async with as_account(engine, SHARED_SCOPE) as c:
        base = sa.select(provider_connections.c.base_url).where(provider_connections.c.id == SHARED_CONNECTION)
        kept = (await c.execute(base)).scalar_one()
        await c.execute(
            provider_connections.update().where(provider_connections.c.id == SHARED_CONNECTION).values(base_url=FAKE)
        )
    assert kept == moved
    await engine.dispose()
