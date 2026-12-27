"""A sync's stages, by failure mode: a run that says nothing about where its time went."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client, sync_run
from .test_bases_and_sources import data
from .test_cleaning import PAGE, html_file, source_in
from .vectors_fake import ConceptEmbedder

OWNER = "james@harborpine.example"


async def test_a_sync_says_how_long_reading_cleaning_splitting_and_embedding_took(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), embedder=ConceptEmbedder()) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Claims", "owner": OWNER}), 201)
        src = await source_in(client, [kb["id"]], "Claims pages")
        await html_file(client, src["id"], "late.html", PAGE)
        run = await sync_run(client, src["id"])
        listed = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"][0]
    assert run["counts"]["upserted"] == 1, run
    assert [p["name"] for p in run["phases"]] == ["reading", "cleaning", "splitting", "embedding"], run["phases"]
    assert all(
        p["status"] == "done" and isinstance(p["durationMs"], int) and p["durationMs"] >= 0 for p in run["phases"]
    )
    assert not [key for key in run["counts"] if key.endswith("Ms")], run["counts"]
    assert listed["phases"] == run["phases"], "the list of runs reads the same stages back"
