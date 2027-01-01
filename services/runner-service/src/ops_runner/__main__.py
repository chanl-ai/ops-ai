"""`uv run python -m ops_runner`: runner-service on settings.runner_port (8770)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from ops_identity import ServiceClient, collector_client
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings

from .app import create_runner_app
from .fetch import compiled_dir, wasm_path
from .wasm import WasmPython


@asynccontextmanager
async def build(settings: Settings) -> AsyncGenerator[Parts]:
    runtime = WasmPython(
        wasm_path(settings),
        sha256=settings.runner_wasm_sha256,
        compiled_dir=compiled_dir(settings),
        waits=settings.runner_waits,
    )
    # Each call names the run's tenant and team itself; tools-service decides it as the caller its call token names.
    tools = ServiceClient.for_settings(settings, service="runner", audience="tools", scopes=["tools:run"])
    app = create_runner_app(runtime, settings=settings, tools=tools)
    yield Parts(listeners=(Listener(app, settings.runner_port),))


SERVICE = Service(
    name="runner-service",
    build=build,
    # Every `ops.call` goes back to tools-service, so a runner without its address cannot answer one.
    endpoints=lambda settings: (*settings.identity_endpoints, "tools"),
    collector=collector_client,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
