"""What a sync takes in by its source's title rules, by failure mode: a rule judged on the file's name alone, a file
left out that comes back, and one judged by a title it no longer has."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client, sync_run
from .pdfs import policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_failed_document_shown_everywhere import reading_event
from .test_likely_questions import SECTIONS
from .test_sync import file_source, upload


def title_rule(kind: str, value: str) -> dict[str, Any]:
    return {"rules": [{"id": "r1", "kind": kind, "field": "title", "value": value}]}


async def titles(client: httpx.AsyncClient, source_id: str) -> list[str]:
    return [i["title"] for i in data(await client.get(f"/v1/sources/{source_id}/items"))["data"]]


@pytest.mark.parametrize(("value", "indexed_first"), [("wires", True), ("handbook", False)], ids=["name", "title"])
async def test_an_include_rule_takes_in_a_file_whose_name_or_title_matches(
    client: httpx.AsyncClient, value: str, indexed_first: bool
) -> None:
    """The file name keeps a document already indexed under another title; the title takes in a new file."""
    src = await file_source(client)
    await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS))
    if indexed_first:
        await sync_run(client, src["id"])
    data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("include", value)))
    run = await sync_run(client, src["id"])
    kept = await titles(client, src["id"])
    assert (run["counts"]["excluded"], kept) == (0, ["Payments handbook"]), (run["counts"], run["log"], kept)


async def test_an_exclude_rule_on_the_title_leaves_a_file_out_at_every_sync(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """One document already indexed and two new files: one the title leaves out once it is read, one its own name
    leaves out, which is never read."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS))
        await sync_run(client, src["id"])
        assert await titles(client, src["id"]) == ["Payments handbook"]
        data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("exclude", "handbook")))
        await upload(client, src["id"], "cards.pdf", policy_pdf("Cards handbook", SECTIONS))
        named = await upload(client, src["id"], "handbook-loans.pdf", policy_pdf("Loan terms", SECTIONS))
        syncs: list[tuple[int, list[str], list[str]]] = []
        for _ in range(2):
            run = await sync_run(client, src["id"])
            out = sorted(line.split(":")[0] for line in run["log"] if "title contains" in line)
            syncs.append((run["counts"]["excluded"], out, await titles(client, src["id"])))
    assert syncs == [(3, ["cards.pdf", "handbook-loans.pdf", "wires.pdf"], [])] * 2, syncs
    assert named["fileId"] not in readings.asks, "a file its name leaves out is never read"


async def test_a_file_whose_reading_ends_late_is_left_out_by_its_title_then(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("exclude", "handbook")))
        fid = (await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS)))["fileId"]
        readings.pending[fid] = 1
        run = await sync_run(client, src["id"])
        assert run["counts"]["reading"] == 1, run
        await reading_event(client, tenant, "reading.finished", fid)
        after = data(await client.get(f"/v1/sync-runs/{run['id']}"))
        left = await titles(client, src["id"])
    counted = {k: after["counts"].get(k) for k in ("reading", "excluded", "upserted")}
    assert (left, counted) == ([], {"reading": 0, "excluded": 1, "upserted": 0}), (left, after)
    assert any(line.startswith("wires.pdf:") and "title contains" in line for line in after["log"]), after["log"]


async def test_a_new_version_still_being_read_is_not_judged_by_the_title_of_the_one_before(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A rule matches the title of the version that answers, and the next one, titled otherwise, is still being read:
    the document stays until the new title is read, and then too."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "wires.pdf", policy_pdf("Payments handbook", SECTIONS))
        await sync_run(client, src["id"])
        fid = (await upload(client, src["id"], "wires.pdf", policy_pdf("Wire rules", SECTIONS)))["fileId"]
        readings.pending[fid] = 2
        await sync_run(client, src["id"])
        data(await client.patch(f"/v1/sources/{src['id']}", json=title_rule("exclude", "handbook")))
        await sync_run(client, src["id"])
        during = await titles(client, src["id"])
        await reading_event(client, tenant, "reading.finished", fid)
        after = await titles(client, src["id"])
    assert (during, after) == (["Payments handbook"], ["Wire rules"]), (during, after)
