"""`uv run python -m ops_platform`: the public app on settings.platform_port (8710) and the internal app on
settings.platform_internal_port (8711), in one process, both on settings.bind_host. The internal port is never
published: on a host it stays on localhost, in a container only the private network reaches it."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import uvicorn
from pydantic import ValidationError

from ops_email import EmailProviders
from ops_identity import ServiceAuth, ServiceClient, service_verifiers
from ops_service_kit.logging import configure_logging
from ops_service_kit.settings import Settings, require_keys
from ops_store.background import LOCAL as LOCAL_BEATS
from ops_store.background import run as run_background
from ops_store.outbox import run_relay
from ops_store.schema_version import require_current_schema

from .api.app import create_internal_app, create_public_app
from .keys import signer_from
from .seed import seed
from .signin_options import SignInOptions
from .signin_settings import ProviderMetadata
from .signin_watch import SecurityNotices, SignInWatch
from .sso import guarded_get
from .store.holders import HolderStore
from .store.identity import IdentityStore
from .store.lifecycle import LifecycleStore
from .store.relay import SCOPES, platform_relay
from .store.roles import RoleStore
from .store.signin import SignInStore
from .store.workspace import WorkspaceStore
from .tenants import install_account
from .workspace_lifecycle import WorkspacePurge

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


async def serve(settings: Settings) -> None:
    if settings.environment == "dev":
        await seed(
            settings.database_url,
            settings.platform_seed_file,
            security_team=settings.security_team_id,
            everyone_admin=settings.seed_everyone_admin,
            install=install_account(settings),
        )
    store = IdentityStore.open(settings.database_url)
    # The install's own account's Owner alone holds install.manage (roles page, E59); an account seeded or bootstrapped
    # before this boot gains it here. A multi-tenant install with no bootstrap tenant has no install holder.
    if (install := install_account(settings)) is not None:
        await RoleStore(store.db).grant_install_right(install, by="platform-service", request_id="boot")
    # Reset links go out through the configured mail provider; with none, a reset request says it is not set up.
    mail = EmailProviders.from_settings(settings).sender() if settings.mail_provider != "none" else None
    public = create_public_app(
        store,
        signer_from(settings),
        demo_password=settings.platform_demo_password.get_secret_value() if settings.environment == "dev" else None,
        audiences=settings.platform_audiences,
        dev_people=settings.platform_seed_file if settings.environment == "dev" else None,
        sample_teams=settings.platform_sample_teams_dir if settings.environment == "dev" else None,
        cors_origins=settings.cors_origins,
        token_ttl_s=settings.platform_token_ttl_seconds,
        refresh_grace_s=settings.platform_refresh_grace_seconds,
        signin=SignInOptions.from_settings(settings, mail=mail),
    )
    services = ServiceAuth(
        audience="platform",
        verifiers=service_verifiers(settings, "platform"),
        tenant_scoped=False,
        scopes=settings.service_scopes,
    )
    internal = create_internal_app(store, services=services, signer=signer_from(settings))
    servers = [
        uvicorn.Server(
            uvicorn.Config(
                public,
                host=settings.bind_host,
                port=settings.platform_port,
                log_config=None,
                access_log=False,
                # The caller's address is read only through the install's own proxies (client_address).
                proxy_headers=False,
            )
        ),
        uvicorn.Server(
            uvicorn.Config(
                internal,
                host=settings.bind_host,
                port=settings.platform_internal_port,
                log_config=None,
                access_log=False,
            )
        ),
    ]
    # Workspaces closed longer than the restore window are purged here, one copy for the account.
    purge = WorkspacePurge(LifecycleStore(store.db), restore_days=settings.workspace_restore_days)
    stop = asyncio.Event()
    purging = asyncio.create_task(run_background("workspace_lifecycle", purge.once, stop=stop, store=LOCAL_BEATS))
    # SAML providers' certificates: new ones from metadata, and Security admins told before one ends.
    sign = SignInOptions.from_settings(settings, mail=mail)
    signin_store = SignInStore(store.db)
    # Identity providers are outside services: their client is this one, on the sign-in timeout setting.
    http = httpx.AsyncClient(timeout=sign.http_timeout_s)
    watch = SignInWatch(
        signin_store,
        ProviderMetadata(signin_store, lambda url: guarded_get(http, sign.fetch, url)),
        SecurityNotices(signin_store, HolderStore(store.db), WorkspaceStore(store.db), mail, settings.console_url),
    )
    watching = asyncio.create_task(run_background("signin_watch", watch.once, stop=stop, store=LOCAL_BEATS))
    # Events other services act on (store/relay.py) go to each one this install runs; with no address for a service,
    # its events are delivered by doing nothing.
    clients = {
        name: ServiceClient.for_settings(settings, service="platform", audience=name, scopes=scopes)
        for name, scopes in SCOPES.items()
        if getattr(settings, name) is not None
    }
    relaying = asyncio.create_task(run_relay(platform_relay(store.db.engine, clients), key="platform_relay", stop=stop))
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        stop.set()
        await purging
        await watching
        await relaying
        await http.aclose()
        await store.close()


def main() -> None:
    configure_logging(service="platform-service")
    try:
        settings = Settings()
    except ValidationError as e:
        # A reserved bootstrap tenant id among them: the start stops naming the setting rather than with a traceback.
        raise SystemExit(f"platform-service: {'; '.join(str(err['msg']) for err in e.errors())}") from e
    # agents-service says what a team still runs before the team is deleted or its workspace closed.
    # The services whose jobs are listed at /v1/jobs are asked there as the person.
    settings.require(*dict.fromkeys(["agents", *settings.jobs_owners]))
    # Saved AI Risk projects each get a knowledge base in kb-service, made as the person who creates the project, and
    # every drafted risk and Ask is answered there; with the area on and no address, the platform refuses to start.
    if settings.risk_source == "stored" and settings.feature_flags.on("risk_area"):
        settings.require("kb")
    # The workspaces' sign-in secrets are sealed under it (store/signin_secrets.py).
    require_keys(settings, "secrets_key")
    require_current_schema(settings.database_url, MIGRATIONS)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
