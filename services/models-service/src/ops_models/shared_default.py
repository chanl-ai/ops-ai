"""The install's shared default model (ops_service_kit.tenancy.SHARED_SCOPE): who may act on it, where it lives, and
what start-up writes there.

Start-up writes the shared connection and the aliases `default` and `assistant` from the install's settings
(OPENAI_API_*, OPS_PROVIDER_MODEL_ID, OPS_PROVIDER_KEY_NAME and the OPS_PRICES entries of the two aliases, each
`{"input", "output"}` per million tokens with an optional `"cachedInput"` and `"cacheWrite"`) when no
shared connection exists or those settings differ from the ones it last wrote (`written_from`); otherwise it leaves the
stored default alone, so a change made on the page survives restarts. With a key name and no shared key of that name,
it copies the install account's saved key into the shared scope. In development the shared scope also holds the
scripted connection and its bank aliases, and the fake OpenAI stands in when no model is configured. With public
sign-up on, no shared default is offered and nothing is written."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import NotRequired

from pydantic import JsonValue

from ops_identity.fastapi import DEV_TENANT
from ops_service_kit.ids import now_iso
from ops_service_kit.logging import get_logger
from ops_service_kit.settings import Settings, shared_default_on
from ops_service_kit.tenancy import SHARED_SCOPE
from ops_store import isolation
from ops_store.database import Database

from .cache_prices import CachedPriceAboveInput, CachePrices, cache_prices
from .catalog import Catalog
from .connection_settings import ModelConnectionSettings
from .providers import ADAPTERS
from .registry import BUILTIN, load_registry
from .store import Aliases, ProviderKeyStore, Providers
from .store.aliases import AliasFields, AliasRow
from .store.audit import SharedAudit
from .store.providers import InstallConnection, NewProvider

log = get_logger(__name__)

# The shared scope's rows. A connection id is unique across the install, so these differ from any account's ids.
SHARED_CONNECTION = "prov_install_default"
SHARED_CONNECTION_NAME = "install-default"
SHARED_SCRIPTED = "prov_install_scripted"
# `builder` is the chat builder's drafter (agents-service OPS_AGENTS_BUILDER_ALIAS); without it drafting answers 503.
# `extract` reads page pictures and forms for the knowledge steps; without it those calls answer 404.
SHARED_ALIASES = ("default", "assistant", "builder", "extract")
# The aliases whose prices `written_from` covers. Fixed: an alias added to SHARED_ALIASES would change the digest of
# every install, and the next start would then write a new version of each shared alias over a team's own model. An
# alias outside this set is created when missing and otherwise left alone.
DIGEST_ALIASES = ("default", "assistant", "builder")
# Who start-up's audit entries name.
STARTUP_ACTOR = "models-service start-up"
# OpenAI's own endpoint, for OPENAI_API_TYPE=openai with no OPENAI_API_BASE.
OPENAI_URL = "https://api.openai.com/v1"
# The key name the dev stack saves OPENAI_API_KEY under (scripts/stack.sh, OPS_MODEL_PROVIDER_KEYS).
DEV_KEY_NAME = "openai"
# Development's scripted aliases: alias -> (kind, model id, cleared sensitivity, input and output price per million).
DEV_ALIASES: dict[str, tuple[str, str, str, str, str]] = {
    "bank-standard": ("chat", "scripted-standard", "confidential", "1.25", "10"),
    "bank-reasoning": ("chat", "scripted-reasoning", "internal", "5", "20"),
    "bank-embed": ("embedding", "scripted-embed", "confidential", "0.10", "0"),
}
# The embedding model an OpenAI connection's embedding alias calls when OPS_PROVIDER_EMBEDDING_MODEL_ID names none.
OPENAI_EMBEDDING = "text-embedding-3-small"
# Development's price for `default` and `assistant` when OPS_PRICES names neither: a dev key's caps then still spend.
DEV_PRICE = ("1.25", "10")


def install_account(settings: Settings) -> str | None:
    """The install's own account, where the install right is held and the shared scope's audit entries go: the
    bootstrap tenant in either mode, else the development tenant on a single-tenant install; None on a multi-tenant
    install with no bootstrap tenant. The same rule as ops_platform.tenants.install_account, which models-service
    cannot import."""
    if settings.bootstrap_tenant_id:
        return settings.bootstrap_tenant_id
    return DEV_TENANT if settings.tenancy_mode == "single" else None


def install_connection(connection: ModelConnectionSettings) -> InstallConnection | None:
    """The shared connection's fields from the install's model settings, or None when neither OPENAI_API_TYPE nor
    OPENAI_API_BASE is set. A base with no type is an OpenAI-compatible endpoint; no key name is a keyless endpoint.
    The settings class has already refused a combination that cannot work."""
    if connection.openai_api_type is None and connection.openai_api_base is None:
        return None
    if connection.openai_api_type == "azure":
        return {
            "type": "azure-openai",
            "base_url": connection.openai_api_base,
            "api_version": connection.openai_api_version,
            "region": connection.openai_api_region,
            "key_ref": connection.provider_key_name,
        }
    return {
        "type": "openai-compatible",
        "base_url": connection.openai_api_base or OPENAI_URL,
        "api_version": None,
        "region": None,
        "key_ref": connection.provider_key_name,
    }


class _Digested(InstallConnection):
    """What `SharedDefault.digest` covers. A key added here that every install holds changes every install's digest."""

    model_id: str | None
    # Input and output price by alias.
    prices: dict[str, list[str]]
    # Cached read and cache write price by alias, for the aliases whose entry gives one.
    cache_prices: NotRequired[dict[str, list[str | None]]]


