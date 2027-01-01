# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1400 see how far a sync is, what failed and try it again, api layer:
docs/usecases/knowledge/sync-progress-and-failures.md. Own platform-service, kb-service, files-service and
documents-service; people sign in, so a viewer and another team's person are refused by the service. No model is
called. Each check reads what the source page's Sync panel reads: the newest run, the failed items, the source."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

import real_documents as docs
from usecase_harness import PLATFORM_PORT, bearer, check, data, finish, kb, platform, put_in_files, signed_in

RUN = str(int(time.time()))[-6:]
FEES = b"# Wire fees\n\nAn outgoing wire costs 25 dollars."
BUILDER, VIEWER, OUTSIDER = "j.richardson@harborpine.example", "r.menon@harborpine.example", "s.adeyemi@harborpine.example"


def ended(k: Any, run_id: str, who: dict[str, str]) -> dict[str, Any]:
    """The run once it is neither queued nor running."""
    deadline = time.monotonic() + 240
    while True:
        run = data(k.get(f"/v1/sync-runs/{run_id}", headers=who))
        if run["status"] not in ("queued", "running") or time.monotonic() > deadline:
            return run
        time.sleep(2)


def newest(k: Any, source: str, who: dict[str, str]) -> tuple[dict[str, Any] | None, int]:
    """The newest run and the service's count of runs, as the panel asks: one row, newest first."""
    page = data(k.get(f"/v1/sources/{source}/runs", params={"page": 1, "pageSize": 1}, headers=who))
    return (page["data"][0] if page["data"] else None), page["pagination"]["total"]


def named(run: dict[str, Any] | None) -> list[tuple[str | None, bool]]:
    """The files a run names in its errors, each with whether it gives a reason: what the panel lists."""
    return [(e.get("itemTitle"), bool(e.get("message"))) for e in (run or {}).get("errors") or [] if e.get("itemTitle") or e.get("itemId")]


def main() -> None:
    sign_in = {"OPS_AUTH_MODE": "platform", "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}"}
    with tempfile.TemporaryDirectory(prefix="uc-1400-") as tmp, platform() as (people, _inner), kb(Path(tmp) / "files", env=sign_in) as k:
        builder = bearer(signed_in(people, BUILDER), "team_ops")
        viewer = bearer(signed_in(people, VIEWER), "team_ops")
        outsider = bearer(signed_in(people, OUTSIDER), "team_security")

        def source_of(who: dict[str, str]) -> dict[str, Any]:
            return data(k.get(f"/v1/sources/{source}", headers=who))

        base = data(k.post("/v1/knowledge-bases", json={"name": f"Fees {RUN}", "owner": BUILDER}, headers=builder))["id"]
        ids = [
            put_in_files(k.files_url, "fees.md", FEES, mime="text/markdown"),
            # A PDF that asks for a password cannot be read.
            put_in_files(k.files_url, "broken.pdf", docs.locked_pdf(), mime="application/pdf"),
        ]
        source = data(k.post("/v1/sources", json={"type": "file", "name": f"Fee files {RUN}", "fileIds": ids, "kbIds": [base]}, headers=builder))["id"]
        none, runs_before = newest(k, source, builder)
        check("1 before any sync the source has no run and no failed file", none is None and runs_before == 0 and source_of(builder)["itemsFailed"] == 0, {"run": none, "runs": runs_before})

        first = ended(k, data(k.post(f"/v1/sources/{source}/sync", headers=builder))["id"], builder)
        run, _ = newest(k, source, builder)
        check("2 the newest run is the sync that ended, with one failed file counted", run is not None and run["id"] == first["id"] and first["status"] == "partial" and first["counts"].get("failed") == 1, {"status": first["status"], "counts": first["counts"]})

        detail = source_of(builder)
        check("3 that run names the failed file with a reason, and the source counts one failed and one ready", named(run) == [("broken.pdf", True)] and (detail["itemsFailed"], detail["itemsIndexed"]) == (1, 1) and detail["canEdit"] is True, {"named": named(run), "errors": (run or {}).get("errors"), "itemsFailed": detail["itemsFailed"], "itemsIndexed": detail["itemsIndexed"], "canEdit": detail["canEdit"]})

        # A viewer reads the same progress and is told they may not change the source; the service refuses Try again.
        seen = source_of(viewer)
        seen_run, runs_then = newest(k, source, viewer)
        refused = k.post(f"/v1/sources/{source}/sync", json={"retry": True}, headers=viewer)
        _, runs_after = newest(k, source, builder)
        check("4a a viewer sees the run and the failed file, and is told they may not change the source", seen["canEdit"] is False and seen_run is not None and seen_run["id"] == first["id"] and named(seen_run) == [("broken.pdf", True)] and seen["itemsFailed"] == 1, {"canEdit": seen["canEdit"], "named": named(seen_run)})
        check("4b Try again from a viewer is refused and starts no run", refused.status_code == 403 and runs_after == runs_then, {"status": refused.status_code, "runs": (runs_then, runs_after)})

        blocked = [k.get(f"/v1/sources/{source}/runs", headers=outsider).status_code, k.post(f"/v1/sources/{source}/sync", json={"retry": True}, headers=outsider).status_code]
        check("5 a person of another team sees no run of the source and cannot try again", all(code in (403, 404) for code in blocked), blocked)

        # Try again as the builder: a run of its own that reads only the failed file.
        asked = k.post(f"/v1/sources/{source}/sync", json={"retry": True}, headers=builder)
        again = ended(k, data(asked)["id"], builder) if asked.status_code in (200, 202) else {}
        latest, runs_now = newest(k, source, builder)
        check("6a Try again queues a run of its own, the newest, started as a retry", asked.status_code in (200, 202) and latest is not None and latest["id"] == again.get("id") != first["id"] and again.get("trigger") == "retry" and runs_now == runs_after + 1, {"status": asked.status_code, "trigger": again.get("trigger"), "runs": (runs_after, runs_now)})
        counts = again.get("counts") or {}
        after = source_of(builder)
        check("6b it reads only the failed file again: fees.md is left unchanged, broken.pdf fails again by name, and the counts stay one and one", (counts.get("unchanged"), counts.get("upserted"), counts.get("failed")) == (1, 0, 1) and named(latest) == [("broken.pdf", True)] and (after["itemsFailed"], after["itemsIndexed"]) == (1, 1), {"counts": counts, "named": named(latest), "itemsFailed": after["itemsFailed"], "itemsIndexed": after["itemsIndexed"]})


main()
finish()
