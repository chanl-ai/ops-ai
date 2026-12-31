"""`uv run python -m ops_kb`: kb-service on settings.kb_port (8740)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from ops_identity import Auth, ServiceClient, collector_client
from ops_service_kit.logging import get_logger
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.schema_version import require_current_schema

from .agents import StaticAgents
from .app import _documents_service, create_kb_app  # pyright: ignore[reportPrivateUsage]
from .files import KnowledgeFiles, file_intake, move_files
from .origin import source_team
from .search import HybridRetriever
from .seed import TENANT, seed_demo
from .service import KnowledgeService
from .store import KnowledgeStore, engine_for

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

log = get_logger(__name__)

# Background processes, which stay account-level: the dev demo seed and the start-up move between file stores work
# every team's bases and sources of one tenant.
DEMO_SEED = "background process: the dev demo seed writes the demo knowledge bases"
MOVE_FILES = "background process: the start-up move between file stores repoints every team's sources"


async def _seed(settings: Settings) -> None:
    """The demo's two knowledge bases, in dev only; "used by" is not read while seeding, so no agents call is made."""
    if settings.environment != "dev":
        return
    engine = engine_for(settings.database_url)
    service = KnowledgeService(
        KnowledgeStore(engine),
        file_intake(settings),
        HybridRetriever(engine),
        StaticAgents(),
        readings=_documents_service(settings),
        ocr=settings.kb_ocr,
    )
    try:
        await wait_for_files(settings)
        if settings.files is not None:
            await move_to_files_service(service, KnowledgeFiles(settings.kb_files_dir))
        with isolation.tenant_wide(DEMO_SEED, tenant_id=TENANT):
            await seed_demo(service)
    except Exception:
        # A demo base that cannot be made must not stop the service starting; the log says which and why.
        log.exception("demo_knowledge_seed_failed")
    finally:
        await engine.dispose()


async def move_to_files_service(
    service: KnowledgeService, old: KnowledgeFiles, tenants: list[str] | None = None
) -> None:
    """A stack that kept files in kb-service's own store and now uses files-service: each source's files the old
    store holds are copied into files-service and the source points at the copies, so its documents keep syncing."""
    for tenant in tenants if tenants is not None else await service.store.tenants():
        with isolation.tenant_wide(MOVE_FILES, tenant_id=tenant):
            for s in await service.store.sources(tenant):
                names: dict[str, str] = s.file_names or {}
                moved = await move_files(tenant, source_team(s), list(s.file_ids), names, to=service.files, old=old)
                if moved:
                    await service.store.swap_files(tenant, str(s.id), moved)
                    log.info("kb_files_moved_to_files_service", source=s.id, files=len(moved))


async def wait_for_files(settings: Settings) -> None:
    """The stack starts files-service just before kb-service; the seed uploads through it, so wait up to
    `ready_wait_s`. Each probe gives up after `ready_probe_s`, not the files endpoint's upload timeout, so a
    files-service that accepts and never answers cannot stretch the wait to many times that."""
    if settings.files is None:
        return
    files = ServiceClient.for_settings(settings, service="kb", audience="files")
    deadline = time.monotonic() + settings.ready_wait_s
    try:
        while time.monotonic() < deadline:
            try:
                if (await files.http.get("/health", timeout=settings.ready_probe_s)).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(max(0.0, min(settings.ready_probe_s, deadline - time.monotonic())))
    finally:
        await files.aclose()
    log.warning("files_service_not_ready", url=settings.files.base)


def endpoints(settings: Settings) -> Sequence[str]:
    # agents-service says which agents use a knowledge base and runs the workflows that listen to its events.
    # With platform-service on the stack, its internal port also keeps the audit log of settings changes.
    return ("agents", *(("platform_internal",) if settings.platform is not None else settings.identity_endpoints))


@asynccontextmanager
async def build(settings: Settings) -> AsyncGenerator[Parts]:
    engine = engine_for(settings.database_url)
    try:
        app = create_kb_app(engine, auth=Auth.from_settings(settings, audience="kb"))
        yield Parts(listeners=(Listener(app, settings.kb_port),))
    finally:
        await engine.dispose()


SERVICE = Service(
    name="kb-service",
    build=build,
    endpoints=endpoints,
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
    seed=_seed,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
