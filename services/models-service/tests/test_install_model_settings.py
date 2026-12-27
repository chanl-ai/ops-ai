"""The install's model connection from OPENAI_API_TYPE, OPENAI_API_BASE (or OPENAI_BASE_URL), OPENAI_API_VERSION and
OPENAI_API_REGION, one test per rule: a plain base starts as an OpenAI-compatible endpoint,
Azure needs its endpoint and api-version, the region is optional, an unknown type or a base that is not a URL stops
models-service naming the variable, the old OPENAI_BASE_URL name still works, nothing set changes nothing, a dev restart
rewrites the shared default to what the settings name, and no other service reads any of it."""

from __future__ import annotations

from dataclasses import replace

import pytest
import sqlalchemy as sa
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import create_async_engine

from ops_models import shared_default
from ops_models.__main__ import SERVICE
from ops_models.connection_settings import ModelConnectionSettings
from ops_models.shared_default import SHARED_CONNECTION, install_connection, write_shared_default
from ops_models.store import Aliases, ProviderKeyStore, provider_connections
from ops_models.store.aliases import AliasFields
from ops_models.store.providers import InstallConnection
from ops_service_kit.credentials import credential_store
from ops_service_kit.serve import prepare
from ops_service_kit.settings import Settings
from ops_service_kit.tenancy import SHARED_SCOPE
from ops_store import isolation

from .conftest import as_account

NAMES = ("OPENAI_API_TYPE", "OPENAI_API_BASE", "OPENAI_BASE_URL", "OPENAI_API_VERSION", "OPENAI_API_REGION")
AZURE = {
    "OPENAI_API_TYPE": "azure",
    "OPENAI_API_BASE": "https://contoso-claims.openai.azure.com",
    "OPENAI_API_VERSION": "2024-10-21",
    "OPENAI_API_REGION": "swedencentral",
}


def _env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def _connection(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> InstallConnection | None:
    _env(monkeypatch, env)
    return install_connection(ModelConnectionSettings())


def _settings(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> ModelConnectionSettings:
    _env(monkeypatch, env)
    return ModelConnectionSettings()


def _refused(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], named: str) -> None:
    _env(monkeypatch, env)
    with pytest.raises(ValidationError, match=named):
        ModelConnectionSettings()


def test_a_base_alone_starts_as_an_openai_compatible_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    # vLLM, Ollama, LiteLLM or a gateway: a bearer key at that URL, with stray Azure values beside it ignored.
    vllm = {"OPENAI_API_BASE": "http://10.0.0.7:8000/v1", "OPENAI_API_REGION": "eastus"}
    assert _connection(monkeypatch, vllm) == {
        "type": "openai-compatible",
        "base_url": "http://10.0.0.7:8000/v1",
        # No OPS_PROVIDER_KEY_NAME: the shared default signs in with no key, as the keyless fake on staging needs.
        "key_ref": None,
        "api_version": None,
        "region": None,
    }


def test_the_old_openai_base_url_name_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    got = _connection(monkeypatch, {"OPENAI_BASE_URL": "https://gateway.bank.example/v1"})
    assert got is not None and got["base_url"] == "https://gateway.bank.example/v1"


def test_azure_without_its_endpoint_or_api_version_stops_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _refused(monkeypatch, {k: v for k, v in AZURE.items() if k != "OPENAI_API_BASE"}, "OPENAI_API_BASE")
    _refused(monkeypatch, {k: v for k, v in AZURE.items() if k != "OPENAI_API_VERSION"}, "OPENAI_API_VERSION")
    _refused(monkeypatch, {**AZURE, "OPENAI_API_VERSION": "2024-02-01"}, "OPENAI_API_VERSION")
    _refused(monkeypatch, {**AZURE, "OPENAI_API_BASE": f"{AZURE['OPENAI_API_BASE']}/openai/v1"}, "OPENAI_API_BASE")


def test_the_region_never_stops_start_up(monkeypatch: pytest.MonkeyPatch) -> None:
    # It only flags an answer from elsewhere: missing, or in any spelling, the service starts.
    got = _connection(monkeypatch, {k: v for k, v in AZURE.items() if k != "OPENAI_API_REGION"})
    assert got is not None and (got["type"], got["region"]) == ("azure-openai", None)
    odd = _connection(monkeypatch, {**AZURE, "OPENAI_API_REGION": "eu-west-1"})
    assert odd is not None and odd["region"] == "eu-west-1"


def test_an_unknown_type_or_a_base_that_is_not_a_url_stops_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _refused(monkeypatch, {"OPENAI_API_TYPE": "bedrock"}, "OPENAI_API_TYPE")
    _refused(monkeypatch, {"OPENAI_API_BASE": "api.openai.com"}, "OPENAI_API_BASE")


@pytest.mark.parametrize(
    ("env", "named", "refused"),
    [
        ({"OPENAI_API_BASE": "sk-live-4f9c2d7e81aa"}, "OPENAI_API_BASE", "sk-live-4f9c2d7e81aa"),
        (
            {**AZURE, "OPENAI_API_BASE": "https://reader:hunter2-4f9c@contoso-claims.openai.azure.com/openai"},
            "OPENAI_API_BASE",
            "hunter2-4f9c",
        ),
    ],
    ids=["not-a-url", "azure-endpoint-with-a-password-and-a-path"],
)
def test_a_refused_base_stops_the_start_naming_the_variable_and_never_printing_what_it_held(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], named: str, refused: str
) -> None:
    _env(monkeypatch, env)
    with pytest.raises(SystemExit) as stopped:
        prepare(replace(SERVICE, schema=None))
    said = str(stopped.value)
    assert named in said, said
    assert refused not in said, said
    assert stopped.value.__suppress_context__, "the error it came from holds the value and a traceback would print it"


