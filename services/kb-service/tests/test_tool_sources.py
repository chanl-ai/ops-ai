"""Knowledge read through a connection's tools, by failure mode: every article fetched on every sync; a changed
one missed or a removed one kept; an attachment that outlives its article; a rate limit that restarts the sync from the
first page or loses the pages read; a refused sign-in retried every schedule; a source made on a connection that signs
in each person, which a sync with nobody behind it cannot use; and two syncs of one source at once."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from itertools import repeat
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb.agents import StaticAgents
from ops_kb.app import _tools_service, create_kb_app  # pyright: ignore[reportPrivateUsage]
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_kb.store.vectors import PgVectorStore
from ops_kb.tool_sources import Answer
from ops_service_kit.http import JsonValue
from ops_service_kit.settings import Settings
from ops_store import isolation

from .conftest import Serving, first_try_failed, run_end, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .vectors_fake import ConceptEmbedder

LIST, GET = "salesforce_list_articles", "salesforce_get_article"


def slowed(wait: float) -> Answer:
    """The app's rate limit as the gateway answers it, naming the seconds to wait."""
    limited = Answer(False, code="RATE_LIMITED", message="The app asked to slow down.")
    object.__setattr__(limited, "retry_after_s", wait)
    return limited


class FakeTools:
    """tools-service as kb-service sees it: the team's declared sources and the two tools, answering from `articles`."""

    def __init__(self) -> None:
        self.articles: dict[str, dict[str, Any]] = {
            "ka1": {
                "title": "Reset a card PIN",
                "updated_at": "2026-10-01T09:00:00Z",
                "body": "<p>Reset in the app.</p>",
                "children": ["ka1a"],
            },
            "ka2": {"title": "Report a lost card", "updated_at": "2026-10-02T09:00:00Z", "body": "<p>Block it.</p>"},
            "ka3": {"title": "Travel notices", "updated_at": "2026-10-03T09:00:00Z", "body": "<p>None needed.</p>"},
        }
        self.attachments = {"ka1a": {"title": "pin-steps.txt", "updated_at": "2026-10-01T09:00:00Z", "body": "Step 1."}}
        self.sign_in = "team"
        self.status = "healthy"
        self.fail: dict[str, str] = {}
        # By the same key as `fail`: the wait the app names each time that call is rate limited, one per call.
        self.waits: dict[str, Iterator[float]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        # "same": every page names itself as the next; "endless": every page names a new one.
        self.pages = ""
        # The one page that names itself as the next, by the cursor it is asked from.
        self.again: str | None = None
        self.get_tool: str | None = GET
        # The days between two complete listings the plugin declares for the source; None declares none.
        self.complete_list_days: int | None = None

    async def source_hosts(self, tenant_id: str, team_id: str, cfg: dict[str, Any], **_: Any) -> list[dict[str, Any]]:
        return []

    async def declared(self, tenant_id: str, team_id: str) -> list[dict[str, Any]]:
        row: dict[str, Any] = {
            "plugin": "opsai.salesforce",
            "source": "articles",
            "title": "Salesforce Knowledge articles",
            "listTool": LIST,
            "getTool": self.get_tool,
            "deletedTool": None,
            "schedule": {"kind": "daily", "time": "02:00"},
            "connectionId": "con_sf",
            "signIn": self.sign_in,
            "connectionStatus": self.status,
        }
        if self.complete_list_days is not None:
            row["completeListDays"] = self.complete_list_days
        return [row]

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        self.calls.append((tool, dict(args)))
        key = f"{tool}:{args.get('cursor') or args.get('id') or 'first'}"
        if (code := self.fail.pop(key, None)) is not None:
            return Answer(False, code=code, message=code)
        if (wait := next(self.waits.get(key, iter(())), None)) is not None:
            return slowed(wait)
        if tool == LIST and self.pages:
            given = str(args.get("cursor") or "p0")
            nxt = given if self.pages == "same" else f"p{int(given[1:]) + 1}"
            return Answer(True, {"items": [], "next_cursor": nxt})
        if tool == LIST:
            rows = sorted(self.articles.items(), key=lambda kv: kv[1]["updated_at"])
            if args.get("since"):
                rows = [kv for kv in rows if kv[1]["updated_at"] > args["since"]]
            start = int(args.get("cursor") or 0)
            page = rows[start : start + 2]
            out: dict[str, Any] = {
                "items": [
                    {"id": k, "title": v["title"], "updated_at": v["updated_at"], **v.get("listed", {})}
                    for k, v in page
                ]
            }
            if start + 2 < len(rows):
                out["next_cursor"] = str(start + 2)
            elif page:
                out["watermark"] = page[-1][1]["updated_at"]
            if self.again is not None and args.get("cursor") == self.again:
                out["next_cursor"] = self.again
            return Answer(True, out)
        item_id = str(args["id"])
        a = self.articles.get(item_id) or self.attachments[item_id]
        kids: list[JsonValue] = [
            {"id": c, "title": self.attachments[c]["title"], "updated_at": self.attachments[c]["updated_at"]}
            for c in a.get("children", [])
        ]
        mime = "text/plain" if item_id in self.attachments else "text/html"
        return Answer(
            True,
            {
                "id": item_id,
                "title": a["title"],
                "updated_at": a["updated_at"],
                "mime": mime,
                "encoding": "text",
                "content": a["body"],
                "url": f"https://acme/{item_id}",
                "children": kids,
            },
        )

    def got(self) -> list[str]:
        return [str(a["id"]) for t, a in self.calls if t == GET]


@pytest.fixture
def tools() -> FakeTools:
    return FakeTools()


@pytest.fixture
async def kb(engine: AsyncEngine, tenant: str, tools: FakeTools) -> AsyncIterator[httpx.AsyncClient]:
    email = "james@harborpine.example"
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email=email, tenant_id=tenant)
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    app = create_kb_app(
        engine,
        auth=auth,
        files=intake,
        agents=StaticAgents(),
        tools=tools,  # type: ignore[arg-type]
        readings=LocalReadings(intake),
    )
    async with Serving(app, base_url="http://kb") as c:
        yield c


