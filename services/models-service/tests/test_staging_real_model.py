"""Staging's shared default model on a real provider, by failure mode, through the real start-up writer
(write_shared_default) and the real settings class:

- the install's chat aliases call the model OPS_PROVIDER_MODEL_ID names, on OpenAI's own endpoint, signed in with a key
  copied at start-up from the environment variable OPS_PROVIDER_KEY_ENV names (a Fly secret on staging);
- a named key variable that is empty stops start-up naming it, rather than leaving chat on a key that is not there;
- a staging database that already holds the embedding alias on the fake's model moves it to the real one, so
  knowledge search embeds with the model it was indexed under;
- naming the fake explicitly (what use cases and walks do) still gives the fake and needs no key."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_models.connection_settings import ModelConnectionSettings
from ops_models.shared_default import SHARED_CONNECTION, write_shared_default
from ops_models.store import ProviderKeyStore, model_aliases, provider_connections
from ops_service_kit.credentials import credential_store
from ops_service_kit.settings import Settings
from ops_service_kit.tenancy import SHARED_SCOPE
from ops_store import isolation

from .conftest import as_account

EMBED = "stg-real-model-embed"
KEY_NAME = "stg-real-model-key"
OWN_VARS = (
    "OPENAI_API_TYPE",
    "OPENAI_API_BASE",
    "OPENAI_BASE_URL",
    "OPENAI_API_KEY",
    "OPS_PROVIDER_MODEL_ID",
    "OPS_PROVIDER_EMBEDDING_MODEL_ID",
    "OPS_PROVIDER_KEY_NAME",
    "OPS_PROVIDER_KEY_ENV",
)
REAL = {
    "OPENAI_API_TYPE": "openai",
    "OPS_PROVIDER_MODEL_ID": "gpt-test-mini",
    "OPS_PROVIDER_KEY_NAME": KEY_NAME,
    "OPS_PROVIDER_KEY_ENV": "OPENAI_API_KEY",
    "OPENAI_API_KEY": "sk-from-the-fly-secret",
}
FAKE = {
    "OPENAI_API_BASE": "http://127.0.0.1:8746/v1",
    "OPS_PROVIDER_MODEL_ID": "fake-chat",
    "OPS_PROVIDER_EMBEDDING_MODEL_ID": "fake-embed",
}


def _connection(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> ModelConnectionSettings:
    for name in OWN_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return ModelConnectionSettings()


def _production() -> Settings:
    return Settings().model_copy(
        update={"environment": "production", "embedding_alias": EMBED, "prices": {}, "public_signup": False}
    )


async def _current(engine: AsyncEngine, name: str) -> str | None:
    async with as_account(engine, SHARED_SCOPE) as c:
        q = sa.select(model_aliases.c.model_id).where(model_aliases.c.name == name, model_aliases.c.status == "current")
        return await c.scalar(q)


@pytest.fixture
async def engine(database_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url)
    yield engine
    # Back to the dev default every other test of this database expects: the fake, with no install embedding alias.
    async with as_account(engine, SHARED_SCOPE) as c:
        await c.execute(sa.delete(model_aliases).where(model_aliases.c.name == EMBED))
        await c.execute(sa.update(provider_connections).values(written_from=None))
    dev = Settings().model_copy(update={"environment": "dev", "models_fake_openai_url": "http://127.0.0.1:6199/v1"})
    await write_shared_default(
        engine, dev, _connection(monkeypatch, {}), ProviderKeyStore(engine, credential_store(dev))
    )
    await engine.dispose()


async def test_start_up_writes_the_chat_aliases_from_env_on_openai_with_the_secret_as_the_key(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails when the model id is anything but the env's, the endpoint is not OpenAI's, or the key is not copied."""
    settings = _production()
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, _connection(monkeypatch, REAL), keys)
    assert [await _current(engine, n) for n in ("default", "assistant", "builder")] == ["gpt-test-mini"] * 3
    async with as_account(engine, SHARED_SCOPE) as c:
        q = sa.select(provider_connections.c.base_url, provider_connections.c.key_ref)
        row = (await c.execute(q.where(provider_connections.c.id == SHARED_CONNECTION))).one()
    assert tuple(row) == ("https://api.openai.com/v1", KEY_NAME)
    with isolation.scope(SHARED_SCOPE, None):
        assert await keys.value(SHARED_SCOPE, KEY_NAME) == "sk-from-the-fly-secret"


def test_a_named_key_variable_that_is_empty_stops_start_up_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails when start-up goes on without the key (chat would then fall back or answer provider_key_missing)."""
    for missing in ({k: v for k, v in REAL.items() if k != "OPENAI_API_KEY"}, {**REAL, "OPENAI_API_KEY": ""}):
        for name in OWN_VARS:
            monkeypatch.delenv(name, raising=False)
        for name, value in missing.items():
            monkeypatch.setenv(name, value)
        with pytest.raises(ValidationError, match=r"OPENAI_API_KEY is not set.*fly secrets set"):
            ModelConnectionSettings()


async def test_moving_staging_from_the_fake_moves_its_embedding_alias_to_the_real_model(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails when the alias written on the fake's model stays, so a real connection is asked for `fake-embed`."""
    settings = _production()
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, _connection(monkeypatch, FAKE), keys)
    assert await _current(engine, EMBED) == "fake-embed"
    await write_shared_default(engine, settings, _connection(monkeypatch, REAL), keys)
    assert await _current(engine, EMBED) == "text-embedding-3-small"


async def test_naming_the_fake_explicitly_still_gives_the_fake_and_needs_no_key(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails when a run that sets the fake's base and model (use cases, walks) is refused or given another model."""
    settings = _production()
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, _connection(monkeypatch, FAKE), keys)
    assert await _current(engine, "default") == "fake-chat"
    async with as_account(engine, SHARED_SCOPE) as c:
        q = sa.select(provider_connections.c.base_url, provider_connections.c.key_ref)
        row = (await c.execute(q.where(provider_connections.c.id == SHARED_CONNECTION))).one()
    assert tuple(row) == ("http://127.0.0.1:8746/v1", None)
