# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1312 bring in Confluence and keep it current, api layer:
docs/usecases/knowledge/bring-in-confluence-and-keep-it-current.md. The fake apps run as a dev stack runs them
(python -m fake_apps, holding the sample space), the team is set up as `make fake-apps` and the form in Apps do it, and
the built-in Confluence plugin runs in tools-service against the fake. Every change at the site is made through the
fakes' control route, as `make fake-apps APP=confluence DO=...` makes it. No model is called."""

from __future__ import annotations

import asyncio
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import asyncpg
from fake_sharepoint_confluence import CONFLUENCE_APP, sample, setup, stack_fakes
from usecase_harness import check, data, dev_user, every_page, finish, in_team, pg_url, sync_now

RUN = int(time.time())
OWNER = "maya@harborpine.example"
OPS = in_team("team_ops")
SECURITY = dev_user("Nadia Petrov", team="team_security")
CONFLUENCE = "opsai.confluence"
SOURCE = "spaces"
APP = "confluence"
# One page read whole: the path the plugin's get tool calls. An attachment's id is not a number.
PAGE_READ = re.compile(r".*/rest/api/content/(\d+)")
# The page step 5 deletes and the one whose fetch step 7 fails, by the sample's titles.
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


def space_source(k: Any, kb_id: str, name: str, space: str) -> dict[str, Any]:
    body = {
        "type": "tool",
        "name": f"{name} {RUN}",
        "kbIds": [kb_id],
        "config": {"plugin": CONFLUENCE, "source": SOURCE, "values": {"spaces": [space], "attachments": True}},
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
    """The paths Confluence was called on since `since` calls, the calls it refused for their credential, and how many
    calls it has answered now."""
    seen = control.get("/asked", params={"app": APP}).json()
    paths = [a["path"] for a in seen["asked"]]
    host = urlsplit(str(control.get("/info").json()[APP]["siteUrl"])).hostname or ""
    return paths[since:], [r for r in seen["refused"] if r.startswith(host)], len(paths)


def pages_read(paths: list[str]) -> set[str]:
    return {m.group(1) for p in paths if (m := PAGE_READ.fullmatch(p))}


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


def sync_run_end(k: Any, run_id: str) -> dict[str, Any]:
    """The run once it has ended, read and never asked for again."""
    for _ in range(600):
        run = data(k.get(f"/v1/sync-runs/{run_id}"))
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.5)
    raise SystemExit(f"FAIL the sync run {run_id} has not ended")