@dataclass(frozen=True)
class SharedDefault:
    """What start-up writes in the shared scope: the connection, and each alias's model and prices."""

    connection: InstallConnection
    model_id: str | None
    prices: dict[str, tuple[Decimal, Decimal]]
    # The aliases whose OPS_PRICES entry gives a cache price.
    cache: dict[str, CachePrices] = field(default_factory=dict[str, CachePrices])

    def digest(self) -> str:
        """The digest `written_from` holds: equal settings give the same digest on every start."""
        given: _Digested = {
            **self.connection,
            "model_id": self.model_id,
            "prices": {k: [str(i), str(o)] for k, (i, o) in sorted(self.prices.items()) if k in DIGEST_ALIASES},
        }
        cache: dict[str, list[str | None]] = {
            k: [None if p is None else str(p) for p in (c.cached_input, c.cache_write)]
            for k, c in sorted(self.cache.items())
            if k in DIGEST_ALIASES
        }
        if cache:
            # Its own key, and only when an entry gives a cache price: settings that give none digest as they did
            # without it, so the next start of such an install writes no new alias version.
            given["cache_prices"] = cache
        return hashlib.sha256(json.dumps(given, sort_keys=True).encode()).hexdigest()


def wanted(settings: Settings, connection: ModelConnectionSettings) -> SharedDefault | None:
    """The shared default today's settings describe; None when they name no model. In development the fake OpenAI
    (OPS_MODELS_FAKE_OPENAI_URL) stands in, keyless, and a real provider's key is the dev stack's `openai`."""
    dev = settings.environment == "dev"
    found = install_connection(connection)
    if found is not None and dev and found["key_ref"] is None and DEV_KEY_NAME in settings.model_provider_keys:
        found["key_ref"] = DEV_KEY_NAME
    if found is None and dev and settings.models_fake_openai_url:
        found = InstallConnection(
            type="openai-compatible",
            base_url=settings.models_fake_openai_url,
            api_version=None,
            region=None,
            key_ref=None,
        )
    if found is None:
        return None
    for alias, key in settings.unread_price_keys():
        # A slip such as cachedInputPerMillion would otherwise price nothing, in silence.
        log.warning("ops_prices_unknown_key", alias=alias, key=key)
    prices: dict[str, tuple[Decimal, Decimal]] = {}
    cache: dict[str, CachePrices] = {}
    for name in SHARED_ALIASES:
        # Every shared alias runs on the one shared model, so one priced only as `default` costs what default does.
        entry = settings.prices.get(name) or settings.prices.get("default")
        if entry is not None:
            prices[name] = (Decimal(entry.get("input", "0")), Decimal(entry.get("output", "0")))
            if (given := _entry_cache(entry)) != CachePrices():
                cache[name] = given
        elif dev and not settings.prices:
            prices[name] = (Decimal(DEV_PRICE[0]), Decimal(DEV_PRICE[1]))
        else:
            # Unpriced: a call under any spend cap is refused (no_price) rather than counted as free.
            prices[name] = (Decimal(0), Decimal(0))
    return SharedDefault(found, connection.provider_model_id, prices, cache)


