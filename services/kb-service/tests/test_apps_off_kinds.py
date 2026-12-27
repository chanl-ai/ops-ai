"""Add source and an app that is off: its kind is listed with its state, and offered neither to read nor to create."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_service_kit.settings import Settings
from ops_sources import ToolReader

from .readings_fake import LocalReadings
from .test_bases_and_sources import data

SITE = {"plugin": "opsai.web", "source": "site", "title": "Website", "site": True, "needsConnection": False}


class OffSite:
    """tools-service with one app, the website's, turned off for the team."""

    async def get(self, path: str, **_: Any) -> list[dict[str, Any]]:
        return [{**SITE, "appState": "off"}] if path == "/v1/knowledge-sources/off" else []


async def client(engine: AsyncEngine, tenant: str) -> AsyncIterator[httpx.AsyncClient]:
    email = "james@harborpine.example"
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email=email, tenant_id=tenant)
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    app = create_kb_app(
        engine,
        auth=auth,
        files=intake,
        agents=StaticAgents(),
        tools=ToolReader(OffSite(), key_prefix="kb"),  # type: ignore[arg-type]
        readings=LocalReadings(intake),
        schedule=False,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://kb", headers={"x-dev-user": "james"}
    ) as c:
        yield c


async def test_an_app_that_is_off_is_listed_with_its_state_and_cannot_be_added(
    engine: AsyncEngine, tenant: str
) -> None:
    async for kb in client(engine, tenant):
        kinds = data(await kb.get("/v1/knowledge/source-kinds"))
        site = next(k for k in kinds if k.get("source") == "site")
        assert (site["state"], site["canCreate"], site["cannotCreateCode"]) == ("off", False, "app_off"), site
        assert isinstance(site["mayManage"], bool), site
        refused = await kb.post(
            "/v1/sources", json={"type": "tool", "name": "Pages", "config": {"plugin": "opsai.web", "source": "site"}}
        )
        assert refused.status_code == 400, refused.text