def main() -> None:
    loan, store = sample.SPACES[sample.LOAN], sample.SPACES[sample.STORE]
    fees = sample.by_title(sample.FEES).id
    in_loan = {p.title for p in sample.PAGES if p.area == sample.LOAN}
    with tempfile.TemporaryDirectory(prefix="uc-1312-") as tmp, stack_fakes(Path(tmp)) as (k, gw, control, info):
        site = urlsplit(info[APP]["siteUrl"])
        allowed = setup.allow(gw, info, SECURITY)
        change(control, "reset")
        entered = setup.confluence(gw, info, OPS)
        called, refused, _ = asked(control)
        check(
            "1 Confluence turned on with an account's email and API token is Connected, and the site saw the team's "
            "credential on every call",
            all(s in (200, 201, 409) for s in allowed)
            and entered["on"] == 200
            and (entered["health"] or {}).get("status") == "ok"
            and apps(gw).get(CONFLUENCE_APP, {}).get("state") == "connected"
            and len(called) > 0
            and refused == [],
            {"allowed": allowed, "entered": entered, "state": apps(gw).get(CONFLUENCE_APP, {}).get("state"),
             "called": called, "refused": refused},
        )  # fmt: skip

        found = k.post("/v1/sources/scopes", json={"plugin": CONFLUENCE, "source": SOURCE, "query": "loan"})
        offered = [(s["id"], s["title"]) for s in (data(found) or {}).get("scopes", [])]
        policies = base(k, "Loan policies")
        pages = space_source(k, policies["id"], "Loan policies", loan)
        saved = ((data(k.get(f"/v1/sources/{pages['id']}")) or {}).get("config") or {}).get("values") or {}
        check(
            "2 a search for 'loan' offers the Loan policies space only, and the source keeps that one space with its "
            "attachments",
            offered == [(loan, sample.LOAN)] and saved.get("spaces") == [loan] and saved.get("attachments") is True,
            {"offered": offered, "saved": saved},
        )

        first = sync_now(k, pages["id"])
        held = items(k, pages["id"])
        fee = search(k, policies["id"], "late fee")
        schedule = search(k, policies["id"], "pricing committee approved the fee schedule")
        _, refused, before = asked(control)
        check(
            "3 the sync indexes the space's pages and the attachment, none of the other space's, and a search for "
            "'late fee' quotes 25 dollars with a link to the page in Confluence",
            first["status"] == "success"
            and set(held) == in_loan | {sample.ATTACHMENT}
            and all(i["status"] == "indexed" for i in held.values())
            and any("25 dollars" in p["text"] and str(p.get("url") or "").startswith(info[APP]["siteUrl"]) for p in fee)
            and refused == [],
            {"run": [first["status"], first["counts"], first.get("errors")],
             "items": {t: i["status"] for t, i in held.items()},
             "fee": [(p.get("title"), p.get("url"), p["text"][:60]) for p in fee[:3]], "refused": refused},
        )  # fmt: skip
        check(
            "3b the attachment's text is found too",
            any("pricing committee" in p["text"] for p in schedule),
            [(p.get("title"), p["text"][:60]) for p in schedule[:3]],
        )

        change(control, "edit")
        second = sync_now(k, pages["id"])
        since, _, _ = asked(control, before)
        fee = search(k, policies["id"], "late fee")
        check(
            "4 after the page is edited, a sync fetches only that page and search quotes 30 dollars, not 25",
            second["status"] == "success"
            and pages_read(since) == {fees}
            and second["counts"].get("upserted") == 1
            and any("30 dollars" in p["text"] for p in fee)
            and not any("25 dollars" in p["text"] for p in fee),
            {"run": [second["status"], second["counts"]], "read": sorted(pages_read(since)), "asked": since,
             "fee": [p["text"][:60] for p in fee[:3]]},
        )  # fmt: skip

        had = TRAVEL_EXPENSES in items(k, pages["id"])
        change(control, "delete", TRAVEL_EXPENSES)
        waited = a_day_since_the_complete_listing(pages["id"])
        plain = sync_now(k, pages["id"])
        left = items(k, pages["id"])
        meals = search(k, policies["id"], "meals on a trip are repaid")
        check(
            "5 a page deleted in Confluence is gone from the list and from search at a plain sync a day later",
            had
            and waited == "UPDATE 1"
            and plain["status"] == "success"
            and set(left) == (in_loan - {TRAVEL_EXPENSES}) | {sample.ATTACHMENT}
            and not any("40 dollars" in p["text"] for p in meals),
            {"had": had, "waited": waited, "run": [plain["status"], plain["counts"], plain.get("log")],
             "left": sorted(left), "meals": [p["text"][:60] for p in meals[:3]]},
        )  # fmt: skip

        change(control, "sign-out")
        ended = sync_now(k, pages["id"])
        why = [(e.get("phase"), e.get("errorClass")) for e in ended.get("errors") or []]
        said = " ".join(str(e.get("message") or "") for e in ended.get("errors") or [])
        paused = data(k.get(f"/v1/sources/{pages['id']}")) or {}
        fee = search(k, policies["id"], "late fee")
        _, refused, _ = asked(control)
        check(
            "6 a sync after the API token was revoked fails as an expired sign-in at the site, the source waits for a "
            "reconnect, and the answers it had stay",
            ended["status"] == "failed"
            and why == [("list", "AUTH_EXPIRED")]
            and str(site.hostname) in said
            and (paused.get("health") or {}).get("state") == "needs_reconnect"
            and set(items(k, pages["id"])) == set(left)
            and any("30 dollars" in p["text"] for p in fee),
            {"run": [ended["status"], ended.get("errors")], "health": paused.get("health"),
             "fee": [p["text"][:60] for p in fee[:3]], "refused": refused},
        )  # fmt: skip
        # The account's new API token, as its owner would read it at the site and enter it in Apps.
        renewed = setup.confluence(gw, control.get("/info").json(), OPS)
        resumed = sync_now(k, pages["id"])
        back = data(k.get(f"/v1/sources/{pages['id']}")) or {}
        check(
            "6b connected again with the account's new API token, the source syncs and is no longer paused",
            renewed["on"] == 200
            and renewed["account"] == entered["account"]
            and (renewed["health"] or {}).get("status") == "ok"
            and resumed["status"] == "success"
            and (back.get("health") or {}).get("state") == "healthy",
            {"renewed": renewed, "first": entered["account"], "run": [resumed["status"], resumed.get("errors")],
             "source": back.get("health")},
        )  # fmt: skip

        change(control, "slow-down")
        asked_for = k.post(f"/v1/sources/{pages['id']}/sync")
        slowed = sync_run_end(k, data(asked_for)["id"])
        log = " ".join(slowed.get("log") or [])
        check(
            "7 a sync the site slowed down says it waits, then ends as success with no second request",
            asked_for.status_code in (200, 202) and slowed["status"] == "success" and "carrying on in" in log,
            {"asked": asked_for.status_code, "run": [slowed["status"], slowed["counts"], slowed.get("log")]},
        )

        in_store = {p.title for p in sample.PAGES if p.area == sample.STORE}
        change(control, "fail", HOLIDAYS)
        operations = base(k, "Store operations")
        stores = space_source(k, operations["id"], "Store operations", store)
        partial = sync_now(k, stores["id"])
        got = {t for t, i in items(k, stores["id"]).items() if i["status"] == "indexed"}
        named = [(e.get("itemTitle"), e.get("phase")) for e in partial.get("errors") or []]
        check(
            "7b when one page's fetch fails, the other pages are indexed and the run names the one that failed",
            partial["status"] == "partial" and got == in_store - {HOLIDAYS} and named == [(HOLIDAYS, "get")],
            {"run": [partial["status"], partial["counts"], partial.get("errors")], "indexed": sorted(got)},
        )

        change(control, "reset")
        _, _, before = asked(control)
        next_run = sync_now(k, stores["id"])
        since, _, _ = asked(control, before)
        by_title = {i["title"]: i for i in items(k, stores["id"]).values()}
        check(
            "7c the next plain sync fetches the page that failed and no other, and ends as success",
            next_run["status"] == "success"
            and pages_read(since) == {sample.by_title(HOLIDAYS).id}
            and {t for t, i in by_title.items() if i["status"] == "indexed"} == in_store,
            {"run": [next_run["status"], next_run["counts"], next_run.get("errors")], "read": sorted(pages_read(since)),
             "items": {t: i["status"] for t, i in by_title.items()}},
        )  # fmt: skip

        def with_rules(rules: list[dict[str, str]]) -> tuple[dict[str, Any], set[str], set[str]]:
            """The rules saved and a plain sync run: the run, the pages held, and the pages read from the site."""
            data(k.patch(f"/v1/sources/{stores['id']}", json={"rules": rules}))
            _, _, before = asked(control)
            run = sync_now(k, stores["id"])
            return run, set(items(k, stores["id"])), pages_read(asked(control, before)[0])

        out, without, _ = with_rules([{"id": "r1", "kind": "exclude", "field": "title", "value": HOLIDAYS}])
        back, again, read = with_rules([])
        check(
            "8 an exclude rule takes its page out at the next plain sync, and taking the rule off brings back that page "
            "and reads no other",
            out["status"] == back["status"] == "success"
            and without == in_store - {HOLIDAYS}
            and again == in_store
            and read == {sample.by_title(HOLIDAYS).id},
            {"with the rule": sorted(without), "after": sorted(again), "read": sorted(read),
             "runs": [out["counts"], back["counts"], back.get("log")]},
        )  # fmt: skip
        settled, same, read = with_rules([])
        check(
            "8b saving the same rules again and syncing reads no page and removes none",
            settled["status"] == "success" and same == in_store and read == set(),
            {"run": settled["counts"], "read": sorted(read)},
        )
    finish()


if __name__ == "__main__":
    main()
