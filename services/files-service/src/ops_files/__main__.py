# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`uv run python -m ops_files`: files-service on settings.files_port (8750). Files go to the local backend under
settings.files_dir until a tenant's storage settings name another target (ops_files.settings)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ops_files.app import create_files_app
from ops_files.models import PurposeLimit, RetentionClass
from ops_files.retention import keep_purging
from ops_files.scanning import EicarScanner
from ops_files.secrets import CredentialCipher
from ops_files.service import FilesConfig
from ops_files.settings import StorageSettings, build_store
from ops_files.store import FilesStore, ReadRequestsStore, SettingsStore, engine_for
from ops_files.store.files import SYSTEM_ROLE, service_outbox
from ops_files.tenant_files import TenantFiles
from ops_files.watch_uses import AgentsWatchUses
from ops_files.watches import WatchChecks, keep_checking
from ops_identity import Auth, ServiceClient, collector_client
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_sources import ToolReader
from ops_storage.local import LocalObjectStore
from ops_store.audit import AUDIT_EVENT, AUDIT_ROUTE, AUDIT_SCOPE
from ops_store.outbox import Poster, relay, run_relay
from ops_store.schema_version import require_current_schema

# Where files_outbox's events go: an audit entry to platform-service's account audit log, every other event (a deleted
# file, a read request, a finished check) to agents-service's /v1/events.
RELAY_ROUTES = {AUDIT_EVENT: ("platform",), "*": ("agents",)}

# The classes files.md 4.4 names for the purposes this slice serves; a retention settings page replaces this list.
RETENTION_CLASSES = (
    RetentionClass(id="standard", name="Standard", days=None),
    RetentionClass(id="chat-90d", name="Chat attachment, 90 days", days=90, purposes=["chat_attachment"]),
    RetentionClass(id="knowledge", name="Knowledge source", days=None, purposes=["knowledge_source"]),
    RetentionClass(
        id="knowledge-snapshot",
        name="Knowledge snapshot or drawing, 30 days after its source lets it go",
        days=30,
        purposes=["knowledge_snapshot", "knowledge_rendition"],
        after_release=True,
    ),
)

# What each purpose accepts until a tenant saves its own limits in Storage settings. A chat attachment is read for the
# agent through documents-service, so it takes only the formats documents-service reads (ops_ingest.reading: the
# format parsers, plus OCR for pictures).
PURPOSE_LIMITS = (
    PurposeLimit(
        purpose="chat_attachment",
        allowed_types=["pdf", "docx", "xlsx", "pptx", "csv", "html", "txt", "md", "png", "jpg", "jpeg"],
        max_size_mb=10,
    ),
    PurposeLimit(purpose="written_picture", allowed_types=["png", "jpg", "jpeg"], max_size_mb=10),
    PurposeLimit(purpose="written_export", allowed_types=["docx", "pptx", "pdf"], max_size_mb=50),
)

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def files_config(settings: Settings) -> FilesConfig:
    environment = "dev" if settings.environment == "dev" else "test" if settings.environment == "test" else "prod"
    return FilesConfig(
        retention_classes=(
            *RETENTION_CLASSES,
            RetentionClass(
                id="written-export",
                name="Downloaded document file",
                days=settings.written_export_keep_days,
                purposes=["written_export"],
            ),
        ),
        default_retention_class="standard",
        limits=PURPOSE_LIMITS,
        environment=environment,
    )


def build(settings: Settings) -> TenantFiles:
    # Signed local:// URLs never leave this process (browsers use the proxy routes), so a per-process key is enough.
    signing_key = os.urandom(32)
    store = LocalObjectStore(settings.files_dir / "objects", signing_key=signing_key)
    config = files_config(settings)
    # Refused here, not in Settings: every service builds Settings, and only files-service scans.
    if settings.files_scanning == "off" and settings.environment != "dev":
        raise ValueError("OPS_FILES_SCANNING=off is for dev only; outside dev name a scanner or the scan hook")
    scanning = {"off": "off", "eicar": "inline", "hook": "hook"}[settings.files_scanning]
    scanner = EicarScanner() if settings.files_scanning == "eicar" else None
    engine = engine_for(settings.database_url)
    storage = StorageSettings(
        SettingsStore(engine),
        CredentialCipher(settings.secrets_key.get_secret_value()),
        build_store(settings.files_dir, signing_key),
        config,
        default_store=store,  # pyright: ignore[reportArgumentType]
        default_proxy=True,
        scanning=settings.files_scanning,
    )
    return TenantFiles(store, FilesStore(engine), config, scanning=scanning, scanner=scanner, settings=storage)  # pyright: ignore[reportArgumentType]


@asynccontextmanager
async def serving(settings: Settings) -> AsyncGenerator[Parts]:
    files = build(settings)
    try:
        yield Parts(listeners=(Listener(app_over(settings, files), settings.files_port),))
    finally:
        await files.engine.dispose()


def app_over(settings: Settings, files: TenantFiles) -> FastAPI:
    # Released knowledge snapshots are deleted once their days pass.
    # A deleted file's file.deleted reaches agents-service, which runs the purge workflow; a read request's event
    # records the run it started on the request, which the console follows.
    agents = ServiceClient.for_settings(settings, service="files", audience="agents", scopes=["events:emit"])
    enrich = ReadRequestsStore(files.engine).record_run
    targets: dict[str, Poster] = {"agents": agents}
    # A change to a watched folder writes its audit entry to the outbox; platform-service's internal port keeps the
    # account's one audit log. On a stack without platform-service the entries wait in the outbox.
    if settings.platform is not None:
        targets["platform"] = ServiceClient.for_settings(
            settings, service="files", audience="platform", scopes=[AUDIT_SCOPE], endpoint="platform_internal"
        )
    events = relay(
        files.engine,
        service_outbox,
        routes=RELAY_ROUTES,
        targets=targets,
        role=SYSTEM_ROLE,
        enrich=enrich,
        team_in_token=frozenset({"platform"}),
        path_by_target={"platform": AUDIT_ROUTE},
    )
    # A watched folder's check reads the source through tools-service with the team's sign-in, as knowledge does.
    tools = ServiceClient.for_settings(settings, service="files", audience="tools", scopes=["tools:view", "tools:run"])
    reader = ToolReader(tools, key_prefix="files")
    # Which workflows use a watch, so Stop watching is refused while one does.
    uses = AgentsWatchUses(
        ServiceClient.for_settings(settings, service="files", audience="agents", scopes=["workflows:view"])
    )
    checks = WatchChecks(files, reader)
    background: list[Callable[[], Coroutine[Any, Any, None]]] = [
        lambda: keep_purging(files),
        lambda: keep_checking(checks),
        lambda: run_relay(events, key="files_relay", stop=asyncio.Event()),
    ]
    return create_files_app(
        files,
        engine=files.engine,
        auth=Auth.from_settings(settings, audience="files"),
        settings=files.settings,
        background=background,
        reader=reader,
        watch_uses=uses,
    )


SERVICE = Service(
    name="files-service",
    build=serving,
    # agents-service reads every file event (file.deleted starts the purge workflow), so files cannot run without it.
    endpoints=lambda settings: (*settings.identity_endpoints, "agents", "tools"),
    keys=("secrets_key",),
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
