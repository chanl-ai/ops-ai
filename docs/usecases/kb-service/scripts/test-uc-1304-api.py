# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1304 an app that starts with the stack syncs, changes and loses a page, api layer:
docs/usecases/knowledge/an-app-on-the-stack-syncs-changes-and-loses-a-page.md. The fake apps run as a dev stack runs
them (python -m fake_apps, holding the sample space), the team is set up as `make fake-apps` does it, and the built-in
Confluence plugin runs in tools-service against the fake. Every change at the app is made through the fakes' control
route, as `make fake-apps APP=confluence DO=...` makes it. No model is called."""

from __future__ import annotations

import asyncio
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
from fake_sharepoint_confluence import CONFLUENCE_APP, SHAREPOINT_APP, sample, setup, stack_fakes
from usecase_harness import check, data, dev_user, every_page, finish, in_team, pg_url, sync_now

RUN = int(time.time())
OWNER = "maya@harborpine.example"
OPS = in_team("team_ops")
SECURITY = dev_user("Nadia Petrov", team="team_security")
CONFLUENCE = "opsai.confluence"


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
        "config": {"plugin": CONFLUENCE, "source": "spaces", "values": {"spaces": [space], "attachments": True}},
    }
    made = k.post("/v1/sources", json=body)
    if made.status_code != 201:
        raise SystemExit(f"FAIL the {name} source was not made: {made.status_code} {made.text[:400]}")
    return data(made)


def change(control: Any, do: str, app: str = "confluence") -> str:
    done = control.post("/control", json={"app": app, "do": do})
    if done.status_code != 200:
        raise SystemExit(f"FAIL the fake refused {do}: {done.text[:300]}")
    return str(done.json()["said"])


def page_reads(control: Any, since: int) -> tuple[set[str], int]:
    """The Confluence page ids read since `since` calls, and how many calls the fake has answered now."""
    asked = control.get("/asked", params={"app": "confluence"}).json()["asked"]
    read = {a["path"].rsplit("/", 1)[-1] for a in asked[since:] if "/rest/api/content/" in a["path"]}
    return {p for p in read if p.isdigit()}, len(asked)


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


def main() -> None:
    loan, store = sample.SPACES[sample.LOAN], sample.SPACES[sample.STORE]
    in_loan = {p.title for p in sample.PAGES if p.area == sample.LOAN}
    with tempfile.TemporaryDirectory(prefix="uc-1304-") as tmp, stack_fakes(Path(tmp)) as (k, gw, control, info):
        allowed = setup.allow(gw, info, SECURITY)
        signed = setup.sharepoint(gw, info, OPS)
        change(control, "reset")
        shown = apps(gw)
        sharepoint, confluence = shown.get(SHAREPOINT_APP, {}), shown.get(CONFLUENCE_APP, {})
        check(
            "1 after the set-up command, Apps shows SharePoint connected and Confluence available to turn on",
            all(s in (200, 201, 409) for s in allowed)
            and signed["done"] == 200
            and sharepoint.get("state") == "connected"
            and confluence.get("state") is None
            and (confluence.get("plugin") or {}).get("teamOn") is False,
            {"allowed": allowed, "signed": signed, "sharepoint": sharepoint.get("state"),
             "confluence": [confluence.get("state"), (confluence.get("plugin") or {}).get("teamOn")]},
        )  # fmt: skip

        entered = setup.confluence(gw, info, OPS)
        check(
            "2 Confluence turned on with the printed address, email and token is connected",
            entered["on"] == 200
            and (entered["health"] or {}).get("status") == "ok"
            and apps(gw).get(CONFLUENCE_APP, {}).get("state") == "connected",
            {"entered": entered, "state": apps(gw).get(CONFLUENCE_APP, {}).get("state")},
        )

        found = k.post("/v1/sources/scopes", json={"plugin": CONFLUENCE, "source": "spaces", "query": "loan"})
        offered = [(s["id"], s["title"]) for s in (data(found) or {}).get("scopes", [])]
        policies = base(k, "Loan policies")
        pages = space_source(k, policies["id"], "Loan policies", loan)
        first = sync_now(k, pages["id"])
        held = items(k, pages["id"])
        check(
            "3 a search for 'loan' offers the Loan policies space only, and its sync indexes its pages and the "
            "attachment, none of the other area's",
            offered == [(loan, sample.LOAN)]
            and first["status"] == "success"
            and set(held) == in_loan | {sample.ATTACHMENT}
            and all(i["status"] == "indexed" for i in held.values()),
            {"offered": offered, "run": [first["status"], first["counts"], first.get("errors")],
             "items": {t: i["status"] for t, i in held.items()}},
        )  # fmt: skip

        fee = search(k, policies["id"], "late fee")
        check(
            "4 a search for 'late fee' quotes 25 dollars and links to the page in the app",
            any("25 dollars" in p["text"] and str(p.get("url") or "").startswith(info["confluence"]["siteUrl"]) for p in fee),
            [(p.get("title"), p.get("url"), p["text"][:60]) for p in fee[:3]],
        )  # fmt: skip
        schedule = search(k, policies["id"], "pricing committee approved the fee schedule")
        check(
            "4b the attachment's text is found too",
            any("pricing committee" in p["text"] for p in schedule),
            [(p.get("title"), p["text"][:60]) for p in schedule[:3]],
        )

        _, before = page_reads(control, 0)
        change(control, "edit")
        second = sync_now(k, pages["id"])
        read, _ = page_reads(control, before)
        fee = search(k, policies["id"], "late fee")
        check(
            "5 after the page is edited, a sync fetches only that page and search quotes 30 dollars, not 25",
            second["status"] == "success"
            and read == {sample.by_title(sample.FEES).id}
            and second["counts"].get("upserted") == 1
            and any("30 dollars" in p["text"] for p in fee)
            and not any("25 dollars" in p["text"] for p in fee),
            {"run": [second["status"], second["counts"]], "read": sorted(read), "fee": [p["text"][:60] for p in fee[:3]]},
        )  # fmt: skip

        operations = base(k, "Store operations")
        stores = space_source(k, operations["id"], "Store operations", store)
        sync_now(k, stores["id"])
        had = sample.KING_STREET in items(k, stores["id"])
        change(control, "delete")
        waited = a_day_since_the_complete_listing(stores["id"])
        plain = sync_now(k, stores["id"])
        left = items(k, stores["id"])
        hours = search(k, operations["id"], "King Street opens at nine")
        check(
            "6 a page deleted in the app is gone from the list and from search at a plain sync a day later",
            had
            and waited == "UPDATE 1"
            and plain["status"] == "success"
            and sample.KING_STREET not in left
            and len(left) == 2
            and not any("King Street" in p["text"] for p in hours),
            {"had": had, "waited": waited, "run": [plain["status"], plain["counts"], plain.get("log")],
             "left": sorted(left), "hours": [p["text"][:60] for p in hours[:3]]},
        )  # fmt: skip

        change(control, "slow-down")
        asked = k.post(f"/v1/sources/{stores['id']}/sync")
        slowed = sync_run_end(k, data(asked)["id"])
        log = " ".join(slowed.get("log") or [])
        check(
            "7 a sync the app slowed down says it waits, then ends as success with no second request",
            asked.status_code in (200, 202) and slowed["status"] == "success" and "carrying on in" in log,
            {"asked": asked.status_code, "run": [slowed["status"], slowed["counts"], slowed.get("log")]},
        )
    finish()


def sync_run_end(k: Any, run_id: str) -> dict[str, Any]:
    """The run once it has ended, read and never asked for again."""
    for _ in range(600):
        run = data(k.get(f"/v1/sync-runs/{run_id}"))
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.5)
    raise SystemExit(f"FAIL the sync run {run_id} has not ended")


if __name__ == "__main__":
    main()
