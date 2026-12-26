"""A rule saved after an app's source has synced: unchanged articles are never fetched again, so the sync judges the
ones it holds."""

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from ops_kb.tool_sources import Answer

from .test_bases_and_sources import data
from .test_tool_sources import LIST, FakeTools, items, kb, source, sync, tools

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


class NoDates(FakeTools):
    """An app that gives each article a version tag of its own as its marker, and no date to judge by."""

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        answer = await super().call(tenant_id, team_id, tool, args, act=act)
        said = cast(dict[str, Any], answer.output)
        for row in said["items"] if tool == LIST else said["children"]:
            row["marker"] = "tag-1"
        return answer


@pytest.mark.parametrize("tools", [NoDates()], ids=["no dates"])
async def test_include_rules_treat_an_article_with_no_date_alike_when_new_and_when_held(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """One include rule asks for a date the app does not give and another names a title: no article is left out for a
    date nobody knows, neither at the sync that first fetches it nor at the next, which judges the ones held."""
    src = await source(kb)
    rules = [
        {"id": "r1", "kind": "include", "field": "modified_after", "value": "2030-01-01"},
        {"id": "r2", "kind": "include", "field": "title", "value": "Travel"},
    ]
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": rules}))
    seen: list[tuple[int, int]] = []
    for _ in range(2):
        run = await sync(kb, src["id"])
        seen.append((run["counts"]["excluded"], len(await items(kb, src["id"]))))
    assert seen == [(0, 4), (0, 4)], f"left out by a rule, then documents held, after each sync: {seen}"
