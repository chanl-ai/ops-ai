# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1313 bring in Zendesk and keep it current, api layer:
docs/usecases/knowledge/bring-in-zendesk-and-keep-it-current.md. The fake apps run as a dev stack runs them
(python -m fake_apps, holding the sample help centre), the team is set up as `make fake-apps` does it, and the built-in
Zendesk plugin runs in tools-service against the fake. Every change at the help centre is made through the fakes'
control route, as `make fake-apps APP=zendesk DO=...` makes it. No model is called."""

from __future__ import annotations

import asyncio
import importlib
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import asyncpg
from fake_sharepoint_confluence import sample, setup, stack_fakes
from usecase_harness import check, data, dev_user, every_page, finish, in_team, pg_url, sync_now

RUN = int(time.time())
OWNER = "maya@harborpine.example"
OPS = in_team("team_ops")
SECURITY = dev_user("Nadia Petrov", team="team_security")
ZENDESK = "opsai.zendesk"
SOURCE = "help_center"
APP = "zendesk"
# One article read whole, in one language: the path the plugin's get tool calls.
ARTICLE_READ = re.compile(r"/api/v2/help_center/[A-Za-z-]+/articles/(\d+)")
# The article step 5 deletes and the one whose fetch step 7 fails, by the sample's titles.
TRAVEL_EXPENSES = "Travel expenses"
HOLIDAYS = "Holiday closures"


def apps(gw: Any) -> dict[str, dict[str, Any]]:
    return {a["id"]: a for a in every_page(gw, "/v1/apps", headers=OPS)}


def items(k: Any, source_id: str) -> dict[str, dict[str, Any]]:
    return {i["title"]: i for i in every_page(k, f"/v1/sources/{source_id}/items")}


def search(k: Any, kb_id: str, question: str) -> list[dict[str, Any]]:
    return list(data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question}))["passages"])


def base(k: Any, name: str) -> dict[str, Any]:
    return data(k.post("/v1/knowledge-bases", json={"name": f"{name} {RUN}", "owner": OWNER}))


def category_source(k: Any, kb_id: str, name: str, category: str) -> dict[str, Any]:
    body = {
        "type": "tool",
        "name": f"{name} {RUN}",
        "kbIds": [kb_id],
        "config": {"plugin": ZENDESK, "source": SOURCE, "values": {"categories": [category], "attachments": True}},
    }
    made = k.post("/v1/sources", json=body)
    if made.status_code != 201:
        raise SystemExit(f"FAIL the {name} source was not made: {made.status_code} {made.text[:400]}")
    return data(made)


def change(control: Any, do: str, page: str | None = None) -> str:
    done = control.post("/control", json={"app": APP, "do": do, "page": page})
    if done.status_code != 200:
        raise SystemExit(f"FAIL the fake refused {do}: {done.text[:300]}")
    return str(done.json()["said"])


def asked(control: Any, since: int = 0) -> tuple[list[str], list[str], int]:
    """The paths Zendesk was called on since `since` calls, the calls it refused for their credential, and how many
    calls it has answered now."""
    seen = control.get("/asked", params={"app": APP}).json()
    paths = [a["path"] for a in seen["asked"]]
    host = urlsplit(sample_site(control)).hostname or ""
    return paths[since:], [r for r in seen["refused"] if r.startswith(host)], len(paths)


def sample_site(control: Any) -> str:
    return str(control.get("/info").json()[APP]["siteUrl"])


def articles_read(paths: list[str]) -> set[str]:
    return {m.group(1) for p in paths if (m := ARTICLE_READ.fullmatch(p))}


def a_day_since_the_complete_listing(source_id: str) -> str:
    """Sets the source's last complete listing back 25 hours in the run's database: what a day's wait does."""
    then = (datetime.now(UTC) - timedelta(hours=25)).isoformat()

    async def write() -> str:
        db = await asyncpg.connect(pg_url(driver="postgresql"))
        try:
            return str(
                await db.execute(
                    "update kb_sources set config = jsonb_set(config::jsonb, '{lastFullAt}', to_jsonb($1::text))::json"
                    " where id = $2 and config::jsonb ? 'lastFullAt'",
                    then,
                    source_id,
                )
            )
        finally:
            await db.close()

    return asyncio.run(write())


def test_connection(gw: Any, app: str, account: str) -> dict[str, Any]:
    tested = gw.post(f"/v1/apps/{app}/accounts/{account}/test", json={"account": "team"}, headers=OPS)
    return dict(
        (data(tested) or {}).get("health") or {"status": f"http {tested.status_code}", "text": tested.text[:200]}
    )


