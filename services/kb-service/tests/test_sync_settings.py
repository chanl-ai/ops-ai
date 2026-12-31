"""A base's sync settings reaching the syncs of its sources, by failure mode: a base that reviews changes serving a
new version before anyone approved it; an item removed at its source taken out of a base that keeps such items, or
kept without saying so; and a new source of a base splitting by the kind's defaults instead of the base's."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from . import test_tool_sources as tool_source
from .test_bases_and_sources import data
from .test_tool_sources import kb, tools  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixtures

OWNER = "james@harborpine.example"


async def base(client: httpx.AsyncClient, name: str, **settings: Any) -> str:
    body = {"name": name, "owner": OWNER, **settings}
    return str(data(await client.post("/v1/knowledge-bases", json=body), 201)["id"])


async def texts(client: httpx.AsyncClient, kb_id: str, question: str) -> list[str]:
    body = {"kbIds": [kb_id], "question": question}
    return [p["text"] for p in data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]]


async def test_review_mode_leaves_the_old_version_searchable_until_approved(client: httpx.AsyncClient) -> None:
    kb_id = await base(client, "Rates", sync={"changes": "review"})
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Rate desk", "kbIds": [kb_id]}), 201)
    rate = {"name": "fixed-30", "title": "Thirty-year fixed", "text": "The thirty-year fixed rate is 6.1 percent."}
    data(await client.post(f"/v1/sources/{src['id']}/items", json=rate))
    moved = data(
        await client.post(
            f"/v1/sources/{src['id']}/items", json={**rate, "text": "The thirty-year fixed rate is 5.9 percent."}
        )
    )
    assert moved["item"]["version"] == "v1", moved
    assert ["6.1" in t for t in await texts(client, kb_id, "thirty-year fixed rate")] == [True]
    waiting = data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
    [held] = [c for c in waiting if c["documentId"] == moved["item"]["id"]]
    assert held["canDecide"] and held["toVersion"] == "v2", held
    data(await client.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "approve"}))
    found = await texts(client, kb_id, "thirty-year fixed rate")
    assert found and all("5.9" in t for t in found), found


@pytest.mark.parametrize("back_to", ["the text that answers", "a text rejected before"])
async def test_a_change_closes_when_an_earlier_text_is_sent_again(client: httpx.AsyncClient, back_to: str) -> None:
    kb_id = await base(client, "Rates", sync={"changes": "review"})
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Rate desk", "kbIds": [kb_id]}), 201)

    async def send(rate: str) -> list[str]:
        """The changes that wait once this rate is sent."""
        text = f"The thirty-year fixed rate is {rate} percent."
        item = {"name": "fixed-30", "title": "Thirty-year fixed", "text": text}
        data(await client.post(f"/v1/sources/{src['id']}/items", json=item))
        return [c["id"] for c in data(await client.get("/v1/knowledge-changes", params={"view": "open"}))["data"]]

    await send("6.1")
    first = "6.1"
    if back_to == "a text rejected before":
        first = "6.4"
        ids = await send(first)
        data(await client.post("/v1/knowledge-changes/decide", json={"ids": ids, "decision": "reject"}))
    assert len(await send("5.9")) == 1
    assert await send(first) == []
    assert ["6.1" in t for t in await texts(client, kb_id, "thirty-year fixed rate")] == [True]


async def test_keep_and_flag_keeps_a_removed_item_searchable_and_marked(
    kb: httpx.AsyncClient,  # noqa: F811 - the tool-source fixture
    tools: tool_source.FakeTools,  # noqa: F811
) -> None:
    src = await tool_source.source(kb)
    # The strictest of the bases a source feeds wins: one keeps removed items, so they are kept.
    keeps = await base(kb, "Help kept", sourceIds=[src["id"]], sync={"removedAtSource": "keep"})
    await base(kb, "Help removed", sourceIds=[src["id"]])
    await tool_source.sync(kb, src["id"])
    del tools.articles["ka2"]
    run = await tool_source.sync(kb, src["id"], full=True)
    assert run["counts"]["deleted"] == 0, run
    lost = (await tool_source.items(kb, src["id"]))["Report a lost card"]
    assert lost["status"] == "indexed" and "removed at its source" in (lost.get("warning") or "").lower(), lost
    body = {"kbIds": [keeps], "question": "report lost card block"}
    found = data(await kb.post("/v1/knowledge-bases/search", json=body))["passages"]
    assert "Report a lost card" in {p["title"] for p in found}, found


async def test_a_new_source_splits_with_the_base_defaults(client: httpx.AsyncClient) -> None:
    kb_id = await base(client, "Rate tables", sourceDefaults={"strategies": ["fixed"], "size": 200, "overlap": 20})
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Rate sheets", "kbIds": [kb_id]}), 201)
    split = src["ingest"]
    assert (split["strategies"], split["size"], split["overlap"]) == (["fixed", "card"], 200, 20), split
    alone = data(await client.post("/v1/sources", json={"type": "push", "name": "Loose notes"}), 201)
    assert "fixed" not in alone["ingest"]["strategies"], alone["ingest"]
