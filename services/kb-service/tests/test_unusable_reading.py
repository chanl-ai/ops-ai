"""A reading this service cannot use, by failure mode: one it cannot parse ending the background read, a reason that
names a step which reads nothing, and a page that cannot be read being read again at every sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.service import READING_FAILED
from ops_service_kit.settings import Settings

from .conftest import Serving, kb_client, sync_run
from .pdfs import RATES
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_sync import file_source, upload
from .test_web_source import WebPlugin, site_source


class Newer(LocalReadings):
    """documents-service answering with a page field this build does not have, while `newer`."""

    newer = True

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        answer = await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)
        if not self.newer:
            return answer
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


async def test_the_reason_names_what_reads_the_file_again(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    """A plain sync leaves a file whose reading failed as it is, so its reason names the retry, which reads it."""
    files = KnowledgeFiles(tmp_path)
    readings = Newer(files)
    async with kb_client(engine, tenant, files=files, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "rates.pdf", RATES)
        await sync_run(client, src["id"])
        readings.newer = False
        after: list[str] = []
        reason = ""
        for body in ({}, {"retry": True}):
            await sync_run(client, src["id"], json=body)
            [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
            after.append(item["status"])
            reason = item.get("error") or reason
    assert after == ["failed", "indexed"], after
    said = [reason, *(READING_FAILED[k] for k in ("file_unavailable", "too_many_tries", "converter_busy"))]
    assert not [s for s in said if "sync" in s.lower() or "Retry failed" not in s], said


class Unreadable(LocalReadings):
    """documents-service that cannot read a page about fees, and keeps that it could not."""

    @staticmethod
    def _seen(answer: dict[str, Any]) -> dict[str, Any]:
        if "charge of up to" not in str(answer.get("pages")):
            return answer
        error = {"code": "unreadable_file", "message": "damaged"}
        return {k: v for k, v in answer.items() if k != "pages"} | {"status": "failed", "error": error}

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        return self._seen(await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures))

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        return self._seen(await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures))


@pytest.mark.parametrize("sent", ["fetched by its tag", "in the listing"])
async def test_an_unchanged_page_that_could_not_be_read_is_read_again_only_on_a_retry(
    engine: AsyncEngine, tenant: str, tmp_path: Path, sent: str
) -> None:
    """Each sync of a website finds the page's same bytes, or is told it did not change: the page keeps its reason,
    and nothing asks for its reading, which would read the file again, until a person retries."""
    files, web = KnowledgeFiles(tmp_path), WebPlugin()
    if sent == "in the listing":
        web.inline = set(web.pages)
    readings = Unreadable(files)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=web,  # type: ignore[arg-type]
                        readings=readings)  # fmt: skip
    async with Serving(app, base_url="http://kb") as client:
        src, _ = await site_source(client)
        asked: list[int] = []
        said: list[list[str]] = []
        for body in ({}, {}, {}, {"retry": True}):
            before = len(readings.asks)
            await sync_run(client, src["id"], json=body)
            asked.append(len(readings.asks) - before)
            items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
            said.append([i["error"] for i in items if i["status"] == "failed"])
    assert (asked, said) == ([2, 0, 0, 1], [[READING_FAILED["unreadable_file"]]] * 4), (asked, said)