async def write_shared_default(
    db: Database, settings: Settings, connection: ModelConnectionSettings, keys: ProviderKeyStore
) -> bool:
    """Writes the shared default when none exists or today's settings differ from the ones last written; True when it
    wrote. In its own store, with no API call."""
    if not shared_default_on(settings):
        return False
    providers, aliases = Providers(db), Aliases(db)
    if settings.environment == "dev":
        await _dev_scripted(providers, aliases)
    shared = wanted(settings, connection)
    if shared is None:
        return False
    wrote = await _write_connection(db, settings, shared, keys)
    await sync_env_key(db, settings, connection, keys)
    await write_embedding_alias(db, settings, connection, shared, moved=wrote)
    return wrote


async def _write_connection(db: Database, settings: Settings, shared: SharedDefault, keys: ProviderKeyStore) -> bool:
    """The shared connection and chat aliases, when today's settings differ from the ones last written."""
    providers, aliases = Providers(db), Aliases(db)
    digest = shared.digest()
    with isolation.scope(SHARED_SCOPE, None):
        exists, last = await providers.written_from(SHARED_CONNECTION)
        if exists and last == digest:
            async with isolation.request_transaction():
                for name in SHARED_ALIASES:
                    await aliases.create(name, "chat", _alias_fields(shared, name))
            return False
        async with isolation.request_transaction():
            if not exists:
                c = shared.connection
                await providers.ensure(
                    NewProvider(
                        id=SHARED_CONNECTION,
                        name=SHARED_CONNECTION_NAME,
                        type=c["type"],
                        base_url=c["base_url"],
                        key_ref=c["key_ref"],
                        api_version=c["api_version"],
                        region=c["region"],
                        created_at=now_iso(),
                    )
                )
            await providers.rewrite(SHARED_CONNECTION, shared.connection, written_from=digest)
            for name in SHARED_ALIASES:
                fields = _alias_fields(shared, name, await aliases.current(name))
                if await aliases.create(name, "chat", fields) is False:
                    await aliases.add_version(name, fields)
            await _audit(
                db,
                settings,
                action="shared_default.written",
                target=SHARED_CONNECTION,
                summary="Start-up wrote the install's shared default model from its settings",
                detail={"aliases": list[JsonValue](SHARED_ALIASES), "type": shared.connection["type"]},
            )
    log.info("shared_default_written", connection=SHARED_CONNECTION, created=not exists)
    key_name = shared.connection["key_ref"]
    if key_name:
        await adopt_key(db, settings, keys, key_name)
    return True


def _entry_cache(entry: dict[str, str] | None) -> CachePrices:
    """The cache prices an OPS_PRICES entry gives."""
    read, written = (entry or {}).get("cachedInput"), (entry or {}).get("cacheWrite")
    return CachePrices(*(None if p is None else Decimal(p) for p in (read, written)))


def _alias_fields(shared: SharedDefault, name: str, serving: AliasRow | None = None) -> AliasFields:
    """The version start-up writes for a shared alias; `serving` is the version it replaces, when there is one."""
    price_in, price_out = shared.prices[name]
    model_id = shared.model_id or name
    cache = _settled(name, model_id, price_in, shared.cache.get(name, CachePrices()), serving)
    return AliasFields(
        provider_id=SHARED_CONNECTION,
        model_id=model_id,
        cleared_sensitivity="confidential",
        input_per_million=price_in,
        output_per_million=price_out,
        cached_input_per_million=cache.cached_input,
        cache_write_per_million=cache.cache_write,
    )


