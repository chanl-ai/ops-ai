"""A rule saved after an app's source has synced: unchanged articles are never fetched again, so the sync judges the
ones it holds."""

from __future__ import annotations

import httpx

from .test_bases_and_sources import data
from .test_tool_sources import FakeTools, items, kb, source, sync, tools

__all__ = ["kb", "tools"]


async def test_a_rule_saved_later_removes_an_article_already_indexed_at_the_next_sync(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    src = await source(kb)
    await sync(kb, src["id"])
    rule = {"id": "r1", "kind": "exclude", "field": "title", "value": "Travel"}
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]}))
    tools.calls.clear()
    run = await sync(kb, src["id"])
    held = sorted(await items(kb, src["id"]))
    assert (run["counts"]["excluded"], "Travel notices" in held, len(held), tools.got()) == (1, False, 3, []), held
