"""The install's embedding alias, written at start-up outside development, by failure mode: an install with a chat
model and no embedding alias embeds nothing, so knowledge search by meaning never runs; an unpriced alias is refused
under kb-service's daily cap (no_price); a restart that overwrote an admin's change to the alias would undo it; an Azure
install has no model id to guess, so it writes nothing until OPS_PROVIDER_EMBEDDING_MODEL_ID names its deployment."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_models.connection_settings import ModelConnectionSettings
from ops_models.shared_default import write_shared_default
from ops_models.store import ProviderKeyStore, model_aliases, provider_connections
from ops_service_kit.credentials import credential_store
from ops_service_kit.settings import Settings
from ops_service_kit.tenancy import SHARED_SCOPE

from .conftest import as_account

ALIAS = "install-embed-check"
CONNECTION_ENV = ("OPENAI_API_TYPE", "OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_API_VERSION", "OPENAI_API_REGION")
OPENAI = {"OPENAI_API_TYPE": "openai", "OPS_PROVIDER_MODEL_ID": "gpt-4.1-mini"}
AZURE = {
    "OPENAI_API_TYPE": "azure",
    "OPENAI_API_BASE": "https://contoso-claims.openai.azure.com",
    "OPENAI_API_VERSION": "2024-10-21",
}


def _connection(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> ModelConnectionSettings:
    for name in (*CONNECTION_ENV, "OPS_PROVIDER_MODEL_ID", "OPS_PROVIDER_EMBEDDING_MODEL_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return ModelConnectionSettings()


async def _embedding_rows(engine: AsyncEngine) -> list[sa.RowMapping]:
    async with as_account(engine, SHARED_SCOPE) as c:
        q = sa.select(model_aliases).where(model_aliases.c.name == ALIAS).order_by(model_aliases.c.version)
        return list((await c.execute(q)).mappings().all())


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url)
    yield engine
    # Back to the shared default every other test of this database expects: the fake, with no install alias.
    async with as_account(engine, SHARED_SCOPE) as c:
        await c.execute(sa.delete(model_aliases).where(model_aliases.c.name == ALIAS))
        await c.execute(sa.update(provider_connections).values(written_from=None))
    await engine.dispose()


def _production() -> Settings:
    return Settings().model_copy(
        update={"environment": "production", "embedding_alias": ALIAS, "prices": {}, "public_signup": False}
    )


async def test_an_openai_install_gets_a_priced_embedding_alias_and_a_restart_keeps_an_admins_change(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _production()
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, _connection(monkeypatch, OPENAI), keys)
    rows = await _embedding_rows(engine)
    assert [(r["kind"], r["model_id"], r["status"]) for r in rows] == [
        ("embedding", "text-embedding-3-small", "current")
    ], rows
    assert float(rows[0]["input_per_million"]) > 0, "priced from the catalog, so kb-service's daily cap admits it"

    # An admin points the alias at another model; the same settings at the next start leave it as the admin left it.
    async with as_account(engine, SHARED_SCOPE) as c:
        await c.execute(
            sa.update(model_aliases).where(model_aliases.c.name == ALIAS).values(model_id="text-embedding-3-large")
        )
    await write_shared_default(engine, settings, _connection(monkeypatch, OPENAI), keys)
    assert [r["model_id"] for r in await _embedding_rows(engine)] == ["text-embedding-3-large"]


async def test_an_azure_install_writes_one_only_once_its_deployment_is_named(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _production()
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, _connection(monkeypatch, AZURE), keys)
    assert await _embedding_rows(engine) == [], "no model id is guessed for an Azure deployment"
    named = {**AZURE, "OPS_PROVIDER_EMBEDDING_MODEL_ID": "text-embedding-3-small"}
    await write_shared_default(engine, settings, _connection(monkeypatch, named), keys)
    assert [(r["kind"], r["model_id"]) for r in await _embedding_rows(engine)] == [
        ("embedding", "text-embedding-3-small")
    ]
