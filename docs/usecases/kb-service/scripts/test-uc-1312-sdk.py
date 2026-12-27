# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1312 bring in Confluence and keep it current, sdk layer:
docs/usecases/knowledge/bring-in-confluence-and-keep-it-current.md, steps 7b, 7c, 8 and 9. A developer adds the source
with the Python SDK, sees the page whose fetch failed named and then fetched, puts an exclude rule on and takes it off,
and reads the limits a website source starts with. The fake apps and the team's sign-in are set up as in the api layer.
No model is called."""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from fake_sharepoint_confluence import sample, setup, stack_fakes
from usecase_harness import ROOT, check, dev_user, finish, in_team, until

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI

RUN = int(time.time())
OWNER = "maya@harborpine.example"
OPS = in_team("team_ops")
SECURITY = dev_user("Nadia Petrov", team="team_security")
HOLIDAYS = "Holiday closures"


def main() -> None:
    in_store = {p.title for p in sample.PAGES if p.area == sample.STORE}
    with tempfile.TemporaryDirectory(prefix="uc-1312-sdk-") as tmp, stack_fakes(Path(tmp)) as (k, gw, control, info):
        setup.allow(gw, info, SECURITY)
        control.post("/control", json={"app": "confluence", "do": "reset"})
        setup.confluence(gw, info, OPS)
        control.post("/control", json={"app": "confluence", "do": "fail", "page": HOLIDAYS})
        # The stack under test names the person by the team header alone, so the client carries it itself.
        with httpx.Client(headers=OPS, timeout=60) as team_http:
            ops = OpsAI.anonymous("http://127.0.0.1", services={"kb": str(k.base_url).rstrip("/")}, http=team_http)
            kb: Any = ops.raw.kb

            def synced(source_id: str) -> dict[str, Any]:
                run_id = kb.sources_sync(source_id, {"full": False})["id"]
                ended = until(
                    lambda: next(
                        (r for r in [kb.sources_get_run(run_id)] if r["status"] not in ("queued", "running")), None
                    ),
                    timeout=300,
                )
                if ended is None:
                    raise SystemExit(f"FAIL the sync run {run_id} has not ended")
                return ended

            def held(source_id: str) -> set[str]:
                return {i["title"] for i in kb.sources_list_items(source_id)["data"] if i["status"] == "indexed"}

            base = kb.knowledge_bases_create({"name": f"Store operations {RUN}", "owner": OWNER})
            values = {"spaces": [sample.SPACES[sample.STORE]], "attachments": True}
            source = kb.sources_create(
                {
                    "type": "tool",
                    "name": f"Store operations {RUN}",
                    "kbIds": [base["id"]],
                    "config": {"plugin": "opsai.confluence", "source": "spaces", "values": values},
                }
            )["id"]

            first = synced(source)
            named = [(e.get("itemTitle"), e.get("phase")) for e in first.get("errors") or []]
            check(
                "7b the SDK's run ends partial, names the page whose fetch failed, and holds the others",
                first["status"] == "partial" and named == [(HOLIDAYS, "get")] and held(source) == in_store - {HOLIDAYS},
                {"run": [first["status"], first.get("errors")], "held": sorted(held(source))},
            )
            control.post("/control", json={"app": "confluence", "do": "reset"})
            second = synced(source)
            check(
                "7c the SDK's next sync brings that page in and ends as success",
                second["status"] == "success" and held(source) == in_store,
                {"run": [second["status"], second["counts"]], "held": sorted(held(source))},
            )

            kb.sources_update(
                source, {"rules": [{"id": "r1", "kind": "exclude", "field": "title", "value": HOLIDAYS}]}
            )
            synced(source)
            without = held(source)
            kb.sources_update(source, {"rules": []})
            back = synced(source)
            check(
                "8 an exclude rule saved with the SDK takes its page out, and taking the rule off brings the page back",
                without == in_store - {HOLIDAYS} and held(source) == in_store and back["status"] == "success",
                {"with the rule": sorted(without), "after": sorted(held(source)), "run": back["counts"]},
            )

            website = next((s for s in kb.sources_kinds() if s.get("site")), {})
            limits = {n: (website.get("inputs") or {}).get(n) or {} for n in ("depth", "max_pages", "rate")}
            check(
                "9 the kinds the SDK lists say a website is read three links deep, to 1,000 pages, one page a second, "
                "and the most each takes",
                {n: f.get("default") for n, f in limits.items()} == {"depth": 3, "max_pages": 1000, "rate": 1}
                and all(m in limits[n].get("description", "") for n, m in
                        (("depth", "at most 5"), ("max_pages", "at most 5,000"), ("rate", "at most 5"))),
                limits,
            )  # fmt: skip
    finish()


if __name__ == "__main__":
    main()
