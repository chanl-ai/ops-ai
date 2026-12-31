"""The count of a site's repeated lines saves the source's config whole, so it runs only under the source's lease:
beside a sync or rebuild that holds it, the count would write away what that run saves, or be written away by it. And
a changed rule for what a repeated line is leaving the pages cleaned under the earlier one as they were."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb import source_settings
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_service_kit.settings import Settings
from ops_store import isolation

from .conftest import Serving, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rebuild import finished
from .test_web_source import SITE, WebPlugin, html

LINE = "Call the depot desk on 0800 111 222"


async def test_repeated_lines_are_not_counted_beside_a_run_that_holds_the_source(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """Repeated-line removal is turned on while another run holds the source: the save writes no count into the
    config that run saves whole. The next sync, holding the source itself, counts the lines."""
    web = WebPlugin()
    web.pages = {
        f"{SITE}/depots/{n}": html(f"Depot {n}", f"Depot {n} opens at {n + 5} in the morning for buses.</p><p>{LINE}")
        for n in range(3)
    }
    files = KnowledgeFiles(tmp_path)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=web,  # type: ignore[arg-type]
                        readings=LocalReadings(files))  # fmt: skip
    store = KnowledgeStore(engine)

    async def repeats(source_id: str) -> object:
        with isolation.tenant_wide("test: the source as stored", tenant_id=tenant):
            [s] = await store.sources(tenant, [source_id])
        return (s.config or {}).get("repeats")

    async with Serving(app, base_url="http://kb") as client:
        config = {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}}
        body = {"type": "tool", "name": "Depot pages", "config": config, "cleaning": {"siteRepeats": False}}
        src = data(await client.post("/v1/sources", json=body), 201)["id"]
        assert data(await client.post(f"/v1/sources/{src}/sync"))["counts"]["upserted"] == 3
        assert not await repeats(src)

        assert await store.claim(tenant, src, owner="lease_other", seconds=60)
        try:
            data(await client.patch(f"/v1/sources/{src}", json={"cleaning": {"siteRepeats": True}}))
            assert not await repeats(src), "counted and saved beside the run that holds the source"
        finally:
            await store.release(tenant, src, owner="lease_other")

        for run in data(await client.get(f"/v1/sources/{src}/runs"))["data"]:
            await finished(client, run["id"])
        data(await client.post(f"/v1/sources/{src}/sync"))
        for run in data(await client.get(f"/v1/sources/{src}/runs"))["data"]:
            await finished(client, run["id"])
        assert await repeats(src), "the sync that holds the source counts the lines"


async def test_a_new_rule_for_repeated_lines_marks_the_pages_it_cleans_for_a_rebuild(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The document view applies today's rule to the kept reading, so pages split under an earlier rule can show a
    line search does not have. They are due a rebuild; a source that keeps its repeated lines is not."""
    files = KnowledgeFiles(tmp_path)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=WebPlugin(),  # type: ignore[arg-type]
                        readings=LocalReadings(files))  # fmt: skip
    config = {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}}
    due: dict[bool, list[bool]] = {}
    async with Serving(app, base_url="http://kb") as client:
        for drops in (True, False):
            body = {"type": "tool", "name": f"Drops {drops}", "config": config, "cleaning": {"siteRepeats": drops}}
            src = data(await client.post("/v1/sources", json=body), 201)["id"]
            await sync_run(client, src)
            due[drops] = [data(await client.get(f"/v1/sources/{src}"))["reindexNeeded"]]
            with monkeypatch.context() as changed:
                changed.setattr(source_settings, "REPEATS_RULE", "a later rule", raising=False)
                due[drops].append(data(await client.get(f"/v1/sources/{src}"))["reindexNeeded"])
    assert due == {True: [False, True], False: [False, False]}, due
