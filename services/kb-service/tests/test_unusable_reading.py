"""A reading this service cannot parse fails the file with a reason; it never ends the background read."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .pdfs import RATES
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_sync import file_source, upload


class Newer(LocalReadings):
    """documents-service answering with a page field this build does not have."""

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        answer = await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)
        return {**answer, "pages": [{**p, "unheard": 1} for p in answer["pages"]]}


async def test_a_reading_that_cannot_be_parsed_fails_the_file_and_says_why(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=Newer(files)) as client:
        src = await file_source(client)
        await upload(client, src["id"], "rates.pdf", RATES)
        run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    assert (run["counts"]["failed"], item["status"]) == (1, "failed") and "could not be used" in item["error"], item
