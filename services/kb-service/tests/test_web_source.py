"""A website source through kb-service, with the website plugin's answers faked as tools-service gives them, by
failure mode: a page robots.txt refuses (or a rule excludes) staying in search, a page read while following links
fetched again, a page that left the site kept until a weekly listing, a whole-site fetch run four at a time, and a
preview that stores something or never reaches the plugin. The website plugin's own crawl runs on a fake site for
its limits: a listing that stops at the source's page limit without saying what it left out, a blank include rule
that leaves every page out, a site read only two links deep or only to its first 500 pages when no limit is set, and
limits Add source cannot name."""

from __future__ import annotations

import asyncio
import contextvars
import importlib
import sys
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.schedule import due
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import SourceRow, kb_items
from ops_kb.tool_sources import Answer
from ops_plugin_sdk import Plugin, PluginError
from ops_plugin_sdk.testing import Fake, call
from ops_service_kit.errors import Conflict
from ops_service_kit.settings import Settings
from ops_store import isolation

from .conftest import Serving, first_try_failed, run_end, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rebuild import finished
from .vectors_fake import ConceptEmbedder

LIST, GET, PREVIEW = "web_list_pages", "web_get_page", "web_preview_site"
SITE = "https://help.northbank.test"


def html(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1><p>{body}</p></main></body></html>"


class WebPlugin:
    def __init__(self) -> None:
        self.pages = {
            f"{SITE}/lending/early-repayment": html("Early repayment", "Repay all or part of your loan at any time."),
            f"{SITE}/lending/fees": html("Fees", "An early repayment charge of up to 58 days interest may apply."),
        }
        self.refused: dict[str, str] = {}
        # A file the preview also names, at this size.
        self.file_size: int | None = None
        # The site does not answer a preview.
        self.unreachable = False
        # A page saved again with nothing changed in it: the listing gives it this later time.
        self.saved_again: dict[str, str] = {}
        self.inline: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.at_once = 0
        self.most = 0
        # The pace the listing names (a site's Crawl-delay), and when each page fetch arrived.
        self.pace: float | None = None
        self.arrived: list[float] = []
        # The hosts the account lists, as tools-service's egress check reads them; who asked about each, and whether
        # the asker sent a person's credentials.
        self.listed = {"help.northbank.test"}
        self.asked: list[tuple[str, bool]] = []

    async def source_hosts(
        self, tenant_id: str, team_id: str, cfg: dict[str, Any], *, credentials: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        starts = cast(list[str], cfg["values"].get("start") or [])
        hosts = sorted({u.split("://", 1)[-1].split("/")[0] for u in starts})
        self.asked += [(h, bool(credentials)) for h in hosts]
        return [
            {"host": h, "state": "allowed"} if h in self.listed else {"host": h, "state": "waiting", "runKey": "EGH-1"}
            for h in hosts
        ]

    async def declared(self, tenant_id: str, team_id: str) -> list[dict[str, Any]]:
        return [
            {
                "plugin": "opsai.web", "source": "site", "title": "Website", "listTool": LIST, "getTool": GET,
                "previewTool": PREVIEW, "listsWhole": True, "fetchAtOnce": 1, "getTakesTag": True,
                "needsConnection": False, "schedule": {"kind": "daily"}, "site": True,
                "inputs": {"start": {"type": "array"}, "exclude": {"type": "array", "required": False}},
            }
        ]  # fmt: skip

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        self.calls.append((tool, dict(args)))
        if tool == PREVIEW and self.unreachable:
            return Answer(False, code="UPSTREAM_UNREACHABLE", message="ConnectError reaching Website.")
        if tool == PREVIEW:
            files: list[dict[str, Any]] = [] if self.file_size is None else [
                {"id": f"{SITE}/plan.pdf", "outcome": "Will fetch", "will_fetch": True, "size": self.file_size}
            ]  # fmt: skip
            return Answer(True, {"found": 2 + len(files), "will_fetch": 1 + len(files), "capped": False, "pages": [
                {"id": f"{SITE}/a", "outcome": "Will fetch", "will_fetch": True},
                {"id": f"{SITE}/admin/", "outcome": "Refused by robots.txt", "will_fetch": False},
                *files]})  # fmt: skip
        if tool == LIST:
            rows: list[dict[str, Any]] = []
            for url, body in self.pages.items():
                # A page with no sitemap date: its listing time moves with its text, as a sitemap's lastmod would.
                row: dict[str, Any] = {"id": url, "title": url, "url": url, "updated_at": f"2026-11-09T{len(body):06d}"}
                row["updated_at"] = self.saved_again.get(url, row["updated_at"])
                if url in self.refused:
                    row["skipped"] = self.refused[url]
                elif url in self.inline:
                    row |= {"content": body, "mime": "text/html", "encoding": "text", "marker": f'"{len(body)}"'}
                rows.append(row)
            listing: dict[str, Any] = {"items": rows}
            if self.pace is not None:
                listing["pace_s"] = self.pace
            return Answer(True, listing)
        self.arrived.append(time.monotonic())
        self.at_once += 1
        self.most = max(self.most, self.at_once)
        try:
            body = self.pages[str(args["id"])]
            if args.get("tag") == f'"{len(body)}"':
                return Answer(True, {"unchanged": True})
            return Answer(True, {"id": args["id"], "title": args["id"], "mime": "text/html", "encoding": "text",
                                 "content": body, "url": args["id"], "marker": f'"{len(body)}"'})  # fmt: skip
        finally:
            self.at_once -= 1

    def got(self) -> list[str]:
        return [str(a["id"]) for t, a in self.calls if t == GET]


@pytest.fixture
def web() -> WebPlugin:
    return WebPlugin()


def serving(
    engine: AsyncEngine, tenant: str, plugin: WebPlugin, tmp_path: Any, readings: LocalReadings | None = None
) -> Serving:
    """kb-service reading its tool sources through `plugin`."""
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    files = KnowledgeFiles(tmp_path)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=plugin,  # type: ignore[arg-type]
                        readings=readings or LocalReadings(files))  # fmt: skip
    return Serving(app, base_url="http://kb")


@pytest.fixture
async def kb(engine: AsyncEngine, tenant: str, web: WebPlugin, tmp_path: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with serving(engine, tenant, web, tmp_path) as c:
        yield c


async def site_source(
    kb: httpx.AsyncClient, values: dict[str, Any] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    body = {
        "type": "tool",
        "name": "Lending help",
        "config": {"plugin": "opsai.web", "source": "site", "values": values or {"start": [f"{SITE}/"]}},
    }
    src = data(await kb.post("/v1/sources", json=body), 201)
    base = data(
        await kb.post(
            "/v1/knowledge-bases",
            json={"name": "Lending", "owner": "james@harborpine.example", "sourceIds": [src["id"]]},
        ),
        201,
    )
    return src, base


async def search(kb: httpx.AsyncClient, kb_id: str, question: str) -> list[dict[str, Any]]:
    return data(await kb.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question}))["passages"]


async def test_a_page_now_refused_or_gone_leaves_search_on_the_next_run(kb: httpx.AsyncClient, web: WebPlugin) -> None:
    src, base = await site_source(kb)
    first = await sync_run(kb, src["id"])
    assert first["counts"]["upserted"] == 2, first
    assert await search(kb, base["id"], "early repayment charge 58 days interest")
    web.refused[f"{SITE}/lending/fees"] = "Refused by robots.txt"
    run = await sync_run(kb, src["id"])
    assert run["counts"]["deleted"] == 1 and any("Refused by robots.txt" in line for line in run["log"]), run
    assert await search(kb, base["id"], "early repayment charge 58 days interest") == []
    del web.pages[f"{SITE}/lending/early-repayment"]
    assert (await sync_run(kb, src["id"]))["counts"]["deleted"] == 1


async def test_a_page_read_while_listing_is_not_fetched_again_and_fetches_go_one_at_a_time(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    src, _ = await site_source(kb)
    web.inline.add(f"{SITE}/lending/fees")
    run = await sync_run(kb, src["id"])
    assert run["counts"]["upserted"] == 2 and web.got() == [f"{SITE}/lending/early-repayment"], (run, web.calls)
    assert web.most == 1
    web.calls.clear()
    again = await sync_run(kb, src["id"])
    assert again["counts"]["upserted"] == 0, again


async def test_the_preview_asks_the_plugin_and_stores_nothing(kb: httpx.AsyncClient, web: WebPlugin) -> None:
    body = {"config": {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}}}
    out = data(await kb.post("/v1/sources/preview", json=body))
    assert (out["found"], out["willFetch"], out["pages"][1]["outcome"]) == (2, 1, "Refused by robots.txt"), out
    assert data(await kb.get("/v1/sources"))["data"] == []
    # A file is judged by the limit of whoever will read it: a watched folder takes 25 MB, knowledge 50 MB.
    said: dict[tuple[str, int], tuple[int, str]] = {}
    for reader, mb in (("watchedFolder", 30), ("knowledge", 30), ("knowledge", 60)):
        web.file_size = mb * 1024 * 1024
        out = data(await kb.post("/v1/sources/preview", json={**body, "reader": reader}))
        said[reader, mb] = (out["willFetch"], out["pages"][2]["outcome"])
    assert said == {
        ("watchedFolder", 30): (1, "Larger than 25 MB"),
        ("knowledge", 30): (2, "Will fetch"),
        ("knowledge", 60): (1, "Larger than 50 MB"),
    }
    bad = await kb.post("/v1/sources/preview", json={"config": {"plugin": "opsai.web", "source": "site", "values": {}}})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_source_values", bad.text
    # A site that does not answer is said in words a person can act on, never as the failure's class name.
    web.unreachable = True
    down = await kb.post("/v1/sources/preview", json=body)
    assert (down.status_code, down.json()["error"]["code"]) == (503, "preview_failed"), down.text
    assert down.json()["error"]["message"] == "Website did not answer. Check the address, then try again.", down.text


FOOTER = "Northbank is a trading name of Northbank plc, registered in England."


async def test_a_sites_own_settings_are_edited_as_its_plugin_declares_them(kb: httpx.AsyncClient) -> None:
    """A site's rules saved without the plugin's check would send a crawl what it cannot read; one the plugin does not
    declare must be refused, and the source must say what it is (kind) and where it starts."""
    src, _ = await site_source(kb)
    assert (src["kind"], src["scopeSummary"]) == ("web", "help.northbank.test"), src
    saved = data(await kb.patch(f"/v1/sources/{src['id']}", json={"values": {"exclude": ["/lending/archive/**"]}}))
    assert saved["config"]["values"] == {"start": [f"{SITE}/"], "exclude": ["/lending/archive/**"]}, saved["config"]
    bad = await kb.patch(f"/v1/sources/{src['id']}", json={"values": {"crawlEverything": True}})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_source_values", bad.text


async def test_a_website_source_starts_with_a_websites_cleaning(kb: httpx.AsyncClient) -> None:
    src, _ = await site_source(kb)
    drops: dict[str, Any] = {"furniture": True, "mainContent": True, "siteRepeats": True, "leaveOut": []}
    assert src["cleaning"] == {**drops, "duplicates": "flag"}
    assert src["ingest"]["strategies"] == ["clean", "structure", "context_headers", "card"]


async def test_a_line_on_most_pages_of_the_site_is_dropped_and_pages_rebuilt_without_a_fetch(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    web.pages = {
        f"{SITE}/p{n}": html(f"Page {n}", f"Topic {n} explains loan step {n} in detail for borrowers.</p><p>{FOOTER}")
        for n in range(4)
    }
    src, base = await site_source(kb)
    first = await sync_run(kb, src["id"])
    assert first["counts"]["upserted"] == 4, first
    web.calls.clear()
    runs: list[dict[str, Any]] = []
    rebuild: dict[str, Any] | None = None
    for _ in range(500):
        # Queued by the sync's job once its own run has ended.
        runs = data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"]
        if rebuild := next((r for r in runs if r["trigger"] == "settings"), None):
            break
        await asyncio.sleep(0.02)
    assert rebuild, runs
    done = await finished(kb, rebuild["id"])
    assert (done["status"], done["counts"]["rebuilt"]) == ("success", 4), done
    assert web.calls == [], "the rebuild reads the snapshots"
    assert await search(kb, base["id"], "trading name Northbank plc registered England") == []
    assert await search(kb, base["id"], "loan step 2 borrowers")


async def test_pages_an_older_reader_read_are_rebuilt_once_without_a_fetch_when_their_source_says_so(
    engine: AsyncEngine, tenant: str, kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """A page that did not change is not fetched, so with `readAgain` on a sync has the pages an older reader read
    built again from their snapshots, in the background; the next sync finds them read by today's reader and starts no
    rebuild. Without it a sync starts none."""
    src, _ = await site_source(kb)
    await sync_run(kb, src["id"])
    mine = (kb_items.c.tenant_id == tenant, kb_items.c.source_id == src["id"])
    with isolation.tenant_wide("test: pages read by an older reader", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            await c.execute(sa.update(kb_items).where(*mine).values(read_with="reading-1:auto:eng"))
    web.calls.clear()

    async def rebuilds() -> list[dict[str, Any]]:
        """The rebuilds recorded, once every run of the source has ended."""
        runs = data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"]
        return [await finished(kb, r["id"]) for r in runs if r["trigger"] == "settings"]

    await sync_run(kb, src["id"])
    unasked = len(await rebuilds())
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"parsing": {"readAgain": True}}))
    await sync_run(kb, src["id"])
    first = await rebuilds()
    fetched = [c for c in web.calls if c[0] == GET]
    await sync_run(kb, src["id"])
    seen = ([(r["status"], r["counts"]["rebuilt"]) for r in first], fetched, len(await rebuilds()))
    assert unasked == 0, "a sync rebuilt pages nobody asked to read again"
    assert seen == ([("success", 2)], [], 1), f"the rebuilds, the pages fetched, the rebuilds a sync later: {seen}"


async def test_source_kinds_list_the_built_in_kinds_then_each_apps_knowledge_source(kb: httpx.AsyncClient) -> None:
    kinds = data(await kb.get("/v1/knowledge/source-kinds"))
    assert [(k["type"], k["title"]) for k in kinds] == [
        ("file", "Files"), ("text", "Typed text"), ("push", "Pushed by API"), ("tool", "Website"),
    ]  # fmt: skip
    web_kind = kinds[3]
    assert (web_kind["site"], web_kind["needsConnection"], web_kind["connected"], web_kind["previews"]) == (
        True, False, True, True,
    )  # fmt: skip
    # Add source's Review shows what create applies: a website's cleaning and its daily check, files' manual sync.
    assert web_kind["kind"] == "web" and web_kind["defaults"]["cleaning"]["furniture"] is True
    assert web_kind["defaults"]["schedule"] == {"kind": "daily", "time": "02:00", "tz": "UTC"}
    assert kinds[0]["defaults"]["schedule"] == {"kind": "manual"}


async def test_page_fetches_keep_to_the_slower_of_the_sources_rate_and_its_crawl_delay(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """Each fetch is its own call, so the plugin's own pacing never spaced them: a sync read every changed page at
    once, whatever the site asked for."""
    for n in range(6):
        web.pages[f"{SITE}/help/{n}"] = html(f"Help {n}", f"Help page number {n} about loans.")
    web.pace = 0.2
    src, _ = await site_source(kb)
    await sync_run(kb, src["id"])
    gaps = [b - a for a, b in zip(web.arrived, web.arrived[1:], strict=False)]
    assert len(web.arrived) == 8 and min(gaps) >= 0.18, gaps


async def test_a_page_whose_text_did_not_change_keeps_its_version_whatever_its_bytes(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """A page with no lastmod or ETag is fetched each run; served with a new timestamp in its footer it became a new
    version every sync, with every piece split, questioned and embedded again."""
    url = f"{SITE}/lending/fees"
    web.pages[url] = html("Fees", "An early repayment charge may apply.") + "<footer>Served 10:00</footer>"
    src, _ = await site_source(kb)
    await sync_run(kb, src["id"])
    web.pages[url] = html("Fees", "An early repayment charge may apply.") + "<footer>Served 10:00:59 UTC</footer>"
    again = await sync_run(kb, src["id"])
    item = next(i for i in data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"] if i["path"] == url)
    assert item["version"] == "v1" and again["counts"]["unchanged"] >= 1, (item["version"], again["counts"])


def tool_service(
    engine: AsyncEngine, tmp_path: Any, web: WebPlugin, readings: LocalReadings | None = None
) -> KnowledgeService:
    """The service the schedule runs, reading its tool sources through `web`."""
    files = KnowledgeFiles(tmp_path)
    return KnowledgeService(KnowledgeStore(engine), files, HybridRetriever(engine), StaticAgents(), tools=web,  # type: ignore[arg-type]
                            readings=readings or LocalReadings(files))  # fmt: skip


async def beat(engine: AsyncEngine, tmp_path: Any, web: WebPlugin, tenant: str, source_id: str) -> bool:
    """The schedule's pass for this one source, as run_due makes it: whether it was due and synced."""
    service = tool_service(engine, tmp_path, web)
    with isolation.tenant_wide("test: the schedule's pass", tenant_id=tenant):
        [s] = [s for s in await service.store.sources(tenant) if s.id == source_id]
    assert due(service, s, datetime.now(UTC)), "a source waiting for its host is due whatever its schedule"
    with isolation.scope(tenant, str(s.team_id)):
        try:
            await service.scheduled_sync(Who(tenant, "knowledge schedule", str(s.team_id)), s)
        except Conflict as e:
            assert e.code == "host_waiting", e
            return False
    return True


async def test_a_builders_new_site_is_fetched_only_once_an_admin_approves_its_host(
    kb: httpx.AsyncClient, web: WebPlugin, engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """A source's site bypassed the account's new-hosts rule: a builder's new address was crawled with no admin's
    approval. Adding it asks as the builder, the source waits and says on which host, and nothing is fetched."""
    web.listed.clear()
    body = {
        "type": "tool",
        "name": "Lending help",
        "sync": True,
        "schedule": {"kind": "manual"},
        "config": {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}},
    }
    # The builder's own sign-in rides with the request, as the console's does.
    src = data(await kb.post("/v1/sources", json=body, headers={"X-Dev-User": "james@harborpine.example"}), 201)
    assert src["waitingHosts"] == [{"host": "help.northbank.test", "runKey": "EGH-1"}], src
    assert web.asked == [("help.northbank.test", True)], "asked as the builder, under the account's rule"
    refused = await kb.post(f"/v1/sources/{src['id']}/sync")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "host_waiting", refused.text
    assert "Waiting for an admin to approve help.northbank.test" in refused.json()["error"]["message"]
    await asyncio.sleep(0.2)
    assert web.calls == [], "nothing is listed or fetched before the approval"
    assert not await beat(engine, tmp_path, web, tenant, src["id"]), "the schedule's pass waits too"
    # The beat reads every tenant's due sources; this one's items and runs say it took nothing in.
    assert data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"] == []
    # The admin lists the host (from the source, or on the Egress page); the next schedule pass syncs it, though
    # its own schedule is manual.
    web.listed.add("help.northbank.test")
    assert await beat(engine, tmp_path, web, tenant, src["id"])
    [queued] = [r for r in data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"] if r["trigger"] == "schedule"]
    assert (await run_end(kb, queued))["status"] == "success"
    items = data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert len(items) == len(web.pages), items
    assert data(await kb.get(f"/v1/sources/{src['id']}"))["waitingHosts"] == []


HOST = "help.northbank.test"
MARK = {"tableRowsMoved": "2026-12-01T00:00:00+00:00"}


async def waiting_site(kb: httpx.AsyncClient, web: WebPlugin) -> dict[str, Any]:
    """A site source a builder added while its host was unlisted, and the host an admin has listed since. It is added
    without a first sync: that one runs in the background, takes the source's lease and approves the host itself, so
    a test taking the lease or syncing the source would race it."""
    web.listed.clear()
    body = {
        "type": "tool",
        "name": "Lending help",
        "schedule": {"kind": "manual"},
        "config": {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}},
    }
    src = data(await kb.post("/v1/sources", json=body, headers={"X-Dev-User": "james@harborpine.example"}), 201)
    assert src["waitingHosts"], src
    web.listed.add(HOST)
    return src


async def stored(service: KnowledgeService, tenant: str, source_id: str) -> SourceRow:
    with isolation.tenant_wide("test: the source as stored", tenant_id=tenant):
        [s] = await service.store.sources(tenant, [source_id])
    return s


async def test_a_sync_whose_row_was_read_before_another_save_does_not_write_that_save_away(
    kb: httpx.AsyncClient, web: WebPlugin, engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """A sync saves the source's config whole, from the row it was handed; the schedule saves its table rows mark under
    the source's lease, so a row read before that save wrote the mark away and the person's rollback was undone."""
    src, _ = await site_source(kb)
    service = tool_service(engine, tmp_path, web)
    stale = await stored(service, tenant, src["id"])
    who = Who(tenant, "knowledge schedule", str(stale.team_id))
    with isolation.scope(tenant, str(stale.team_id)):
        await service.store.update_source(tenant, src["id"], {"config": {**(stale.config or {}), **MARK}})
        await service.sync_tool(who, stale, full=False, trigger="schedule")
    after = await stored(service, tenant, src["id"])
    assert web.got(), "the sync ran and saved its place"
    assert after.config is not None and after.config["tableRowsMoved"] == MARK["tableRowsMoved"], after.config
    assert "tombstones" in after.config, "the sync's own save reached the config"


async def test_a_sync_asked_while_a_run_holds_the_source_is_still_told_its_host_is_waiting(
    kb: httpx.AsyncClient, web: WebPlugin, engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """A new site's first sync holds the lease while it checks the host, and a sync asked for in that moment was told a
    run was going, not that an admin has to approve the host. The check saves nothing, so it needs no lease."""
    src = await waiting_site(kb, web)
    web.listed.clear()
    service = tool_service(engine, tmp_path, web)
    stale = await stored(service, tenant, src["id"])
    held = await service.take_lease(tenant, src["id"])
    assert held is not None
    try:
        with isolation.scope(tenant, str(stale.team_id)), pytest.raises(Conflict) as refused:
            await service.sync_tool(Who(tenant, "james", str(stale.team_id)), stale, full=False, trigger="manual")
    finally:
        await held.release()
    assert refused.value.code == "host_waiting", refused.value


async def test_approving_the_hosts_of_a_waiting_source_keeps_a_mark_saved_after_the_sync_read_its_row(
    kb: httpx.AsyncClient, web: WebPlugin, engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """The hosts check saves the config whole from the row it is given, so it runs on the row read under the lease."""
    src = await waiting_site(kb, web)
    service = tool_service(engine, tmp_path, web)
    stale = await stored(service, tenant, src["id"])
    with isolation.scope(tenant, str(stale.team_id)):
        await service.store.update_source(tenant, src["id"], {"config": {**(stale.config or {}), **MARK}})
        await service.sync_tool(
            Who(tenant, "knowledge schedule", str(stale.team_id)), stale, full=False, trigger="schedule"
        )
    after = await stored(service, tenant, src["id"])
    assert after.config is not None and after.config["waitingHosts"] == [], after.config
    assert after.config["tableRowsMoved"] == MARK["tableRowsMoved"], after.config


async def test_a_start_address_changed_to_an_unapproved_host_shows_the_wait(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """A site on an approved host is moved to a host no admin has approved. The source says which host it waits on,
    as a new source would, and a sync is refused until then."""
    body = {
        "type": "tool",
        "name": "Lending help",
        "schedule": {"kind": "manual"},
        "config": {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}},
    }
    signed_in = {"X-Dev-User": "james@harborpine.example"}
    src = data(await kb.post("/v1/sources", json=body, headers=signed_in), 201)
    assert src["waitingHosts"] == [], src
    moved = {"values": {"start": ["https://docs.otherbank.test/"]}}
    saved = data(await kb.patch(f"/v1/sources/{src['id']}", json=moved, headers=signed_in))
    assert [h["host"] for h in saved["waitingHosts"]] == ["docs.otherbank.test"], saved["waitingHosts"]
    refused = await kb.post(f"/v1/sources/{src['id']}/sync")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "host_waiting", refused.text


def during_a_fetch(web: WebPlugin, save: Any) -> list[Any]:
    """Runs `save` once, while the sync is fetching its first page, and holds what it answered."""
    fetch, answers = web.call, list[Any]()

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == GET and not answers:
            answers.append(await save())
        return await fetch(tenant_id, team_id, tool, args, act=act)

    web.call = call  # type: ignore[method-assign]
    return answers


async def test_settings_saved_beside_a_sync_and_the_place_that_sync_saves_are_both_kept(
    kb: httpx.AsyncClient, web: WebPlugin, engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """A person saves a site's exclude rule while a sync is fetching. The sync saves its place when it ends: written
    whole from the row it read at its start, that save put the old rules back."""
    src, _ = await site_source(kb)
    service = tool_service(engine, tmp_path, web)
    before = await stored(service, tenant, src["id"])
    rule = {"values": {"exclude": ["/lending/old/*"]}}
    signed_in = {"X-Dev-User": "james@harborpine.example"}
    saved = during_a_fetch(web, lambda: kb.patch(f"/v1/sources/{src['id']}", json=rule, headers=signed_in))
    with isolation.scope(tenant, str(before.team_id)):
        who = Who(tenant, "knowledge schedule", str(before.team_id))
        await service.sync_tool(who, before, full=False, trigger="schedule")
    after = await stored(service, tenant, src["id"])
    assert [r.status_code for r in saved] == [200], [r.text for r in saved]
    config = cast(dict[str, Any], after.config)
    assert config["values"].get("exclude") == rule["values"]["exclude"], config
    assert "tombstones" in config, "the sync's own save reached the config"


async def test_an_address_let_back_in_beside_a_sync_stays_let_in_when_that_sync_saves_its_place(
    kb: httpx.AsyncClient, web: WebPlugin, engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """A removed address is let back in while a sync is fetching. The sync read the removed addresses at its start and
    saves them with its place when it ends, which put the address back among the removed."""
    src, _ = await site_source(kb)
    service = tool_service(engine, tmp_path, web)
    gone = f"{SITE}/lending/old-rates"
    mark = {"tombstones": {gone: {"at": "2026-12-01T00:00:00+00:00", "reason": "Gone twice."}}}
    first = await stored(service, tenant, src["id"])
    with isolation.scope(tenant, str(first.team_id)):
        marked = cast(Any, {**(first.config or {}), **mark})
        await service.store.update_source(tenant, src["id"], {"config": marked})
    before = await stored(service, tenant, src["id"])
    lifted = during_a_fetch(web, lambda: kb.post(f"/v1/sources/{src['id']}/tombstones/lift", json={"ids": [gone]}))
    with isolation.scope(tenant, str(before.team_id)):
        who = Who(tenant, "knowledge schedule", str(before.team_id))
        await service.sync_tool(who, before, full=False, trigger="schedule")
    after = await stored(service, tenant, src["id"])
    assert [r.status_code for r in lifted] == [200], [r.text for r in lifted]
    removed = cast(dict[str, Any], after.config)["tombstones"]
    assert gone not in removed, removed
    assert web.got(), "the sync ran and saved its place"


FEES = f"{SITE}/lending/fees"


def fee_page(days: int) -> str:
    """The fees page as the site serves it once the charge is `days` days of interest."""
    return html("Fees", f"An early repayment charge of up to {days} days interest may apply{' now' * (days % 9)}.")


async def held_page(kb: httpx.AsyncClient, web: WebPlugin) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """A site read into a base that reviews changes, its fees page changed to 65 days since: the source, the base and
    the change that waits for a decision."""
    src, base = await site_source(kb)
    data(await kb.patch(f"/v1/knowledge-bases/{base['id']}", json={"sync": {"changes": "review"}}))
    await sync_run(kb, src["id"])
    web.pages[FEES] = fee_page(65)
    counts = (await sync_run(kb, src["id"]))["counts"]
    [held] = await waiting_changes(kb)
    assert (counts.get("waiting"), counts["upserted"]) == (1, 0), counts
    return src, base, held


async def waiting_changes(kb: httpx.AsyncClient) -> list[dict[str, Any]]:
    return data(await kb.get("/v1/knowledge-changes", params={"view": "open"}))["data"]


def approval(kb: httpx.AsyncClient, change_id: str) -> Any:
    """Approves the change as another caller's request does: in a context of its own, so it shares no transaction with
    the sync it lands in."""

    async def approve() -> list[str]:
        body = {"ids": [change_id], "decision": "approve"}
        return [c["status"] for c in data(await kb.post("/v1/knowledge-changes/decide", json=body))]

    return lambda: asyncio.create_task(approve(), context=contextvars.Context())


async def readings_end(service: KnowledgeService, tenant: str) -> None:
    """The readings the tenant's documents wait on end, as documents-service tells kb-service."""
    with isolation.tenant_wide("test: the documents waiting for a reading", tenant_id=tenant):
        waiting = [(i.team_id, i.file_id) for i in await service.store.reading_items(tenant)]
    for team, file_id in waiting:
        with isolation.scope(tenant, team):
            await service.finish_reading(Who(tenant, "knowledge schedule", team), file_id)


async def days_answered(kb: httpx.AsyncClient, base: dict[str, Any]) -> list[str]:
    """The days of interest each answer about the charge gives."""
    found = await search(kb, base["id"], "early repayment charge days interest")
    return [d for p in found for d in ("58", "65", "71") if f"{d} days" in p["text"]]


async def test_a_page_fetched_while_an_earlier_change_is_approved_becomes_the_next_version(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """The site's newest text is being fetched, to be applied, when the change held before it is approved. The newest
    text is indexed over the approved one in the same run: the app is not asked for that page again."""
    src, base, held = await held_page(kb, web)
    data(await kb.patch(f"/v1/knowledge-bases/{base['id']}", json={"sync": {"changes": "apply"}}))
    web.pages[FEES] = fee_page(71)
    approved = during_a_fetch(web, approval(kb, held["id"]))
    run = await sync_run(kb, src["id"])
    seen = (approved, run["status"], run["counts"]["upserted"], await days_answered(kb, base))
    assert seen == ([["approved"]], "success", 1, ["71"]), seen


async def test_a_page_held_while_an_earlier_change_is_approved_waits_against_the_approved_version(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """In a base that reviews changes the newest text is being fetched when the change held before it is approved. The
    newest text waits for a decision against the version just approved, so approving it makes it answer."""
    src, base, held = await held_page(kb, web)
    web.pages[FEES] = fee_page(71)
    approved = during_a_fetch(web, approval(kb, held["id"]))
    run = await sync_run(kb, src["id"])
    waiting = await waiting_changes(kb)
    before = await days_answered(kb, base)
    assert (approved, run["status"], before) == ([["approved"]], "success", ["65"]), (approved, run, before)
    assert [(c["fromVersion"], c["toVersion"]) for c in waiting] == [("v2", "v3")], waiting
    decided = await approval(kb, waiting[0]["id"])()
    assert (decided, await days_answered(kb, base)) == (["approved"], ["71"]), decided


@pytest.mark.parametrize("bytes_", ["the same", "others"])
async def test_a_page_served_as_before_while_a_change_is_approved_is_offered_again(
    kb: httpx.AsyncClient, web: WebPlugin, bytes_: str
) -> None:
    """The site puts its first text back, with the same bytes or others, and the change held meanwhile is approved
    while that page is fetched. The first text waits for a decision again; taken for the version that answers, it was
    never offered."""
    src, base, held = await held_page(kb, web)
    web.pages[FEES] = WebPlugin().pages[FEES] + ("" if bytes_ == "the same" else "<!-- served again -->")
    web.saved_again[FEES] = "2026-12-01T09:00:00"
    approved = during_a_fetch(web, approval(kb, held["id"]))
    await sync_run(kb, src["id"])
    waiting = [(c["fromVersion"], c["toVersion"]) for c in await waiting_changes(kb)]
    seen = (approved, await days_answered(kb, base), waiting)
    assert seen == ([["approved"]], ["65"], [("v2", "v3")]), seen


@pytest.mark.parametrize("served", ["as before", "at a later time", "with other bytes"])
async def test_a_change_closes_when_its_page_goes_back_to_the_text_that_answers(
    kb: httpx.AsyncClient, web: WebPlugin, served: str
) -> None:
    """The site takes back the text that waits for a decision. The next sync closes the change, so nobody approves a
    text the site no longer has."""
    src, base, held = await held_page(kb, web)
    web.pages[FEES] = WebPlugin().pages[FEES] + ("<!-- again -->" if served == "with other bytes" else "")
    if served != "as before":
        web.saved_again[FEES] = "2026-12-01T09:00:00"
    await sync_run(kb, src["id"])
    late = await kb.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "approve"})
    seen = (await waiting_changes(kb), late.status_code, await days_answered(kb, base))
    assert seen == ([], 409, ["58"]), seen


async def test_a_page_that_cannot_be_fetched_again_after_an_approval_is_fetched_by_the_next_sync(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """The site says a page is unchanged while a change of it is approved, and cannot be reached when the page is
    asked for again. The run does not end as a success, and the next sync offers the page's text."""
    src, _, held = await held_page(kb, web)
    web.pages[FEES] = WebPlugin().pages[FEES]
    web.saved_again[FEES] = "2026-12-01T09:00:00"
    during_a_fetch(web, approval(kb, held["id"]))
    fetch, asked = web.call, list[str]()

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == GET:
            asked.append(str(args["id"]))
            if len(asked) == 2:
                return Answer(False, code="UNAVAILABLE", message="The site did not answer.")
        return await fetch(tenant_id, team_id, tool, args, act=act)

    web.call = call  # type: ignore[method-assign]
    first = (await sync_run(kb, src["id"]))["status"]
    between = await waiting_changes(kb)
    second = (await sync_run(kb, src["id"]))["status"]
    offered = [(c["fromVersion"], c["toVersion"]) for c in await waiting_changes(kb)]
    seen = (first, between, second, offered, asked)
    assert seen == ("partial", [], "success", [("v2", "v3")], [FEES] * 3), seen


async def test_a_page_still_being_read_when_an_earlier_change_is_approved_is_indexed_after_it(
    engine: AsyncEngine, tenant: str, web: WebPlugin, tmp_path: Any
) -> None:
    """The newest text waits for its reading when the change held before it is approved. The approved text answers and
    the page goes on waiting; the reading that ends later is offered against the approved version."""
    readings = LocalReadings(KnowledgeFiles(tmp_path))
    async with serving(engine, tenant, web, tmp_path, readings) as kb:
        src, base, held = await held_page(kb, web)
        web.pages[FEES] = fee_page(71)
        readings.down = True
        run = await sync_run(kb, src["id"])
        approved = await approval(kb, held["id"])()
        between = await days_answered(kb, base)
        readings.down = False
        service = tool_service(engine, tmp_path, web, readings)
        await readings_end(service, tenant)
        offered = [(c["fromVersion"], c["toVersion"]) for c in await waiting_changes(kb)]
    seen = (run["counts"].get("reading"), approved, between, offered)
    assert seen == (1, ["approved"], ["65"], [("v2", "v3")]), seen


async def test_a_file_that_takes_the_place_of_one_being_read_as_a_change_is_approved_is_not_lost(
    engine: AsyncEngine, tenant: str, web: WebPlugin, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One text waits for its reading when the change held before it is approved, and a sync puts a newer text in its
    place between the approval's look and its write; both only wait to be read. The page goes on waiting for the
    newest text, whose reading is offered when it ends."""
    readings = LocalReadings(KnowledgeFiles(tmp_path))
    plain, ran = KnowledgeStore.index_version, list[str]()
    async with serving(engine, tenant, web, tmp_path, readings) as kb:
        src, base, held = await held_page(kb, web)
        web.pages[FEES] = fee_page(71)
        readings.down = True
        await sync_run(kb, src["id"])

        async def newer() -> None:
            web.pages[FEES] = fee_page(75)
            ran.append((await sync_run(kb, src["id"]))["status"])

        async def index_version(self: KnowledgeStore, *a: Any, **k: Any) -> Any:
            if not ran:
                await asyncio.create_task(newer(), context=contextvars.Context())
            return await plain(self, *a, **k)

        monkeypatch.setattr(KnowledgeStore, "index_version", index_version)
        approved = await approval(kb, held["id"])()
        monkeypatch.undo()
        between = await days_answered(kb, base)
        readings.down = False
        await readings_end(tool_service(engine, tmp_path, web, readings), tenant)
        offered = [(c["fromVersion"], c["toVersion"], "75 days" in c["after"]) for c in await waiting_changes(kb)]
    seen = (ran, approved, between, offered)
    assert seen == (["success"], ["approved"], ["65"], [("v2", "v3", True)]), seen


@pytest.mark.parametrize("gone", ["deleted_by_a_person", "left_the_site"])
async def test_a_page_two_website_sources_hold_is_still_found_when_the_newer_copy_goes(
    engine: AsyncEngine, tenant: str, web: WebPlugin, tmp_path: Any, gone: str
) -> None:
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    files = KnowledgeFiles(tmp_path)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=web,  # type: ignore[arg-type]
                        readings=LocalReadings(files), embedder=ConceptEmbedder())  # fmt: skip
    fees = f"{SITE}/lending/fees"
    async with Serving(app, base_url="http://kb") as kb:
        old, base = await site_source(kb)
        body = {"type": "tool", "name": "Branch help", "config": old["config"]}
        new = data(await kb.post("/v1/sources", json=body), 201)
        data(await kb.post(f"/v1/knowledge-bases/{base['id']}/sources", json={"sourceIds": [new["id"]]}))
        for source in (old, new):
            data(await kb.post(f"/v1/sources/{source['id']}/sync"))

        async def answers() -> dict[str, int]:
            out: dict[str, int] = {}
            for lane in ("keyword", "meaning"):
                patch = {"retrieval": {"searchMode": lane}}
                data(await kb.patch(f"/v1/knowledge-bases/{base['id']}", json=patch))
                passages = await search(kb, base["id"], "early repayment charge 58 days interest")
                out[lane] = sum("58 days" in p["text"] for p in passages)
            return out

        assert await answers() == {"keyword": 1, "meaning": 1}, "before the copy goes the pair answers once"
        if gone == "deleted_by_a_person":
            items = data(await kb.get(f"/v1/sources/{new['id']}/items"))["data"]
            [item] = [i for i in items if i["path"] == fees]
            assert (await kb.delete(f"/v1/items/{item['id']}")).status_code == 204
        else:
            del web.pages[fees]
            assert data(await kb.post(f"/v1/sources/{new['id']}/sync"))["counts"]["deleted"] == 1
        assert await answers() == {"keyword": 1, "meaning": 1}


BUILT_IN = Path(__file__).resolve().parents[3] / "builtin-plugins"
SITEMAP = f"{SITE}/sitemap.xml"


def crawler() -> Plugin:
    """The website plugin as shipped, its functions importable."""
    if str(BUILT_IN) not in sys.path:
        sys.path.insert(0, str(BUILT_IN))
    return Plugin.beside(str(BUILT_IN / "ops_plugin_web" / "__init__.py"))


def crawl_limits() -> dict[str, tuple[float, float]]:
    """Each limit a website source sets: what an empty one is crawled with, and the most it takes."""
    crawler()
    crawl = importlib.import_module("ops_plugin_web.crawl")
    return {
        "depth": (crawl.DEPTH, crawl.MAX_DEPTH),
        "max_pages": (crawl.MAX_PAGES, crawl.MAX_PAGES_CAP),
        "rate": (crawl.RATE, crawl.MAX_RATE),
    }


class CrawledSite(WebPlugin):
    """The website plugin's own listing and fetch, run by the plugin SDK's runner as tools-service runs them, on a
    site that serves `pages`, a sitemap of the addresses in `sitemap`, and no robots.txt."""

    def __init__(self) -> None:
        super().__init__()
        self.plugin = crawler()
        self.sitemap: list[str] = []
        # What an address answers in place of its page: a status, or the address it leads to.
        self.answers: dict[str, int | str] = {}
        self.site = Fake(httpx.Client(transport=httpx.MockTransport(self.answer)), "none")

    def answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        said = self.answers.get(url)
        if isinstance(said, str):
            return httpx.Response(301, headers={"location": said})
        if said is not None:
            return httpx.Response(said)
        if url == SITEMAP and self.sitemap:
            listed = "".join(f"<url><loc>{u}</loc></url>" for u in self.sitemap)
            return httpx.Response(200, text=f"<urlset>{listed}</urlset>", headers={"content-type": "application/xml"})
        if url in self.pages:
            return httpx.Response(200, text=self.pages[url], headers={"content-type": "text/html"})
        return httpx.Response(404)

    def crawl(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return call(self.plugin, tool, args, {}, self.site)

    def rows_of(self, source: dict[str, Any]) -> list[dict[str, Any]]:
        """Every row the plugin lists for a source with these values, read to the listing's end."""
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.crawl("list_pages", {"source": source} | ({"cursor": cursor} if cursor else {}))
            rows += page["items"]
            cursor = page.get("next_cursor")
            if not cursor:
                return rows

    async def declared(self, tenant_id: str, team_id: str) -> list[dict[str, Any]]:
        [row] = await super().declared(tenant_id, team_id)
        [source] = self.plugin.manifest.knowledge_sources
        return [row | {"inputs": {k: f.model_dump(exclude_none=True) for k, f in source.inputs.items()}}]

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        self.calls.append((tool, dict(args)))
        try:
            return Answer(True, await asyncio.to_thread(self.crawl, tool.removeprefix("web_"), args))
        except PluginError as e:
            return Answer(False, code=e.code, message=str(e))


@pytest.fixture
def site() -> CrawledSite:
    return CrawledSite()


@pytest.fixture
async def kb_on_site(
    engine: AsyncEngine, tenant: str, site: CrawledSite, tmp_path: Any
) -> AsyncIterator[httpx.AsyncClient]:
    async with serving(engine, tenant, site, tmp_path) as c:
        yield c


async def test_a_crawl_that_stops_at_its_limit_says_how_many_pages_are_left(
    kb_on_site: httpx.AsyncClient, site: CrawledSite
) -> None:
    """A source stopped at its page limit said only that it stopped, so nobody knew whether one page or thousands
    were missing from search."""
    site.pages = {f"{SITE}/help/{n}": html(f"Help {n}", f"Help page number {n} about loans.") for n in range(8)}
    site.sitemap = list(site.pages)
    src, _ = await site_source(kb_on_site, {"start": [SITEMAP], "max_pages": 5, "rate": 5})
    run = await sync_run(kb_on_site, src["id"])
    assert run["counts"]["upserted"] == 5, run
    assert [line for line in run["log"] if "Stopped at 5 pages" in line and "3 more" in line], run["log"]


async def test_a_page_whose_site_gives_no_date_is_judged_by_the_other_rules(
    kb_on_site: httpx.AsyncClient, site: CrawledSite
) -> None:
    """Such a page is not one changed today: a Modified after rule neither lets it in nor keeps it out. It is still
    asked for at every sync, so a change to it is found."""
    site.sitemap = list(site.pages)
    src, _ = await site_source(kb_on_site, {"start": [SITEMAP], "rate": 5})
    rules = [
        {"id": "r1", "kind": "include", "field": "title", "value": "Fees"},
        {"id": "r2", "kind": "include", "field": "modified_after", "value": "2026-01-01"},
    ]
    data(await kb_on_site.patch(f"/v1/sources/{src['id']}", json={"rules": rules}))
    run = await sync_run(kb_on_site, src["id"])
    assert (run["counts"]["upserted"], run["counts"]["excluded"]) == (1, 1), run
    site.pages[f"{SITE}/lending/fees"] = html("Fees", "An early repayment charge of up to 30 days interest may apply.")
    asked = await kb_on_site.post(f"/v1/sources/{src['id']}/sync")
    run = await run_end(kb_on_site, asked.json()["data"])
    assert run["counts"]["upserted"] == 1, run


async def test_a_blank_include_pattern_leaves_no_page_out(kb_on_site: httpx.AsyncClient, site: CrawledSite) -> None:
    """An include rule left empty in the form matched only the home page, so a site was saved and synced with every
    other page left out."""
    site.sitemap = list(site.pages)
    rows = site.rows_of({"start": [SITEMAP], "include": ["", "  "], "rate": 5})
    assert [(r["id"], r.get("skipped")) for r in rows] == [(url, None) for url in site.pages], rows
    src, _ = await site_source(kb_on_site, {"start": [SITEMAP], "include": [""]})
    assert not src["config"]["values"].get("include"), src["config"]["values"]
    rules = {"include": ["  ", "/lending/**"]}
    saved = data(await kb_on_site.patch(f"/v1/sources/{src['id']}", json={"values": rules}))
    assert saved["config"]["values"]["include"] == ["/lending/**"], saved["config"]["values"]


def test_a_site_with_no_limits_set_is_read_three_links_deep_and_past_500_pages(site: CrawledSite) -> None:
    site.pages = {
        f"{SITE}/": '<a href="/one">One</a>',
        f"{SITE}/one": '<a href="/two">Two</a>',
        f"{SITE}/two": '<a href="/three">Three</a>',
        f"{SITE}/three": "<p>Three links from the start page.</p>",
    }
    site.sitemap = [f"{SITE}/kb/{n}" for n in range(600)]
    rows = site.rows_of({"start": [f"{SITE}/"], "follow_links": True, "rate": 5})
    taken = {r["id"] for r in rows if "skipped" not in r}
    assert set(site.sitemap) <= taken, [r for r in rows if "skipped" in r]
    assert f"{SITE}/three" in taken, sorted(taken - set(site.sitemap))


async def test_add_source_starts_a_website_at_the_limits_it_is_crawled_with(
    kb_on_site: httpx.AsyncClient, site: CrawledSite
) -> None:
    """The kinds named no default and no maximum, so a limit left empty hid the depth and pages it is crawled with."""
    limits = crawl_limits()
    [web_kind] = [k for k in data(await kb_on_site.get("/v1/knowledge/source-kinds")) if k.get("site")]
    shown = {name: web_kind["inputs"][name] for name in limits}
    assert {n: f.get("default") for n, f in shown.items()} == {n: default for n, (default, _) in limits.items()}
    unsaid = [n for n, (_, most) in limits.items() if f"at most {most:,g}" not in shown[n].get("description", "")]
    assert not unsaid, f"inputs whose description does not say their maximum: {unsaid}"


@pytest.mark.parametrize(
    ("address", "answer", "said"),
    [
        (SITEMAP, 500, "The sitemap answered 500"),
        (f"{SITE}/robots.txt", 500, "robots.txt answered 500"),
        (f"{SITE}/robots.txt", "https://www.northbank.test/robots.txt", "robots.txt redirects to"),
        (f"{SITE}/start", "https://www.northbank.test/start", "redirects to https://www.northbank.test/start"),
    ],
)
async def test_a_fault_at_the_site_removes_no_page_and_the_run_says_why(
    kb_on_site: httpx.AsyncClient, site: CrawledSite, address: str, answer: int | str, said: str
) -> None:
    """A sync that could not read a sitemap, a start address or robots.txt has not seen every page, so a page it did
    not see may still be there. Once the site answers again, a page that left it is removed as before."""
    start = f"{SITE}/start"
    linked = f"{SITE}/lending/fees"
    site.pages[start] = html("Start", "Loans and savings.") + f'<a href="{linked}">Fees</a>'
    site.sitemap = [f"{SITE}/lending/early-repayment"]
    values = {"start": [SITEMAP, start], "follow_links": True, "rate": 5}
    src, base = await site_source(kb_on_site, values)
    first = await sync_run(kb_on_site, src["id"])
    assert first["counts"]["upserted"] == 3, first
    site.answers[address] = answer
    run = await sync_run(kb_on_site, src["id"])
    told = [*run["log"], *(str(e["message"]) for e in run["errors"])]
    assert run["counts"]["deleted"] == 0, run
    assert run["status"] != "success" and any(said in line for line in told), run
    assert await search(kb_on_site, base["id"], "early repayment charge 58 days interest")
    site.answers.clear()
    site.pages[start] = html("Start", "Loans and savings.")
    after = await sync_run(kb_on_site, src["id"])
    assert (after["status"], after["counts"]["deleted"]) == ("success", 1), after


async def test_a_site_that_moved_is_offered_at_its_new_address_and_keeps_its_pages(
    kb_on_site: httpx.AsyncClient, site: CrawledSite
) -> None:
    """A start address that led to another host added a source that read nothing and showed no reason."""
    new = "https://www.northbank.test/"
    site.pages[f"{SITE}/"] = html("Home", "Loans and savings.")
    values = {"start": [f"{SITE}/"], "rate": 5}
    src, _ = await site_source(kb_on_site, values)
    assert (await sync_run(kb_on_site, src["id"]))["counts"]["upserted"] == 1
    site.answers = {f"{SITE}/{path}": f"{new}{path}" for path in ("", "robots.txt", "sitemap.xml")}
    config = {"plugin": "opsai.web", "source": "site", "values": values}
    shown = data(await kb_on_site.post("/v1/sources/preview", json={"config": config}))
    assert shown["suggestion"] == {
        "message": "This site moved to https://www.northbank.test.",
        "values": {"start": [new]},
    }
    assert [(p["id"], p["willFetch"]) for p in shown["pages"]] == [(f"{SITE}/", False)], shown
    run = await sync_run(kb_on_site, src["id"])
    assert (run["status"], run["counts"]["deleted"]) == ("failed", 0), run
    assert "moved to https://www.northbank.test" in run["errors"][0]["message"], run


async def test_a_first_sync_that_was_refused_every_page_is_a_failed_one(kb: httpx.AsyncClient, web: WebPlugin) -> None:
    """It ended as a good sync with no documents, so the source read healthy and nobody saw why it was empty."""
    web.refused = dict.fromkeys(web.pages, "Refused by robots.txt")
    src, _ = await site_source(kb)
    run = await sync_run(kb, src["id"])
    assert run["status"] == "failed" and "Refused by robots.txt" in run["errors"][0]["message"], run


async def test_a_page_answers_while_its_sync_still_reads_the_others(
    kb_on_site: httpx.AsyncClient, site: CrawledSite
) -> None:
    """A site of hundreds of pages showed none of them until the last was fetched."""
    site.pages = {f"{SITE}/help/{n}": html(f"Help {n}", f"Counter number {n} opens at nine.") for n in range(6)}
    site.sitemap, last = list(site.pages), f"{SITE}/help/5"
    src, base = await site_source(kb_on_site, {"start": [SITEMAP], "rate": 5})
    found: list[dict[str, Any]] = []
    fetch = site.call

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == GET and args["id"] == last:
            found.extend(await search(kb_on_site, base["id"], "Which counter number opens at nine?"))
        return await fetch(tenant_id, team_id, tool, args, act=act)

    site.call = call  # type: ignore[method-assign]
    run = await sync_run(kb_on_site, src["id"])
    assert run["counts"]["upserted"] == 6, run
    assert found, "nothing could be found while the last page was still being fetched"


@pytest.mark.usefixtures("no_sync_wait")
@pytest.mark.parametrize(("dies", "saved"), [("between two shares", 2), ("while saving a share", 1)])
async def test_a_crawl_that_dies_keeps_the_shares_it_saved_and_the_next_sync_misses_nothing(
    kb_on_site: httpx.AsyncClient, site: CrawledSite, monkeypatch: pytest.MonkeyPatch, dies: str, saved: int
) -> None:
    """A site read by following its links was held in memory until its last page was read, and lost whole if that
    failed."""
    links = " ".join(f'<a href="/{n}">Help {n}</a>' for n in range(1, 6))
    site.pages = {f"{SITE}/{n}": html(f"Help {n}", f"Counter number {n} opens at nine. {links}") for n in range(6)}
    pages = set(site.pages)
    site.pages[SITEMAP] = "<urlset></urlset>"
    crawl = importlib.import_module("ops_plugin_web.crawl")

    def two_looks(fetcher: Any) -> bool:
        """A share that ends after two pages, in place of 20 seconds; the first one reads the sitemap and no page."""
        fetcher.looks = getattr(fetcher, "looks", 0) + 1
        return bool(fetcher.looks <= 2)

    monkeypatch.setattr(crawl.Fetcher, "time_left", two_looks)
    src, _ = await site_source(kb_on_site, {"start": [f"{SITE}/0"], "follow_links": True, "depth": 2, "rate": 5})
    whole, index, shares = site.call, KnowledgeStore.index_version, 0

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        nonlocal shares
        shares += tool == LIST
        if dies == "between two shares" and shares == 3:
            raise RuntimeError("the worker was stopped")
        return await whole(tenant_id, team_id, tool, args, act=act)

    async def index_version(self: KnowledgeStore, tenant: str, item: Any, *args: Any, **kwargs: Any) -> int | None:
        if dies == "while saving a share" and item["path"] == f"{SITE}/1":
            raise RuntimeError("the worker was stopped")
        return await index(self, tenant, item, *args, **kwargs)

    site.call = call  # type: ignore[method-assign]
    monkeypatch.setattr(KnowledgeStore, "index_version", index_version)
    run = await first_try_failed(kb_on_site, src["id"])
    kept = data(await kb_on_site.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert len(kept) == saved, [i["path"] for i in kept]
    data(await kb_on_site.post(f"/v1/sync-runs/{run['id']}/cancel"))

    site.call = whole  # type: ignore[method-assign]
    monkeypatch.setattr(KnowledgeStore, "index_version", index)
    site.calls.clear()
    again = await run_end(kb_on_site, data(await kb_on_site.post(f"/v1/sources/{src['id']}/sync"), 202))
    items = data(await kb_on_site.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert again["status"] == "success" and {i["path"] for i in items} == pages, again
    assert again["counts"]["upserted"] == 6 - saved, again
    assert "cursor" in site.calls[0][1], "the crawl goes on from the last share whose pages were all saved"


async def test_a_full_sync_reads_a_page_whose_date_and_tag_did_not_move_and_no_page_twice(
    kb: httpx.AsyncClient, web: WebPlugin
) -> None:
    """A site that changed a page without moving its date or its tag kept the old text for good: a full sync trusted
    both, as any other does."""
    first, second = f"{SITE}/lending/early-repayment", f"{SITE}/lending/fees"
    src, base = await site_source(kb)
    await sync_run(kb, src["id"])
    web.pages[second] = web.pages[second].replace("58 days", "30 days")
    web.calls.clear()
    whole, slowed = web.call, iter([Answer(False, code="RATE_LIMITED", message="Slow down.", retry_after_s=0.01)])

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == GET and args["id"] == second and (answer := next(slowed, None)) is not None:
            return answer
        return await whole(tenant_id, team_id, tool, args, act=act)

    web.call = call  # type: ignore[method-assign]
    run = await sync_run(kb, src["id"], json={"full": True})
    assert (run["status"], run["counts"]["upserted"], run["counts"]["unchanged"]) == ("success", 1, 1), run
    assert web.got() == [first, second], "the page read before the wait is not read again after it"
    assert not [a for t, a in web.calls if t == GET and "tag" in a], web.calls
    [found, *_] = await search(kb, base["id"], "early repayment charge days interest")
    assert "30 days" in found["text"], found


@pytest.fixture
def one_mb_a_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """Asked for before `kb`, whose service reads the setting as it is made."""
    monkeypatch.setenv("OPS_KB_SYNC_RUN_MB", "1")


@pytest.mark.usefixtures("no_sync_wait")
@pytest.mark.parametrize("stopped_by", ["size", "pages", "its worker", "the file store"])
async def test_what_a_full_sync_leaves_for_the_next_run_is_read_again_there(
    one_mb_a_run: None, kb: httpx.AsyncClient, web: WebPlugin, monkeypatch: pytest.MonkeyPatch, stopped_by: str
) -> None:
    """A full sync larger than one run left its rest to the next sync, which trusted those pages' dates and tags."""
    first, second = f"{SITE}/lending/early-repayment", f"{SITE}/lending/fees"
    src, base = await site_source(kb)

    async def synced(**asked: Any) -> dict[str, Any]:
        return await run_end(kb, data(await kb.post(f"/v1/sources/{src['id']}/sync", **asked), 202))

    await synced()
    web.pages[second] = web.pages[second].replace("58 days", "30 days")
    web.calls.clear()
    whole, dies = web.call, stopped_by == "its worker"

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        """Two pages of 0.6 MB each, a listing that names one page at a time, or a stop at the second page."""
        if dies and tool == GET and args["id"] == second:
            raise RuntimeError("the worker was stopped")
        got = await whole(tenant_id, team_id, tool, args, act=act)
        if tool != LIST or stopped_by in ("its worker", "the file store"):
            return got
        rows = cast(dict[str, Any], got.output)["items"]
        if stopped_by == "size":
            return Answer(True, {"items": [{**r, "size": 600 * 1024} for r in rows]})
        at = int(args.get("cursor") or 0)
        return Answer(True, {"items": rows[at : at + 1], **({"next_cursor": "1"} if at == 0 else {})})

    web.call = call  # type: ignore[method-assign]
    if stopped_by == "pages":
        monkeypatch.setattr("ops_kb.tool_sources.MAX_PAGES", 1)
    store = KnowledgeFiles.put
    if refused := stopped_by == "the file store":

        async def put(self: KnowledgeFiles, tenant: str, team: str, body: bytes, **asked: Any) -> Any:
            if b"30 days" in body:
                raise ValueError("The file could not be checked.")
            return await store(self, tenant, team, body, **asked)

        monkeypatch.setattr(KnowledgeFiles, "put", put)
    if dies:
        full = await first_try_failed(kb, src["id"], json={"full": True})
        data(await kb.post(f"/v1/sync-runs/{full['id']}/cancel"))
    else:
        full = await synced(json={"full": True})
        assert full["status"] == "partial", full
    monkeypatch.setattr(KnowledgeFiles, "put", store)
    fetched = [first, second] if refused else [first]
    assert web.got() == fetched, web.got()
    # Nothing says how far a run that died got, so the next one reads the whole source again.
    read, dies = [*fetched, *([first] if dies else []), second], False
    rest = await synced()
    assert (rest["status"], rest["counts"]["upserted"]) == ("success", 1), rest
    assert web.got() == read and not [a for t, a in web.calls if t == GET and "tag" in a], web.calls
    [found, *_] = await search(kb, base["id"], "early repayment charge days interest")
    assert "30 days" in found["text"], found
    await synced()
    assert web.got() == read, "once it is through, a sync trusts dates and tags again"
