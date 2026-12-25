"""Readings an older reader kept, by failure mode: a file added while documents-service is out of reach indexed from
the older reading once it answers, so a source that cleans pages loses the page's text."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_ingest.reading import ReadingSettings, read
from ops_kb.agents import StaticAgents
from ops_kb.files import KnowledgeFiles
from ops_kb.schedule import finish_readings
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService
from ops_kb.store import KnowledgeStore

from .conftest import kb_client, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_cleaning import source_in

OWNER = "james@harborpine.example"
# Three paragraphs of rates in the body and one short article of news beside them.
RATES = b"""<html><head><title>Savings rates</title></head><body>
<h1>Savings rates</h1>
<p>The easy access account pays 3.1 percent a year on any balance.</p>
<p>The one year fixed account pays 4.4 percent a year on balances over 1,000 dollars.</p>
<p>Interest is paid on the last working day of each month.</p>
<article><h2>News</h2><p>The Quay Street branch reopens in March.</p></article>
</body></html>"""


def read_before() -> dict[str, Any]:
    """The page's reading as the older reader kept it: the short article marked as the page's main content, so
    cleaning to the main content keeps the news and drops the rates."""
    made = read(RATES, filename="rates.html", mime_type="text/html", settings=ReadingSettings(ocr="auto"))
    pages = [p.model_dump(mode="json", by_alias=True) for p in made.pages]
    for block in pages[0]["blocks"]:
        block["main"] = "News" in block["text"] or "Quay Street" in block["text"]
    return {
        "readerVersion": "reading-7",
        "settings": {"ocr": "auto", "language": "eng"},
        "status": "done",
        "facts": made.facts.model_dump(mode="json", by_alias=True),
        "pages": pages,
    }


class KeptByOlderReader(LocalReadings):
    """documents-service holding a reading an older reader kept of a file. Looking answers that reading and says
    the file has none under today's reader; asking reads the file again."""

    def __init__(self, intake: KnowledgeFiles) -> None:
        super().__init__(intake)
        self.older: dict[str, dict[str, Any]] = {}

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if not self.down and (file_id, ocr) not in self.kept and file_id in self.older:
            return {**self.older[file_id], "fileId": file_id, "readAgain": {"status": "none"}}
        return await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_a_file_added_while_readings_are_out_of_reach_is_read_by_todays_reader(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = KeptByOlderReader(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Savings", "owner": OWNER}), 201)
        src = await source_in(client, [kb["id"]], "Rates pages")
        stored = await intake.put("t", DEV_TEAM, RATES, name="rates.html", mime="text/html", actor="james")
        readings.older[stored.file_id] = read_before()
        data(await client.post(f"/v1/sources/{src['id']}/files", json={"fileIds": [stored.file_id]}))
        readings.down = True
        run = await sync_run(client, src["id"])
        readings.down = False
        assert run["counts"]["reading"] == 1 and readings.asks == [], run
        service = KnowledgeService(
            KnowledgeStore(engine), intake, HybridRetriever(engine), StaticAgents(), readings=readings
        )
        await finish_readings(service)
        body = {"kbIds": [kb["id"]], "question": "what does the one year fixed account pay"}
        passages = data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
    assert readings.asks == [stored.file_id], "the schedule indexed the older reading and asked for no new one"
    assert any("4.4 percent" in p["text"] for p in passages), [p["text"] for p in passages]
