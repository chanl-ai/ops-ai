"""Looking at a document, by failure mode: opening its text or its card asks documents-service for the reading, and an
ask reads a failed file again (or one that lost why a page was not read) and pays for it. Only Retry and a full sync
read a file again."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client, sync_run
from .pdfs import RATES
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_item_card import Ai, CardAi, cards_on
from .test_likely_questions import finished
from .test_readings import OCR_MISSING
from .test_sync import file_source, upload


async def test_opening_the_text_and_card_of_a_document_asks_for_no_reading(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    CardAi.fail_cards = False
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings, ai_clients=Ai()) as client:
        src = await file_source(client)
        await cards_on(client, src)
        approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        await finished(client, approved["rebuild"]["id"])
        indexed = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]
        fid = next(iter(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]))
        await upload(client, src["id"], "broken.pdf", b"not a pdf at all")
        await sync_run(client, src["id"])
        items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        failed = next(i["id"] for i in items if i["status"] == "failed")
        # documents-service's reading of the indexed document has since failed: asking would read the file again.
        readings.fail_in_background(fid, *OCR_MISSING)
        before = len(readings.asks)
        cards: list[str] = []
        for item in (failed, indexed):
            data(await client.get(f"/v1/items/{item}/text"))
            cards.append(data(await client.get(f"/v1/items/{item}/card"))["status"])
    assert cards == ["none", "done"], cards
    asked = readings.asks[before:]
    assert asked == [], f"opening the text and cards asked for {len(asked)} readings"


class PerSensitivity(LocalReadings):
    """documents-service keeping a reading under the sensitivity its pictures were sent at."""

    def __init__(self, intake: KnowledgeFiles) -> None:
        super().__init__(intake)
        self.at: set[tuple[str, str | None]] = set()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        self.at.add((file_id, pictures))
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        now = await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)
        if (file_id, pictures) in self.at:
            return now
        return {"fileId": file_id, "status": "none", "settings": now["settings"]}


async def test_a_document_keeps_its_text_view_after_its_sources_sensitivity_changes(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The document stays indexed from the reading made before the change, so its page shows that reading and never
    says the file is still being read, which nothing is doing."""
    intake = KnowledgeFiles(tmp_path)
    readings = PerSensitivity(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "rates.pdf", RATES)
        await sync_run(client, src["id"])
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        seen: list[tuple[str, bool, bool]] = []
        for level in ("internal", "restricted"):
            data(await client.patch(f"/v1/sources/{src['id']}", json={"sensitivity": level}))
            text = data(await client.get(f"/v1/items/{item['id']}/text"))
            read = data(await client.get(f"/v1/items/{item['id']}")).get("reading")
            seen.append((text["status"], bool(text["sections"]), bool(read)))
    assert seen == [("done", True, True)] * 2, seen