def sign_in_again(gw: Any, info: dict[str, Any], app: str, account: str) -> int:
    """The team admin connects the account again through the help centre's own sign-in page; the last step's status."""
    started = gw.post(f"/v1/apps/{app}/accounts/{account}/sign-in", json={"account": "team"}, headers=OPS)
    opened = str((data(started) or {}).get("authorizeUrl") or "")
    # fake_sharepoint_confluence puts the fakes' folder on the path, so the browser step is read after it loaded.
    browser_sign_in: Any = importlib.import_module("fake_apps.systems").browser_sign_in
    ca_file = info["settings"]["OPS_EGRESS_CA_FILE"]
    back = browser_sign_in(info["address"], info["port"], opened, ca_file) if started.status_code == 200 else {}
    done = gw.post(
        "/v1/sign-ins/complete", json={"state": back.get("state", ""), "code": back.get("code", "")}, headers=OPS
    )
    return int(done.status_code)


def sync_run_end(k: Any, run_id: str) -> dict[str, Any]:
    """The run once it has ended, read and never asked for again."""
    for _ in range(600):
        run = data(k.get(f"/v1/sync-runs/{run_id}"))
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.5)
    raise SystemExit(f"FAIL the sync run {run_id} has not ended")


def main() -> None:
    # The set-up step for Zendesk is read by name, so this script loads on a tree that does not have it yet.
    connect: Any = getattr(setup, "zendesk", None)
    app = str(getattr(setup, "ZENDESK_APP", ""))
    if connect is None or not app:
        check(
            "1 the set-up command connects Zendesk for the team",
            False,
            "fake_apps.setup has no zendesk(gw, info, admin) and no ZENDESK_APP: the team cannot be signed in",
        )
        finish()
        return
    loan, store = str(sample.CATEGORIES[sample.LOAN]), str(sample.CATEGORIES[sample.STORE])
    fees = sample.by_title(sample.FEES).id
    in_loan = {p.title for p in sample.PAGES if p.area == sample.LOAN} - {sample.RESTRICTED}
    with tempfile.TemporaryDirectory(prefix="uc-1313-") as tmp, stack_fakes(Path(tmp)) as (k, gw, control, info):
        site = urlsplit(info[APP]["siteUrl"])
        allowed = setup.allow(gw, info, SECURITY)
        change(control, "reset")
        signed = connect(gw, info, OPS)
        health = test_connection(gw, app, signed["account"])
        called, refused, _ = asked(control)
        check(
            "1 Zendesk signed in on its own page is Connected, and the help centre saw the team's sign-in on every call",
            all(s in (200, 201, 409) for s in allowed)
            and signed["done"] == 200
            and signed["opened"] == f"{site.hostname}/oauth/authorizations/new"
            and apps(gw).get(app, {}).get("state") == "connected"
            and health.get("status") == "ok"
            and len(called) > 0
            and refused == [],
            {"allowed": allowed, "signed": signed, "state": apps(gw).get(app, {}).get("state"), "health": health,
             "called": called, "refused": refused},
        )  # fmt: skip

        found = k.post("/v1/sources/scopes", json={"plugin": ZENDESK, "source": SOURCE, "query": "loan"})
        offered = [(s["id"], s["title"]) for s in (data(found) or {}).get("scopes", [])]
        policies = base(k, "Loan policies")
        articles = category_source(k, policies["id"], "Loan policies", loan)
        saved = ((data(k.get(f"/v1/sources/{articles['id']}")) or {}).get("config") or {}).get("values") or {}
        check(
            "2 a search for 'loan' offers the Loan policies category only, and the source keeps that one category",
            offered == [(loan, sample.LOAN)] and saved.get("categories") == [loan],
            {"offered": offered, "saved": saved},
        )

        first = sync_now(k, articles["id"])
        held = items(k, articles["id"])
        fee = search(k, policies["id"], "late fee")
        _, refused, before = asked(control)
        check(
            "3 the sync indexes the category's articles and the attachment, none of the other category's, and a "
            "search for 'late fee' quotes 25 dollars with a link to the article in the help centre",
            first["status"] == "success"
            and set(held) == in_loan | {sample.ATTACHMENT}
            and all(i["status"] == "indexed" for i in held.values())
            and any("25 dollars" in p["text"] and str(p.get("url") or "").startswith(info[APP]["siteUrl"]) for p in fee)
            and refused == [],
            {"run": [first["status"], first["counts"], first.get("errors")],
             "items": {t: i["status"] for t, i in held.items()},
             "fee": [(p.get("title"), p.get("url"), p["text"][:60]) for p in fee[:3]], "refused": refused},
        )  # fmt: skip

        change(control, "edit")
        second = sync_now(k, articles["id"])
        since, _, _ = asked(control, before)
        fee = search(k, policies["id"], "late fee")
        check(
            "4 after the article is edited, a sync fetches only that article and search quotes 30 dollars, not 25",
            second["status"] == "success"
            and articles_read(since) == {fees}
            and second["counts"].get("upserted") == 1
            and any("30 dollars" in p["text"] for p in fee)
            and not any("25 dollars" in p["text"] for p in fee),
            {"run": [second["status"], second["counts"]], "read": sorted(articles_read(since)),
             "fee": [p["text"][:60] for p in fee[:3]]},
        )  # fmt: skip

        had = TRAVEL_EXPENSES in items(k, articles["id"])
        change(control, "delete", TRAVEL_EXPENSES)
        waited = a_day_since_the_complete_listing(articles["id"])
        plain = sync_now(k, articles["id"])
        left = items(k, articles["id"])
        meals = search(k, policies["id"], "meals on a trip are repaid")
        check(
            "5 an article deleted in the help centre is gone from the list and from search at a plain sync a day later",
            had
            and waited == "UPDATE 1"
            and plain["status"] == "success"
            and set(left) == (in_loan - {TRAVEL_EXPENSES}) | {sample.ATTACHMENT}
            and not any("40 dollars" in p["text"] for p in meals),
            {"had": had, "waited": waited, "run": [plain["status"], plain["counts"], plain.get("log")],
             "left": sorted(left), "meals": [p["text"][:60] for p in meals[:3]]},
        )  # fmt: skip

        change(control, "sign-out")
        ended = sync_now(k, articles["id"])
        why = [(e.get("phase"), e.get("errorClass")) for e in ended.get("errors") or []]
        said = " ".join(str(e.get("message") or "") for e in ended.get("errors") or [])
        paused = data(k.get(f"/v1/sources/{articles['id']}")) or {}
        fee = search(k, policies["id"], "late fee")
        check(
            "6 a sync after the sign-in ended fails as an expired sign-in at the help centre, the source waits for a "
            "reconnect, and the answers it had stay",
            ended["status"] == "failed"
            and why == [("list", "AUTH_EXPIRED")]
            and str(site.hostname) in said
            and (paused.get("health") or {}).get("state") == "needs_reconnect"
            and set(items(k, articles["id"])) == set(left)
            and any("30 dollars" in p["text"] for p in fee),
            {"run": [ended["status"], ended.get("errors")], "health": paused.get("health"),
             "fee": [p["text"][:60] for p in fee[:3]]},
        )  # fmt: skip
        again = sign_in_again(gw, info, app, signed["account"])
        health = test_connection(gw, app, signed["account"])
        resumed = sync_now(k, articles["id"])
        back = data(k.get(f"/v1/sources/{articles['id']}")) or {}
        check(
            "6b signed in again, the source syncs and is no longer paused",
            again == 200
            and health.get("status") == "ok"
            and resumed["status"] == "success"
            and (back.get("health") or {}).get("state") == "healthy",
            {"again": again, "health": health, "run": [resumed["status"], resumed.get("errors")],
             "source": back.get("health")},
        )  # fmt: skip

        change(control, "slow-down")
        asked_for = k.post(f"/v1/sources/{articles['id']}/sync")
        slowed = sync_run_end(k, data(asked_for)["id"])
        log = " ".join(slowed.get("log") or [])
        check(
            "7 a sync the help centre slowed down says it waits, then ends as success with no second request",
            asked_for.status_code in (200, 202) and slowed["status"] == "success" and "carrying on in" in log,
            {"asked": asked_for.status_code, "run": [slowed["status"], slowed["counts"], slowed.get("log")]},
        )

        in_store = {p.title for p in sample.PAGES if p.area == sample.STORE}
        change(control, "fail", HOLIDAYS)
        operations = base(k, "Store operations")
        stores = category_source(k, operations["id"], "Store operations", store)
        partial = sync_now(k, stores["id"])
        got = {t for t, i in items(k, stores["id"]).items() if i["status"] == "indexed"}
        named = [(e.get("itemTitle"), e.get("phase")) for e in partial.get("errors") or []]
        check(
            "7b when one article's fetch fails, the other articles are indexed and the run names the one that failed",
            partial["status"] == "partial" and got == in_store - {HOLIDAYS} and named == [(HOLIDAYS, "get")],
            {"run": [partial["status"], partial["counts"], partial.get("errors")], "indexed": sorted(got)},
        )

        # Why the article was left out is a line of the sync log, and that line is owned by the sync core, not by
        # this plugin; what a person can rely on here is that the article is in no list and no answer.
        waiver = search(k, policies["id"], "a waiver needs the approval of a branch manager")
        now = items(k, articles["id"])
        check(
            "8 an article only staff may read is not indexed: it is in no list and no answer, beside the ones that are",
            sample.RESTRICTED not in now
            and sample.FEES in now
            and not any("branch manager" in p["text"] for p in waiver),
            {"items": sorted(now), "waiver": [(p.get("title"), p["text"][:60]) for p in waiver[:3]]},
        )
    finish()


if __name__ == "__main__":
    main()