def _settled(name: str, model_id: str, price_in: Decimal, given: CachePrices, serving: AliasRow | None) -> CachePrices:
    """The cache prices start-up writes on a version of `name`, by the rule every writer uses (`cache_prices`): the
    settings' price when the entry gives one, else the price `serving` holds when it is on the same model, else none.
    A version start-up writes for another reason (a new key name, another price) so keeps a price an admin set."""
    held = (
        None
        if serving is None
        else (serving.model_id, CachePrices(serving.cached_input_per_million, serving.cache_write_per_million))
    )
    try:
        return cache_prices(model_id, price_in, given, serving=held, listed=False)
    except CachedPriceAboveInput as e:
        # Start-up has no caller to refuse: the alias is written without the cached price, which prices those tokens
        # as input, and the log names the entry to correct. The cache write price is settled as it is elsewhere.
        log.warning("shared_default_cached_price_left_out", alias=name, why=str(e))
        kept = held[1].cache_write if held is not None and held[0] == model_id else None
        return CachePrices(None, given.cache_write if given.cache_write is not None else kept)


def embedding_model(connection: ModelConnectionSettings, catalog_id: str | None) -> str | None:
    """The model the install's embedding alias calls: the one named, else OpenAI's own for a connection to OpenAI. Any
    other endpoint (an Azure resource, a gateway, the fake) names its own, since its model names cannot be guessed."""
    if connection.provider_embedding_model_id:
        return connection.provider_embedding_model_id
    return OPENAI_EMBEDDING if catalog_id == "openai" else None


def embedding_price(settings: Settings, catalog_id: str | None, model_id: str) -> tuple[Decimal, Decimal]:
    """OPS_PRICES' entry for the alias, else the catalog's list price for the model; (0, 0) for neither, which a
    spend cap refuses (no_price) rather than counts as free."""
    entry = settings.prices.get(settings.embedding_alias)
    if entry is not None:
        return Decimal(entry.get("input", "0")), Decimal(entry.get("output", "0"))
    listed = Catalog.load().embedding(catalog_id, model_id)
    return (Decimal(str(listed.input_per_million)), Decimal(0)) if listed else (Decimal(0), Decimal(0))


async def write_embedding_alias(
    db: Database, settings: Settings, connection: ModelConnectionSettings, shared: SharedDefault, *, moved: bool = False
) -> bool:
    """The install's embedding alias (OPS_EMBEDDING_ALIAS) on the shared connection, when no alias of that name is
    stored; True when it wrote. Without it kb-service embeds nothing and knowledge search never runs by meaning. A
    stored alias changes only when `moved` (the connection's settings just changed) and it still names another model
    than the settings do, so an admin's new version survives restarts, and development's scripted one stays."""
    registry = load_registry(ADAPTERS, BUILTIN, settings.models_provider_registry_extra)
    catalog_id = registry.catalog_for(shared.connection["type"], shared.connection["base_url"])
    model = embedding_model(connection, catalog_id)
    if model is None:
        log.info(
            "shared_embedding_alias_skipped", alias=settings.embedding_alias, why="OPS_PROVIDER_EMBEDDING_MODEL_ID"
        )
        return False
    price_in, price_out = embedding_price(settings, catalog_id, model)
    # No cache price: an embedding has none, and this alias gets a version only when it is new or its model
    # changed, where the rule of `cache_prices` keeps none either.
    fields = AliasFields(
        provider_id=SHARED_CONNECTION,
        model_id=model,
        cleared_sensitivity="confidential",
        input_per_million=price_in,
        output_per_million=price_out,
    )
    with isolation.scope(SHARED_SCOPE, None):
        async with isolation.request_transaction():
            aliases = Aliases(db)
            if not await aliases.create(settings.embedding_alias, "embedding", fields):
                # The connection now points elsewhere (the fake to OpenAI): an alias still on the old model would ask
                # the new endpoint for a model it lacks.
                current = await aliases.current(settings.embedding_alias) if moved else None
                if current is None or current.model_id == model:
                    return False
                await aliases.add_version(settings.embedding_alias, fields)
            await _audit(
                db,
                settings,
                action="shared_default.written",
                target=SHARED_CONNECTION,
                summary=f"Start-up wrote the install's embedding alias {settings.embedding_alias} ({model})",
                detail={"aliases": [settings.embedding_alias], "model": model},
            )
    log.info("shared_embedding_alias_written", alias=settings.embedding_alias, model=model, priced=bool(price_in))
    return True