async def source(kb: httpx.AsyncClient, name: str = "Salesforce articles") -> dict[str, Any]:
    body = {
        "type": "tool",
        "name": name,
        "config": {"plugin": "opsai.salesforce", "source": "articles"},
    }
    return data(await kb.post("/v1/sources", json=body), 201)


async def items(kb: httpx.AsyncClient, source_id: str) -> dict[str, dict[str, Any]]:
    rows = data(await kb.get(f"/v1/sources/{source_id}/items", params={"pageSize": 50}))["data"]
    return {r["name"] if "name" in r else r["title"]: r for r in rows}


async def sync(kb: httpx.AsyncClient, source_id: str, *, full: bool = False) -> dict[str, Any]:
    return await sync_run(kb, source_id, json={"full": full})


async def waiting_or_ended(kb: httpx.AsyncClient, source_id: str) -> dict[str, Any]:
    """Sync now, then the run once it waits to carry on or has ended. Needs `no_sync_wait`."""
    asked = await kb.post(f"/v1/sources/{source_id}/sync", json={"full": False})
    run = data(asked, 202)
    for _ in range(1500):
        run = data(await kb.get(f"/v1/sync-runs/{run['id']}"))
        if run["status"] != "running" and (run["status"] != "queued" or run.get("nextTryAt")):
            return run
        await asyncio.sleep(0.02)
    raise AssertionError(f"the sync neither waited nor ended: {run}")


def listed_from(tools: FakeTools) -> list[Any]:
    """The cursor each listing call was asked from, in order; None is the first page."""
    return [a.get("cursor") for t, a in tools.calls if t == LIST]


async def last_complete_listing_was(engine: AsyncEngine, tenant: str, source_id: str, ago: timedelta) -> None:
    """Moves the source's stored time of its last complete listing back, as the time passing would."""
    store = KnowledgeStore(engine)
    with isolation.tenant_wide("test: the source as stored", tenant_id=tenant):
        [s] = await store.sources(tenant, [source_id])
    assert s.config is not None and s.config.get("lastFullAt"), s.config
    config = {**s.config, "lastFullAt": (datetime.now(UTC) - ago).isoformat()}
    with isolation.scope(tenant, str(s.team_id)):
        await store.update_source(tenant, source_id, {"config": config})


