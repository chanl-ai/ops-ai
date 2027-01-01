# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`uv run python -m ops_documents`: documents-service on settings.documents_port (8760). It reads file bytes from
files-service at settings.files_url as the caller's team, and calls models-service with its own key."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ops_documents.agents_client import type_uses
from ops_documents.app import create_documents_app
from ops_documents.document_types import default_document_types
from ops_documents.exports import Exports
from ops_documents.extraction import default_extractor
from ops_documents.files import Files
from ops_documents.picture_reading import picture_reading
from ops_documents.readings import Readings
from ops_documents.renditions import HttpConverter, Renditions
from ops_documents.store import ExportsStore, ReadingsStore, documents_relay, engine_for
from ops_documents.tools_client import plugin_templates
from ops_files_client import FilesClient
from ops_identity import ActingForTokens, Auth, ServiceClient, collector_client, service_signer
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_store.audit import AUDIT_SCOPE
from ops_store.database import Database
from ops_store.outbox import run_relay
from ops_store.schema_version import require_current_schema

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


def _acting_tokens(settings: Settings) -> Callable[[], ActingForTokens]:
    """Tokens to read Files as the person who asked for a download, a new holder each time: platform-service signs
    one once it has checked they are still in the team. In dev mode there is no platform-service to ask, and the token
    carries no roles, so a download is refused there."""
    if settings.auth_mode != "platform":
        signer = service_signer(settings)
        return lambda: ActingForTokens.for_dev(signer, service="documents", audience="files")
    platform = ServiceClient.for_settings(
        settings, service="documents", audience="platform", endpoint="platform_internal"
    )
    return lambda: ActingForTokens.from_platform(platform, audience="files")


def build(settings: Settings, database: Database | None = None) -> FastAPI:
    """The app on its database, files-service and models-service; building it opens no connection."""
    engine = database or engine_for(settings.database_url)
    # files:create stores the PDF a Word file or deck is drawn into (ops_documents.renditions).
    client = FilesClient.from_settings(
        settings, service="documents", scopes=["files:view", "files:create", "files:edit"]
    )
    files = Files(client)
    readings = Readings(files, ReadingsStore(engine), pandoc_timeout_s=settings.documents_pandoc_timeout_s)
    if settings.documents_converter is not None:
        worker = ServiceClient.for_settings(settings, service="documents", audience="documents_converter")
        converter = settings.documents_converter
        readings.renditions = Renditions(
            HttpConverter(worker),
            client,
            redraw_after=timedelta(seconds=converter.redraw_after_s),
            redraw_tries=converter.redraw_tries,
        )
    extractor = default_extractor(files, engine, settings, readings=readings)
    readings.pictures = picture_reading(extractor)
    types = default_document_types(files, engine, settings, extractor)
    background: list[Callable[[], Coroutine[Any, Any, None]]] = []
    # A correction's extraction.corrected reaches agents-service (required at start), which saves the corrected read on
    # the file. Each client takes its endpoint's timeout and retries.
    agents = ServiceClient.for_settings(settings, service="documents", audience="agents", scopes=["events:emit"])
    kb: ServiceClient | None = None
    if settings.kb is not None:
        # A finished reading reaches kb-service, which indexes the knowledge items waiting on it.
        kb = ServiceClient.for_settings(settings, service="documents", audience="kb", scopes=["events:emit"])
    platform: ServiceClient | None = None
    if settings.platform is not None:
        # Who read, corrected or confirmed a document reaches platform-service, which keeps the account's audit log.
        platform = ServiceClient.for_settings(
            settings, service="documents", audience="platform", scopes=[AUDIT_SCOPE], endpoint="platform_internal"
        )
    named = (("agents", agents), ("kb", kb), ("platform", platform))
    targets = {name: client for name, client in named if client is not None}
    if targets:
        outbox = documents_relay(engine, targets)
        background.append(lambda: run_relay(outbox, key="documents_relay", stop=asyncio.Event()))
    exports = Exports(
        ExportsStore(engine),
        client,
        tokens=_acting_tokens(settings),
        jobs=lambda: readings.jobs,
        converter=None if readings.renditions is None else readings.renditions.converter,
        keep_days=settings.written_export_keep_days,
        draw_seconds=settings.written_export_draw_seconds,
        draw_memory=settings.written_export_draw_memory_mb * 1024 * 1024,
    )
    return create_documents_app(
        engine=engine,
        extractor=extractor,
        document_types=types,
        auth=Auth.from_settings(settings, audience="documents"),
        plugin_templates=plugin_templates(settings),
        type_uses=type_uses(settings),
        background=background,
        exports=exports,
    )


@asynccontextmanager
async def serving(settings: Settings) -> AsyncGenerator[Parts]:
    engine = engine_for(settings.database_url)
    try:
        yield Parts(listeners=(Listener(build(settings, engine), settings.documents_port),))
    finally:
        await engine.dispose()


SERVICE = Service(
    name="documents-service",
    build=serving,
    # files-service keeps the bytes it reads; agents-service says which workflows read a document type.
    endpoints=lambda settings: ("agents", "files", *settings.identity_endpoints),
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
