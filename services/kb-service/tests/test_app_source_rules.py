"""A rule saved after an app's source has synced: unchanged articles are never fetched again, so the sync judges the
ones it holds, lists whole again once its rules changed, and judges an article with no date by the rules that need
none."""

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


async def test_an_article_a_rule_kept_out_is_back_at_the_sync_after_the_rule_goes(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """The next plain sync lists only what changed since the last one, and the article did not."""
    src = await source(kb)
    rule = {"id": "r1", "kind": "exclude", "field": "title", "value": "Travel"}
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]}))
    await sync(kb, src["id"])
    assert "Travel notices" not in await items(kb, src["id"])
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": []}))
    tools.calls.clear()
    run = await sync(kb, src["id"])
    assert (run["counts"]["upserted"], tools.got()) == (1, ["ka3"]), run
    assert "Travel notices" in await items(kb, src["id"])
    tools.calls.clear()
    again = await sync(kb, src["id"])
    assert (again["counts"]["listed"], tools.got()) == (0, []), "one complete listing answers a change of rules"


async def test_an_article_with_no_date_is_judged_by_the_rules_that_need_none(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    for undated in ("ka1", "ka2"):
        tools.articles[undated]["updated_at"] = ""
    src = await source(kb)
    rules = [
        {"id": "r1", "kind": "include", "field": "title", "value": "Lost card"},
        {"id": "r2", "kind": "include", "field": "modifiedAfter", "value": "2026-10-02"},
    ]
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": rules}))
    await sync(kb, src["id"])
    held = sorted(await items(kb, src["id"]))
    assert held == ["Report a lost card", "Travel notices"], f"the title rule or the date rule lets in: {held}"


class Tagged(FakeTools):
    """An app that marks each article's version with a tag of its own, beside the date it was changed."""

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        answer = await super().call(tenant_id, team_id, tool, args, act=act)
        if tool == LIST:
            for row in cast(dict[str, Any], answer.output)["items"]:
                row["marker"] = f"tag-{row['id']}"
        return answer


@pytest.mark.parametrize("tools", [Tagged()], ids=["version tags"])
async def test_a_date_rule_reads_the_articles_date_when_its_marker_is_a_version_tag(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """Judged alike when first fetched, when held as its rules change, and at a plain sync that lists nothing."""
    src = await source(kb)
    await sync(kb, src["id"])
    rules = [
        {"id": "r1", "kind": "include", "field": "title", "value": "Lost card"},
        {"id": "r2", "kind": "include", "field": "modified_after", "value": "2026-10-03"},
    ]
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": rules}))
    for asked in ("as the rules change", "a plain sync"):
        await sync(kb, src["id"])
        assert sorted(await items(kb, src["id"])) == ["Report a lost card", "Travel notices"], asked
    fresh = await source(kb)
    data(await kb.patch(f"/v1/sources/{fresh['id']}", json={"rules": rules}))
    await sync(kb, fresh["id"])
    assert sorted(await items(kb, fresh["id"])) == ["Report a lost card", "Travel notices"], "first fetched"