async def test_a_second_sync_fetches_nothing_unchanged_and_a_full_one_everything_once(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    src = await source(kb)
    first = await sync(kb, src["id"])
    assert first["status"] == "success" and first["counts"]["upserted"] == 4, first  # three articles and one attachment
    assert sorted(tools.got()) == ["ka1", "ka1a", "ka2", "ka3"]
    tools.calls.clear()
    second = await sync(kb, src["id"])
    assert second["status"] == "success" and tools.got() == [], second
    assert ("salesforce_list_articles", {"since": "2026-10-03T09:00:00Z"}) in tools.calls
    # A full sync fetches every article and attachment again, each once though the app slows its listing down.
    tools.calls.clear()
    tools.waits[f"{LIST}:2"] = iter([0.01])
    third = await sync(kb, src["id"], full=True)
    assert (third["status"], third["counts"]["upserted"]) == ("success", 0), third
    assert sorted(tools.got()) == ["ka1", "ka1a", "ka2", "ka3"], tools.got()
    assert listed_from(tools) == [None, "2", "2"], "the listing carries on from its saved page"


async def test_a_changed_article_does_not_fetch_its_unchanged_attachment_again(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    src = await source(kb)
    await sync(kb, src["id"])
    tools.articles["ka1"] |= {"updated_at": "2026-10-09T09:00:00Z", "body": "<p>Reset in the app, then confirm.</p>"}
    tools.calls.clear()
    await sync(kb, src["id"])
    assert tools.got() == ["ka1"], tools.got()


async def test_an_article_gone_from_the_listing_goes_with_its_attachment(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    src = await source(kb)
    await sync(kb, src["id"])
    del tools.articles["ka1"]
    run = await sync(kb, src["id"], full=True)
    assert run["counts"]["deleted"] == 2, run
    titles = {i["title"] for i in data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]}
    assert "Reset a card PIN" not in titles and "pin-steps.txt" not in titles and "Travel notices" in titles


async def test_a_rate_limit_mid_listing_resumes_from_the_saved_page(kb: httpx.AsyncClient, tools: FakeTools) -> None:
    src = await source(kb)
    tools.waits[f"{LIST}:2"] = iter([0.01] * 4)
    stopped = await sync(kb, src["id"])
    assert stopped["status"] == "partial", stopped
    tools.calls.clear()
    resumed = await sync(kb, src["id"])
    assert resumed["status"] == "success", resumed
    lists = [a for t, a in tools.calls if t == LIST]
    assert lists[0].get("cursor") == "2", lists


@pytest.mark.parametrize("code", ["INVALID_INPUT", "INVALID_ARGUMENTS"])
async def test_a_saved_page_the_system_no_longer_honours_restarts_the_listing(
    kb: httpx.AsyncClient, tools: FakeTools, code: str
) -> None:
    # A saved page goes stale: Salesforce drops a query locator after a while (INVALID_ARGUMENTS), and a sealed cursor
    # stops opening once its key changes (INVALID_INPUT). Resending it would fail every run from then on.
    src = await source(kb)
    tools.waits[f"{LIST}:2"] = iter([0.01] * 4)
    assert (await sync(kb, src["id"]))["status"] == "partial"
    tools.fail[f"{LIST}:2"] = code
    tools.calls.clear()
    resumed = await sync(kb, src["id"])
    assert resumed["status"] == "success", resumed
    lists = [a for t, a in tools.calls if t == LIST]
    assert lists[0].get("cursor") == "2" and not lists[1].get("cursor"), lists
    assert {"Reset a card PIN", "Report a lost card", "Travel notices"} <= set(await items(kb, src["id"]))


async def test_a_page_that_names_itself_again_ends_the_run(kb: httpx.AsyncClient, tools: FakeTools) -> None:
    src = await source(kb)
    tools.pages = "same"
    run = await sync(kb, src["id"])
    assert run["status"] == "partial", run
    assert len([a for t, a in tools.calls if t == LIST]) == 2, tools.calls


async def test_a_listing_stops_at_the_page_cap_and_continues_next_run(
    kb: httpx.AsyncClient, tools: FakeTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ops_kb.tool_sources.MAX_PAGES", 3)
    src = await source(kb)
    tools.pages = "endless"
    run = await sync(kb, src["id"])
    assert run["status"] == "partial", run
    lists = [a for t, a in tools.calls if t == LIST]
    assert len(lists) == 3, lists
    tools.calls.clear()
    await sync(kb, src["id"])
    assert next(a for t, a in tools.calls if t == LIST).get("cursor") == "p3", tools.calls


async def test_a_refused_sign_in_pauses_until_the_connection_is_healthy(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    src = await source(kb)
    tools.fail[f"{LIST}:first"] = "AUTH_EXPIRED"
    tools.status = "needs_reconnect"
    run = await sync(kb, src["id"])
    assert run["status"] == "failed", run
    again = await kb.post(f"/v1/sources/{src['id']}/sync")
    assert again.status_code == 409 and again.json()["error"]["code"] == "needs_reconnect", again.text
    tools.status = "healthy"
    assert (await sync(kb, src["id"]))["status"] == "success"


async def test_a_connection_that_signs_in_each_person_cannot_be_a_source(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    tools.sign_in = "person"
    body = {"type": "tool", "name": "Mine", "config": {"plugin": "opsai.salesforce", "source": "articles"}}
    r = await kb.post("/v1/sources", json=body)
    assert r.status_code == 400 and "needs a team sign-in" in r.text, r.text


def test_on_an_install_without_plugins_kb_reaches_no_tool(tmp_path: Path) -> None:
    # No plugin in the plugins folder and none built in: no gateway client, and no tools scope a kb token could claim.
    dropped, builtin = tmp_path / "plugins", tmp_path / "builtin"
    dropped.mkdir()
    builtin.mkdir()
    off = Settings(plugins_dir=dropped, builtin_plugins_dir=builtin, tools_url="http://tools.test")
    assert _tools_service(off) is None
    assert not {"tools:view", "tools:run"} & set(off.service_scopes["kb"])
    (dropped / "ops_plugin_desk").mkdir()
    on = Settings(plugins_dir=dropped, builtin_plugins_dir=builtin, tools_url="http://tools.test")
    assert _tools_service(on) is not None
    assert {"tools:view", "tools:run"} <= set(on.service_scopes["kb"])


async def test_a_listing_longer_than_a_run_fetches_what_it_found_and_finishes_over_runs(
    kb: httpx.AsyncClient, tools: FakeTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run stopped at the page cap fetched nothing, so a site larger than one run's listing was never taken in;
    and an item gone from the listing is only removed once a whole listing has been read, across runs."""
    monkeypatch.setattr("ops_kb.tool_sources.MAX_PAGES", 1)
    for n in range(4, 8):
        tools.articles[f"ka{n}"] = {
            "title": f"Article {n}",
            "updated_at": f"2026-10-0{n}T09:00:00Z",
            "body": f"<p>{n}</p>",
        }
    src = await source(kb)
    first = await sync(kb, src["id"], full=True)
    # The first page's two articles, and the first one's attachment.
    assert first["status"] == "partial" and first["counts"]["upserted"] == 3, first["counts"]
    # Each later run lists on from the saved cursor (a run asked to start over would not): four runs read all eight.
    for _ in range(3):
        await sync(kb, src["id"])
    titles = set(await items(kb, src["id"]))
    assert {"Reset a card PIN", "Travel notices", "Article 4", "Article 7"} <= titles, titles
    del tools.articles["ka7"]
    # Every run a full one (as a site that lists whole is), so the next listing's runs look for what left it.
    monkeypatch.setattr("ops_kb.tool_sources.FULL_EVERY", timedelta(0))
    cycle = [await sync(kb, src["id"]) for _ in range(4)]
    assert sum(r["counts"]["deleted"] for r in cycle) == 1, [r["counts"] for r in cycle]
    assert "Article 7" not in set(await items(kb, src["id"])), "a whole listing read over runs removes what left it"


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_listing_whose_second_run_stops_in_the_middle_of_it_removes_nothing(
    kb: httpx.AsyncClient, tools: FakeTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that read one page more and then died left the names of the run before it beside its own later page, so
    the run that finished the listing took that page's articles as gone."""
    for n in range(4, 9):
        tools.articles[f"ka{n}"] = {
            "title": f"Article {n}",
            "updated_at": f"2026-10-0{n}T09:00:00Z",
            "body": f"<p>{n}</p>",
        }
    src = await source(kb)

    async def synced() -> dict[str, Any]:
        return await run_end(kb, data(await kb.post(f"/v1/sources/{src['id']}/sync"), 202))

    assert (await synced())["status"] == "success"
    held = set(await items(kb, src["id"]))
    monkeypatch.setattr("ops_kb.tool_sources.FULL_EVERY", timedelta(0))
    monkeypatch.setattr("ops_kb.tool_sources.MAX_PAGES", 1)
    assert (await synced())["status"] == "partial"
    monkeypatch.setattr("ops_kb.tool_sources.MAX_PAGES", 200)
    real = tools.call

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == LIST and args.get("cursor") == "4":
            raise RuntimeError("tools-service went away")
        return await real(tenant_id, team_id, tool, args, act=act)

    tools.call = call  # type: ignore[method-assign]
    lost = await first_try_failed(kb, src["id"])
    data(await kb.post(f"/v1/sync-runs/{lost['id']}/cancel"))
    tools.call = real  # type: ignore[method-assign]
    finished = await synced()
    assert (finished["status"], finished["counts"]["deleted"]) == ("success", 0), finished
    assert set(await items(kb, src["id"])) == held


async def test_a_source_names_its_kind_as_its_plugin_titles_it(kb: httpx.AsyncClient) -> None:
    """The console kept its own list of source kinds, so an app's source showed a label nobody declared."""
    src = await source(kb)
    assert data(await kb.get(f"/v1/sources/{src['id']}"))["kindLabel"] == "Salesforce Knowledge articles"


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_fetch_that_raises_fails_the_sync_and_the_next_one_reads_what_is_missing(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    real = tools.call

    async def call(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == GET and args.get("id") == "ka2":
            raise RuntimeError("tools-service went away")
        return await real(tenant_id, team_id, tool, args, act=act)

    tools.call = call  # type: ignore[method-assign]
    src = await source(kb)
    run = await first_try_failed(kb, src["id"], json={"full": False})
    assert run["log"] == ["Try 1 of 3: Stopped on an unexpected error (RuntimeError)."], run
    kept = await items(kb, src["id"])
    assert len(kept) == 2 and "Reset a card PIN" in kept, "the article before the one that raised, and its file"
    # The failed try holds no lock and moved no place: once its run is cancelled, the next sync reads the rest.
    data(await kb.post(f"/v1/sync-runs/{run['id']}/cancel"))
    tools.call = real  # type: ignore[method-assign]
    again = await run_end(kb, data(await kb.post(f"/v1/sources/{src['id']}/sync"), 202))
    assert again["status"] == "success" and again["counts"]["upserted"] == 2, again
    assert len(await items(kb, src["id"])) == 4, again


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_source_that_declares_no_get_tool_calls_no_tool_named_none(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """A stored null get tool was sent as the text "None", so the gateway was asked for a tool nobody declared."""
    tools.get_tool = None
    src = await source(kb)
    run = await first_try_failed(kb, src["id"], json={"full": False})
    assert "None" not in {t for t, _ in tools.calls}, tools.calls
    assert await items(kb, src["id"]) == {}, run
    data(await kb.post(f"/v1/sync-runs/{run['id']}/cancel"))


@pytest.mark.parametrize("code", ["TOOL_FAILED", "NOT_FOUND"])
async def test_an_article_whose_fetch_failed_once_is_fetched_again_on_the_next_sync(
    kb: httpx.AsyncClient, tools: FakeTools, code: str
) -> None:
    src = await source(kb)
    first = await sync(kb, src["id"])
    assert {d["change"] for d in first["documents"]["rows"]} == {"added"} and first["documents"]["total"] == 4, first
    tools.articles["ka2"] |= {"updated_at": "2026-10-09T09:00:00Z", "body": "<p>Block it in the app at once.</p>"}
    tools.fail[f"{GET}:ka2"] = code
    failed = await sync(kb, src["id"])
    # The watermark stays where it was, so the next sync lists the change again and fetches it.
    assert failed["status"] == "partial", failed
    tools.calls.clear()
    again = await sync(kb, src["id"])
    assert (again["status"], again["counts"]["upserted"], tools.got()) == ("success", 1, ["ka2"]), again
    assert [(d["title"], d["change"]) for d in again["documents"]["rows"]] == [("Report a lost card", "updated")], again
    found = {i["title"]: i for i in data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]}
    assert found["Report a lost card"]["version"] == "v2"


async def test_refreshing_a_base_syncs_its_app_sources(kb: httpx.AsyncClient, tools: FakeTools) -> None:
    """Refresh index on a base that reads an app's source: the articles are fetched and indexed, as a sync of that one
    source does, and no run is recorded as a success with nothing read."""
    src = await source(kb)
    body = {"name": "Card help", "owner": "james@harborpine.example", "sourceIds": [src["id"]]}
    base = data(await kb.post("/v1/knowledge-bases", json=body), 201)
    data(await kb.post(f"/v1/knowledge-bases/{base['id']}/refresh"))
    runs = data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"]
    seen = (sorted(tools.got()), len(await items(kb, src["id"])), [r["counts"]["upserted"] for r in runs])
    assert seen == (["ka1", "ka1a", "ka2", "ka3"], 4, [4]), (
        f"articles fetched, documents the source holds, and what each recorded run indexed: {seen}"
    )


async def test_an_exclude_rule_on_an_app_source_keeps_its_article_out(kb: httpx.AsyncClient, tools: FakeTools) -> None:
    """A rule saved on an app's source is read by its sync: the excluded article is never indexed."""
    src = await source(kb)
    rule = {"id": "r1", "kind": "exclude", "field": "title", "value": "Travel"}
    data(await kb.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]}))
    run = await sync(kb, src["id"])
    held = sorted(await items(kb, src["id"]))
    seen = (run["counts"].get("excluded"), run["counts"]["upserted"], "Travel notices" in held, len(held))
    assert seen == (1, 3, False, 3), (run["counts"], held)


async def test_a_page_gone_from_a_daily_complete_list_leaves_search(
    kb: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    """An app that reports no deletes is listed whole to find them; listed whole once a week, a page deleted there
    stayed in search for up to seven days, whatever its plugin said about how often to look."""
    tools.articles["ka2"]["body"] = "<p>Freeze a lost card from the mobile banking app at once.</p>"
    weekly = await source(kb, "Articles listed whole weekly")
    tools.complete_list_days = 1
    daily = await source(kb, "Articles listed whole daily")
    made = await kb.post(
        "/v1/knowledge-bases",
        json={"name": "Cards", "owner": "james@harborpine.example", "sourceIds": [daily["id"]]},
    )
    base = data(made, 201)
    question = {"kbIds": [base["id"]], "question": "freeze a lost card mobile banking app"}
    for src in (weekly, daily):
        await sync(kb, src["id"])
    assert data(await kb.post("/v1/knowledge-bases/search", json=question))["passages"]
    del tools.articles["ka2"]
    for src in (weekly, daily):
        await last_complete_listing_was(engine, tenant, src["id"], timedelta(hours=25))
        run = await sync(kb, src["id"])
    assert [(d["title"], d["change"]) for d in run["documents"]["rows"]] == [("Report a lost card", "removed")], run
    assert "Report a lost card" in await items(kb, weekly["id"]), "a source that declares no days is listed weekly"
    assert "Report a lost card" not in await items(kb, daily["id"]), "a day passed, so the listing was complete"
    assert data(await kb.post("/v1/knowledge-bases/search", json=question))["passages"] == []


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_rate_limited_sync_carries_on_after_the_wait(kb: httpx.AsyncClient, tools: FakeTools) -> None:
    """A sync the app slowed down ended partial and waited for its next schedule or for a person to ask again, so a
    large first sync took days of someone pressing Sync."""
    tools.waits[f"{LIST}:2"] = iter([0.2])
    src = await source(kb)
    run = await waiting_or_ended(kb, src["id"])
    assert run["status"] == "queued" and run.get("nextTryAt"), run
    assert any("carrying on in" in line and "wait 1 of 3" in line for line in run["log"]), run["log"]
    done = await run_end(kb, run)
    assert (done["id"], done["status"]) == (run["id"], "success"), done
    assert set(await items(kb, src["id"])) == {
        "Reset a card PIN",
        "pin-steps.txt",
        "Report a lost card",
        "Travel notices",
    }
    assert listed_from(tools) == [None, "2", "2"], "the listing carries on from its saved page"
    runs = data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert [r["id"] for r in runs if r["trigger"] != "settings"] == [run["id"]], runs


@pytest.mark.usefixtures("no_sync_wait")
async def test_a_sync_slowed_down_a_fourth_time_ends_partial_and_says_so(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    tools.waits[f"{LIST}:2"] = repeat(0.05)
    src = await source(kb)
    run = await run_end(kb, data(await kb.post(f"/v1/sources/{src['id']}/sync", json={"full": False}), 202))
    assert run["status"] == "partial", run
    assert any("asked to slow down 3 times" in line for line in run["log"]), run["log"]
    assert listed_from(tools).count("2") == 4, "the limited page is asked once, then once after each of three waits"


async def test_a_failed_attachment_is_tried_again_when_its_page_did_not_change(
    kb: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    """An attachment whose fetch failed was only counted: the run read as a success, nothing named the file, and it
    stayed out of search until its page was next edited."""
    tools.attachments["ka1b"] = {"title": "pin-faq.txt", "updated_at": "2026-10-01T09:00:00Z", "body": "Question 1."}
    tools.articles["ka1"]["children"] = ["ka1a", "ka1b"]
    tools.fail[f"{GET}:ka1a"] = "UPSTREAM_ERROR"
    src = await source(kb)
    first = await sync(kb, src["id"])
    named = [(e.get("itemTitle"), e.get("phase"), e.get("errorClass")) for e in first["errors"]]
    assert named == [("pin-steps.txt", "get", "UPSTREAM_ERROR")], first
    assert first["status"] == "partial", first
    held = await items(kb, src["id"])
    assert "pin-steps.txt" not in held and "pin-faq.txt" in held, sorted(held)
    tools.calls.clear()
    second = await sync(kb, src["id"])
    assert second["status"] == "success", second
    assert "ka1a" in tools.got() and "ka1b" not in tools.got(), tools.got()
    assert (await items(kb, src["id"]))["Reset a card PIN"]["version"] == "v1"
    with isolation.tenant_wide("test: the source's items as stored", tenant_id=tenant):
        stored = {i.path: i for i in await KnowledgeStore(engine).items(tenant, source_ids=[src["id"]])}
    assert (stored["ka1a"].status, stored["ka1a"].parent_id) == ("indexed", stored["ka1"].id), stored.get("ka1a")


async def test_a_resumed_listing_of_changes_removes_nothing_once_a_complete_one_is_due(
    kb: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str
) -> None:
    """A listing of changes stopped at a rate limit and resumed after the complete listing fell due was read as that
    complete listing, so every item it did not name, all of them unchanged, was removed."""
    src = await source(kb)
    assert (await sync(kb, src["id"]))["status"] == "success"
    for n in (4, 5, 6):
        tools.articles[f"ka{n}"] = {"title": f"Notice {n}", "updated_at": f"2026-10-0{n}T09:00:00Z", "body": "<p>.</p>"}
    tools.waits[f"{LIST}:2"] = iter([0.01] * 4)
    assert (await sync(kb, src["id"]))["status"] == "partial"
    await last_complete_listing_was(engine, tenant, src["id"], timedelta(days=8))
    resumed = await sync(kb, src["id"])
    assert (resumed["status"], resumed["counts"]["deleted"]) == ("success", 0), resumed
    assert set(await items(kb, src["id"])) >= {"Reset a card PIN", "pin-steps.txt", "Report a lost card", "Notice 6"}


async def test_a_fetch_slowed_down_on_a_page_the_listing_passed_is_still_indexed(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """With the listing and one fetch of its first page both rate limited, the sync carried on after that page, ended
    as a success and moved its watermark, so the item stayed out of search with nothing saying so."""
    tools.waits[f"{LIST}:2"] = iter([0.01])
    tools.fail[f"{GET}:ka2"] = "RATE_LIMITED"
    src = await source(kb)
    run = await sync(kb, src["id"])
    held = set(await items(kb, src["id"]))
    assert run["status"] == "success" and "Report a lost card" in held, (run, sorted(held))


async def test_a_page_whose_fetch_could_not_reach_the_app_is_fetched_by_the_next_sync(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """A fetch that could not reach the app was counted and the run still ended as a success with its watermark moved,
    so the next sync listed nothing and the page stayed out."""
    tools.fail[f"{GET}:ka2"] = "UPSTREAM_UNREACHABLE"
    src = await source(kb)
    first = await sync(kb, src["id"])
    assert first["status"] == "partial", first
    tools.calls.clear()
    second = await sync(kb, src["id"])
    assert second["status"] == "success" and "ka2" in tools.got(), (second, tools.got())
    assert "Report a lost card" in await items(kb, src["id"])


@pytest.mark.parametrize(
    ("item", "title", "held"),
    [("ka2", "Report a lost card", ("v1", "v2")), ("ka1b", "pin-faq.txt", (None, "v1"))],
    ids=["page", "attachment"],
)
async def test_a_complete_listing_tries_what_failed_three_times_once_more(
    kb: httpx.AsyncClient,
    tools: FakeTools,
    engine: AsyncEngine,
    tenant: str,
    *,
    item: str,
    title: str,
    held: tuple[str | None, str],
) -> None:
    """A page or attachment whose fetch failed on three syncs was never asked for again until it was next edited, so
    one that the app could answer again stayed at its old text."""
    src = await source(kb)
    assert (await sync(kb, src["id"]))["status"] == "success"
    if item == "ka2":
        tools.articles["ka2"] |= {"updated_at": "2026-10-09T09:00:00Z", "body": "<p>Block it in the app at once.</p>"}
    else:
        tools.attachments[item] = {"title": title, "updated_at": "2026-10-09T09:00:00Z", "body": "Question 1."}
        tools.articles["ka1"] |= {"updated_at": "2026-10-09T09:00:00Z", "children": ["ka1a", item]}

    async def tried(*, fails: bool, complete: bool) -> tuple[str, list[Any], int, str | None]:
        """A sync's status, the items its errors name, how often it fetched the item and the version held of it."""
        tools.fail = {f"{GET}:{item}": "TOOL_FAILED"} if fails else {}
        tools.calls.clear()
        if complete:
            await last_complete_listing_was(engine, tenant, src["id"], timedelta(days=8))
        run = await sync(kb, src["id"])
        kept = (await items(kb, src["id"])).get(title) or {}
        return run["status"], [e.get("itemTitle") for e in run["errors"]], tools.got().count(item), kept.get("version")

    before, after = held
    failing = ("partial", [title], 1, before)
    assert [await tried(fails=True, complete=False) for _ in range(3)] == [failing] * 3
    assert await tried(fails=True, complete=False) == ("success", [], 0, before), "a sync of changes leaves it"
    assert await tried(fails=True, complete=True) == failing, "the complete listing tries it once and names it"
    assert await tried(fails=False, complete=False) == ("success", [], 0, before), "the listing it failed on settled"
    assert await tried(fails=False, complete=True) == ("success", [], 1, after), "the next one takes it in"
    assert await tried(fails=False, complete=True) == ("success", [], 0, after), "nothing is left to try"


async def test_a_file_over_the_size_limit_is_named_and_leaves_the_copy_held(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """A file the app lists as too large was only a line of the log: the sync ended as a success, nothing gave its
    size, and the copy held from when it was smaller was removed."""
    src = await source(kb)
    assert (await sync(kb, src["id"]))["status"] == "success"
    too_large = {"skipped": "Larger than 25 MB", "skipped_code": "TOO_LARGE"}
    tools.articles["ka2"] |= {"updated_at": "2026-10-08T09:00:00Z", "listed": {**too_large, "size": 31_981_568}}
    tools.articles["ka4"] = {
        "title": "Branch plans", "updated_at": "2026-10-09T09:00:00Z", "body": "", "listed": too_large,
    }  # fmt: skip
    tools.articles["ka5"] = {"title": "Card limits", "updated_at": "2026-10-10T09:00:00Z", "body": "<p>Two a day.</p>"}
    run = await sync(kb, src["id"], full=True)
    named = [(e["itemTitle"], e["errorClass"], e["message"]) for e in run["errors"]]
    assert named == [
        ("Report a lost card", "TOO_LARGE", "Larger than 25 MB: the file is 30.5 MB. Make it smaller or split it."),
        ("Branch plans", "TOO_LARGE", "Larger than 25 MB. Make it smaller or split it."),
    ], run
    assert (run["status"], run["counts"]["failed"], run["counts"]["deleted"]) == ("partial", 2, 0), run
    held = {"Reset a card PIN", "pin-steps.txt", "Report a lost card", "Travel notices", "Card limits"}
    assert set(await items(kb, src["id"])) == held
    after = await sync(kb, src["id"])
    assert (after["status"], after["counts"]["listed"]) == ("success", 0), "the listing that named them has settled"


async def test_what_a_listing_named_before_it_failed_is_taken_in_by_the_next_sync(
    kb: httpx.AsyncClient, tools: FakeTools
) -> None:
    """A listing refused on its second page had already moved its place there, so the next sync ended as a success
    without the first page's articles."""
    tools.fail[f"{LIST}:2"] = "TOOL_FAILED"
    src = await source(kb)
    first = await sync(kb, src["id"])
    assert first["status"] == "failed", first
    second = await sync(kb, src["id"])
    held = {"Reset a card PIN", "pin-steps.txt", "Report a lost card", "Travel notices"}
    assert (second["status"], set(await items(kb, src["id"]))) == ("success", held), listed_from(tools)


@pytest.mark.parametrize(
    ("fault", "status", "taken", "says"),
    [
        ("TOOL_FAILED", "failed", ["ka0", "ka1"], "page 2"),
        ("names itself again", "partial", ["ka0", "ka1"], "page 2"),
        ("AUTH_EXPIRED", "failed", [], "refused its sign-in"),
    ],
)
async def test_a_listing_that_stops_on_a_later_page_takes_in_the_pages_before_it_and_removes_nothing(
    kb: httpx.AsyncClient,
    tools: FakeTools,
    engine: AsyncEngine,
    tenant: str,
    *,
    fault: str,
    status: str,
    taken: list[str],
    says: str,
) -> None:
    """A complete listing that failed on its second page took in nothing of its first, on every sync until the app
    answered to the end, and its run did not say how far it got. A refused sign-in still fetches nothing more."""
    for n in (4, 5):
        tools.articles[f"ka{n}"] = {
            "title": f"Notice {n}", "updated_at": f"2026-10-0{n}T09:00:00Z", "body": f"<p>Notice {n}.</p>",
        }  # fmt: skip
    src = await source(kb)
    base = {"name": "Card help", "owner": "james@harborpine.example", "sourceIds": [src["id"]]}
    kb_id = data(await kb.post("/v1/knowledge-bases", json=base), 201)["id"]
    question = {"kbIds": [kb_id], "question": "unlock a frozen debit card at any branch counter"}
    assert (await sync(kb, src["id"]))["status"] == "success"
    before = set(await items(kb, src["id"]))

    # Page one is now ka0 and ka1, page two ka2 and ka3, and page three ka5 alone.
    tools.articles["ka0"] = {"title": "Card limits", "updated_at": "2026-09-30T09:00:00Z", "body": "<p>Two a day.</p>"}
    changed = "<p>Unlock a frozen debit card at any branch counter.</p>"
    tools.articles["ka1"] |= {"updated_at": "2026-10-01T10:00:00Z", "body": changed}
    del tools.articles["ka4"]
    if fault == "names itself again":
        tools.again = "2"
    else:
        tools.fail[f"{LIST}:2"] = fault
    tools.calls.clear()
    await last_complete_listing_was(engine, tenant, src["id"], timedelta(days=8))
    stopped = await sync(kb, src["id"])
    assert listed_from(tools) == [None, "2"], tools.calls
    assert (stopped["status"], sorted(tools.got())) == (status, taken), stopped
    assert (stopped["counts"]["upserted"], stopped["counts"]["deleted"]) == (len(taken), 0), stopped
    assert any(says in line for line in stopped["log"]), stopped["log"]
    assert set(await items(kb, src["id"])) == before | ({"Card limits"} if taken else set())
    found = data(await kb.post("/v1/knowledge-bases/search", json=question))["passages"]
    assert [p["title"] for p in found] == (["Reset a card PIN"] if taken else []), found

    tools.again = None
    whole = await sync(kb, src["id"])
    assert (whole["status"], whole["counts"]["deleted"]) == ("success", 1), whole
    assert set(await items(kb, src["id"])) == (before | {"Card limits"}) - {"Notice 4"}


async def test_what_a_stopped_listing_brought_in_is_found_by_meaning_when_its_run_ends(
    engine: AsyncEngine, tenant: str, tools: FakeTools, tmp_path: Path
) -> None:
    """A failed run left its new documents without vectors, so a search by meaning missed them until a later pass."""
    with isolation.tenant_wide("test: whether the database has pgvector", tenant_id=tenant):
        if not await PgVectorStore(engine).ready():
            pytest.skip("This PostgreSQL has no pgvector; make db-move-image moves the local stack onto it.")
    files = KnowledgeFiles(tmp_path)
    app = create_kb_app(
        engine,
        auth=Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant),
        files=files,
        agents=StaticAgents(),
        tools=tools,  # type: ignore[arg-type]
        readings=LocalReadings(files),
        embedder=ConceptEmbedder(),
    )
    async with Serving(app, base_url="http://kb") as kb:
        src = await source(kb)
        body = {"name": "Card help", "owner": "james@harborpine.example", "sourceIds": [src["id"]]}
        body |= {"retrieval": {"searchMode": "meaning", "rerank": False}}
        base = data(await kb.post("/v1/knowledge-bases", json=body), 201)
        tools.fail[f"{LIST}:2"] = "TOOL_FAILED"
        stopped = await sync(kb, src["id"])
        assert (stopped["status"], stopped["counts"]["upserted"] > 0) == ("failed", True), stopped
        asked = {"kbIds": [base["id"]], "question": "reset a card PIN"}
        found = data(await kb.post("/v1/knowledge-bases/search", json=asked))
        assert found["lanes"]["ran"] == ["meaning"], found["lanes"]


@pytest.mark.parametrize("too_large", ["ka2", "ka1a"], ids=["an article", "an attachment"])
async def test_a_file_too_large_to_fetch_is_tried_once_until_the_next_complete_listing(
    kb: httpx.AsyncClient, tools: FakeTools, engine: AsyncEngine, tenant: str, *, too_large: str
) -> None:
    src = await source(kb)
    tools.fail[f"{GET}:{too_large}"] = "TOO_LARGE"
    first = await sync(kb, src["id"])
    assert (first["status"], [e["errorClass"] for e in first["errors"]]) == ("partial", ["TOO_LARGE"]), first
    tools.calls.clear()
    second = await sync(kb, src["id"])
    assert (second["status"], tools.got()) == ("success", []), "it would only be refused again"
    await last_complete_listing_was(engine, tenant, src["id"], timedelta(days=8))
    await sync(kb, src["id"])
    assert tools.got() == [too_large], "a complete listing tries it once more"