async def sync_env_key(
    db: Database, settings: Settings, connection: ModelConnectionSettings, keys: ProviderKeyStore
) -> bool:
    """Saves the key the variable named by OPS_PROVIDER_KEY_ENV holds as the shared scope's key OPS_PROVIDER_KEY_NAME
    when the stored one differs, so a rotated secret takes effect at the next start. True when it saved."""
    value, name = connection.env_key(), connection.provider_key_name
    if value is None or name is None:
        return False
    with isolation.scope(SHARED_SCOPE, None):
        if await keys.value(SHARED_SCOPE, name) == value:
            return False
        async with isolation.request_transaction():
            await keys.save(SHARED_SCOPE, name, value, by=STARTUP_ACTOR)
            await _audit(
                db,
                settings,
                action="shared_default.key_adopted",
                target=name,
                summary=f"Start-up saved the provider key {name} from the {connection.provider_key_env} secret",
                detail={"key": name},
            )
    log.info("shared_default_key_from_env", key=name)
    return True


async def adopt_key(db: Database, settings: Settings, keys: ProviderKeyStore, name: str) -> bool:
    """Copies the install account's saved key `name` into the shared scope when the shared scope has none of that
    name. The value is unsealed in the account and sealed anew: the tenant and name are the cipher's associated data,
    so the stored value cannot be copied as it is. True when it copied."""
    account = install_account(settings)
    if account is None:
        return False
    with isolation.scope(SHARED_SCOPE, None):
        if await keys.value(SHARED_SCOPE, name) is not None:
            return False
    with isolation.scope(account, None):
        value = await keys.value(account, name)
    if value is None:
        return False
    with isolation.scope(SHARED_SCOPE, None):
        async with isolation.request_transaction():
            await keys.save(SHARED_SCOPE, name, value, by=STARTUP_ACTOR)
            await _audit(
                db,
                settings,
                action="shared_default.key_adopted",
                target=name,
                summary=f"Start-up copied the install account's provider key {name} to the shared default model",
                detail={"key": name},
            )
    log.info("shared_default_key_adopted", key=name)
    return True


async def _audit(
    db: Database, settings: Settings, *, action: str, target: str, summary: str, detail: dict[str, JsonValue]
) -> None:
    """Start-up's entry in the install account's audit log, under its Security team; none, with a log line, on an
    install with no install account."""
    account = install_account(settings)
    if account is None:
        log.info("shared_default_audit_skipped", action=action, why="no install account")
        return
    await SharedAudit(db).record(
        account=account,
        team=settings.security_team_id,
        actor=STARTUP_ACTOR,
        action=action,
        target_kind="model_connection" if action == "shared_default.written" else "provider_key",
        target_id=target,
        summary=summary,
        detail=detail,
    )


async def _dev_scripted(providers: Providers, aliases: Aliases) -> None:
    """Development's scripted connection and bank aliases in the shared scope, so every dev account can call them;
    rows that exist are left alone."""
    with isolation.scope(SHARED_SCOPE, None):
        await providers.ensure(
            {
                "id": SHARED_SCRIPTED,
                "name": "scripted",
                "type": "scripted",
                "base_url": None,
                "key_ref": None,
                "created_at": now_iso(),
            }
        )
        for name, (kind, model, ceiling, price_in, price_out) in DEV_ALIASES.items():
            await aliases.create(
                name,
                kind,
                AliasFields(
                    provider_id=SHARED_SCRIPTED,
                    model_id=model,
                    cleared_sensitivity=ceiling,
                    input_per_million=Decimal(price_in),
                    output_per_million=Decimal(price_out),
                ),
            )
