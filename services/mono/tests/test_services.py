"""What each service declares to the shared start, by failure mode: a key no longer required outside dev, so a
service starts on a public default; a schema check dropped, so new code serves on an old database; a seed or a check
that silently stops running; no client for the telemetry collector. Removing any of them from a service's entry point
fails here."""

from __future__ import annotations

import importlib

from ops_mono.__main__ import APART, MODULES
from ops_service_kit.serve import Service

# Per process: the name on its log lines, the keys it refuses to start without outside dev, and whether it checks its
# schema, seeds, and checks configuration of its own.
DECLARED: dict[str, tuple[str, tuple[str, ...], bool, bool, bool]] = {
    "models": ("models-service", ("secrets_key",), True, True, True),
    "platform": ("platform-service", ("secrets_key",), True, True, False),
    "agents": ("agents-service", ("session_token_key",), True, False, False),
    # No database, so no schema, and no key of its own. Its own process in every mode (ops_mono.APART).
    "runner": ("runner-service", (), False, False, False),
    "tools": ("tools-service", ("review_key", "secrets_key"), True, True, False),
    "files": ("files-service", ("secrets_key",), True, False, False),
    "documents": ("documents-service", (), True, False, False),
    "kb": ("kb-service", (), True, True, False),
    "worker": ("agents-worker", ("session_token_key",), True, False, False),
}


def declared(service: Service) -> tuple[str, tuple[str, ...], bool, bool, bool]:
    keys = tuple(sorted(service.keys))
    return service.name, keys, service.schema is not None, service.seed is not None, service.check is not None


def test_every_service_declares_its_keys_schema_seed_and_check() -> None:
    modules = MODULES | {name: module for name, (module, _) in APART.items()}
    services: dict[str, Service] = {name: importlib.import_module(module).SERVICE for name, module in modules.items()}
    assert {name: declared(service) for name, service in services.items()} == DECLARED
    # Each hands the start a client for the telemetry collector: without one it does not start once an address is set.
    assert [name for name, service in services.items() if service.collector is None] == []
