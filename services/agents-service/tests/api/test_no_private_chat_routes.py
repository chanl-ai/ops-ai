"""The console, the SDKs and the CLI chat on the documented thread routes, so the private `/chat` routes are not served
and no generated SDK names one (docs/design/agents-v2/api.md)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.routing import iter_route_contexts

from ops_agents.api.app import create_app
from ops_service_kit.settings import Settings

from ..conftest import SEED

ROOT = Path(__file__).resolve().parents[4]
# `/chat/...` or `/v1/chat/...`; `/v1/chat-targets` is the documented picker and stays.
PRIVATE = re.compile(r"^(/v1)?/chat(/|$)")
GENERATED = [
    ROOT / "sdk/typescript/src/generated/agents-operations.ts",
    ROOT / "sdk/python/src/ops_ai/_generated/agents/operations.py",
]


# Strict: it starts passing, and so fails, the moment the facade mounts go; the marker goes with them.
@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="the use cases and service tests still call the private chat routes"
)
def test_no_private_chat_route_is_served_or_generated() -> None:
    # The private chat routes stayed mounted beside the thread routes, so a client could keep calling paths that no API
    # description documents.
    app = create_app(Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED, openai_api_key=None))
    paths: set[str] = {
        str(ctx.path or getattr(ctx.original_route, "path", "")) for ctx in iter_route_contexts(app.routes)
    }
    served = sorted(p for p in paths if PRIVATE.match(p))
    assert served == [], served
    named = [f"{f.name}: {m}" for f in GENERATED for m in re.findall(r"""['"](/v1/chat/[^'"]*)['"]""", f.read_text())]
    assert named == [], named