def test_with_none_set_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _connection(monkeypatch, {}) is None
    openai = _connection(monkeypatch, {"OPENAI_API_TYPE": "openai"})
    assert openai is not None and openai["base_url"] == "https://api.openai.com/v1"


def test_no_other_service_fails_on_them(monkeypatch: pytest.MonkeyPatch) -> None:
    # The shared settings every service loads take no part: values models-service refuses do not stop them.
    _env(monkeypatch, {"OPENAI_API_TYPE": "azure", "OPENAI_API_BASE": "not a url"})
    assert Settings().openai_api_type == "azure"


async def test_a_dev_restart_rewrites_the_shared_default_to_the_azure_resource(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(database_url)
    # The dev stack saves OPENAI_API_KEY as `openai`, so a real provider in dev names that key.
    settings = Settings().model_copy(
        update={
            "environment": "dev",
            "models_fake_openai_url": "http://127.0.0.1:6199/v1",
            "model_provider_keys": {"openai": SecretStr("sk-test")},
        }
    )
    keys = ProviderKeyStore(engine, credential_store(settings))
    await write_shared_default(engine, settings, _settings(monkeypatch, {}), keys)
    assert await write_shared_default(engine, settings, _settings(monkeypatch, AZURE), keys)
    async with as_account(engine, SHARED_SCOPE) as c:
        q = sa.select(provider_connections).where(provider_connections.c.id == SHARED_CONNECTION)
        row = (await c.execute(q)).mappings().one()
    # Back on the fake, as every other test of this database expects the shared default.
    await write_shared_default(engine, settings, _settings(monkeypatch, {}), keys)
    assert (row["type"], row["base_url"], row["api_version"], row["region"], row["key_ref"]) == (
        "azure-openai",
        AZURE["OPENAI_API_BASE"],
        "2024-10-21",
        "swedencentral",
        "openai",
    )
    await engine.dispose()


async def test_a_release_that_adds_a_shared_alias_keeps_the_team_s_default_and_adds_the_new_one(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(database_url)
    settings = Settings().model_copy(
        update={"environment": "dev", "models_fake_openai_url": "http://127.0.0.1:6199/v1", "model_provider_keys": {}}
    )
    keys = ProviderKeyStore(engine, credential_store(settings))
    aliases = Aliases(engine)
    # The install as the release before `extract` wrote it.
    monkeypatch.setattr(shared_default, "SHARED_ALIASES", ("default", "assistant", "builder"))
    await write_shared_default(engine, settings, _settings(monkeypatch, {}), keys)
    with isolation.scope(SHARED_SCOPE, None):
        before = await aliases.current("default")
        assert before is not None
        await aliases.delete("extract")
        edited = AliasFields(
            provider_id=SHARED_CONNECTION,
            model_id="claims-tuned",
            cleared_sensitivity="confidential",
            input_per_million=before.input_per_million,
            output_per_million=before.output_per_million,
        )
        await aliases.add_version("default", edited)
    monkeypatch.undo()
    await write_shared_default(engine, settings, _settings(monkeypatch, {}), keys)
    with isolation.scope(SHARED_SCOPE, None):
        kept, added = await aliases.current("default"), await aliases.current("extract")
        # Back to the model every other test of this database expects.
        await aliases.add_version("default", {**edited, "model_id": before.model_id})
    await engine.dispose()
    assert kept is not None and kept.model_id == "claims-tuned"
    assert added is not None and added.provider_id == SHARED_CONNECTION
