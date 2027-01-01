"""A Viewer who can sync, refresh or retry a source spends the team's ingestion budget and changes what agents answer
from. Each is refused with 403 over HTTP, through the Python SDK and through the command line, against one served app
and with tokens minted as platform-service mints them."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from ops_ai import OpsAI
from ops_ai.errors import OpsError
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_policy import mint
from ops_service_kit.settings import Settings

from .test_bases_and_sources import data
from .test_ownership import PLATFORM, _jwks, _no_keys  # pyright: ignore[reportPrivateUsage]

TEAM = "team_ops"
RAVI, JAMES = "ravi@harborpine.example", "james@harborpine.example"


def _token(tenant: str, email: str, role: str) -> str:
    claims = {
        "sub": f"usr_{email.split('@', maxsplit=1)[0]}", "email": email, "name": email, "kind": "person",
        "security_team": "team_security", "aud": ["kb"], "tenant_id": tenant, "team_ids": [TEAM],
        "roles": {TEAM: role}, "auth_method": "session",
    }  # fmt: skip
    return mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)


@asynccontextmanager
async def served(engine: AsyncEngine, tmp_path: Path) -> AsyncGenerator[str]:
    auth = Auth(
        Identity(audience="kb", jwks=_jwks, introspect=_no_keys, key_cache_s=0),
        ServiceAuth(audience="kb", verifiers=service_verifiers(Settings(), "kb")),
    )
    app = create_kb_app(engine, auth=auth, files=KnowledgeFiles(tmp_path), agents=StaticAgents())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning"))
    running = asyncio.create_task(server.serve())
    try:
        while not server.started:
            assert not running.done(), "the server did not start"
            await asyncio.sleep(0.02)
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await running


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Team-Id": TEAM}


async def test_a_viewer_cannot_sync_refresh_or_retry_over_http_the_sdk_or_the_cli(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This app runs no job worker, so the builder's control syncs are answered queued rather than waited for.
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    viewer, builder = _token(tenant, RAVI, "viewer"), _token(tenant, JAMES, "builder")
    async with served(engine, tmp_path) as url:
        async with httpx.AsyncClient(base_url=url, headers=_headers(builder)) as james:
            made = {"name": "Branch manual", "owner": JAMES}
            kb = data(await james.post("/v1/knowledge-bases", json=made), 201)["id"]
            made = {"type": "file", "name": "Branch PDFs", "collection": "Branch", "kbIds": [kb]}
            source = data(await james.post("/v1/sources", json=made), 201)["id"]
        paths = [f"/v1/sources/{source}/sync", f"/v1/knowledge-bases/{kb}/refresh",
                 f"/v1/knowledge-bases/{kb}/retry-failed"]  # fmt: skip

        async with httpx.AsyncClient(base_url=url, headers=_headers(viewer)) as ravi:
            for path in paths:
                r = await ravi.post(path)
                assert (r.status_code, r.json()["error"]["code"]) == (403, "role_required"), (path, r.text)

        def sdk() -> None:
            with OpsAI(base_url=url, services={"kb": url}, access_token=viewer, team=TEAM) as ops:
                for call in (
                    lambda: ops.raw.kb.sources_sync(source, {}),
                    lambda: ops.raw.kb.knowledge_bases_refresh(kb),
                    lambda: ops.raw.kb.knowledge_bases_retry_failed(kb),
                ):
                    with pytest.raises(OpsError) as refused:
                        call()
                    assert (refused.value.status, refused.value.code) == (403, "role_required"), refused.value

        await asyncio.to_thread(sdk)

        config = tmp_path / "ops-config.json"
        profile = {"baseUrl": url, "team": TEAM, "services": {"kb": url}, "anonymous": True}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))

        async def opsai(token: str, *args: str) -> subprocess.CompletedProcess[str]:
            env = {k: v for k, v in os.environ.items() if not k.startswith("OPS_")}
            env |= {"OPS_CONFIG": str(config), "OPS_TOKEN": token}
            code = "import sys; from ops_ai.cli import main; sys.exit(main())"
            argv = [sys.executable, "-c", code, "kb", *args, "--json"]
            return await asyncio.to_thread(
                subprocess.run, argv, env=env, capture_output=True, text=True, check=False, timeout=120
            )

        for args in (("sync", source), ("sync", kb), ("source", "retry-failed", source)):
            ran = await opsai(viewer, *args)
            assert ran.returncode != 0 and "role_required" in ran.stderr, (args, ran.returncode, ran.stderr)

        # The control: the same calls from a builder of the team are taken.
        async with httpx.AsyncClient(base_url=url, headers=_headers(builder)) as james:
            for path in paths:
                r = await james.post(path)
                assert r.status_code == 202, (path, r.text)
        for args in (("sync", source), ("source", "retry-failed", source)):
            ran = await opsai(builder, *args)
            assert ran.returncode == 0, (args, ran.stderr)
