# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-2 keep a document's trust current, cli layer: docs/usecases/kb-service/keep-a-document-trusted.md, steps 1,
2, 3 and 6 with `opsai kb doc` and `opsai kb bulk`. The CLI has no command that marks a document outdated or lists what
needs a check. Own kb-service; no model is called."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, finish, kb

QUESTION = "outgoing domestic wire costs"
NOTE = "The fee changed in November."


def main() -> None:
    today = datetime.now(UTC).date()
    due = (today + timedelta(days=90)).isoformat()
    with tempfile.TemporaryDirectory(prefix="uc-kb-2-cli-") as tmp, kb(Path(tmp) / "files") as k:
        config = Path(tmp) / "ops-config.json"
        kb_url = str(k.base_url).rstrip("/")
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": {"kb": kb_url}}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))
        env = {**os.environ, "OPS_CONFIG": str(config)}
        env.pop("VIRTUAL_ENV", None)

        def opsai(*args: str) -> Any:
            argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", *args, "--json"]
            ran = subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=300)
            if ran.returncode != 0:
                return {"error": ran.stderr[-400:]}
            return json.loads(ran.stdout)

        base = str(opsai("create", "Payment pages", "--owner", "maya@harborpine.example").get("id"))
        source = str(opsai("add-source", "Payment pages feed", "--kb", base).get("id"))

        def push(name: str, title: str, text: str) -> str:
            reply = opsai("push", source, "--name", name, "--title", title, "--text", text)
            return str((reply.get("item") or {}).get("id"))

        wire = push("wire-fees", "Wire fees", "An outgoing domestic wire costs 25 dollars.")
        card = push("card-limits", "Card limits", "A debit card withdraws 500 dollars a day.")

        def row(item: str) -> dict[str, Any]:
            rows = opsai("documents", base)
            return next((r for r in rows if r["id"] == item), {}) if isinstance(rows, list) else {}

        def cited() -> bool:
            return any(p.get("title") == "Wire fees" for p in opsai("search", base, QUESTION).get("passages", []))

        opsai("doc", "verify", wire, "--until", due)
        shown = row(wire)
        check(
            "1 verified with a review date, the document lists as verified until that date",
            (shown.get("state"), shown.get("reviewDue")) == ("verified", due),
            shown,
        )
        check("2 search cites the verified document", cited(), "Wire fees was not cited")

        flagged = opsai("doc", "flag", wire, "--kind", "outdated", "--note", NOTE)
        check(
            "3 flagged outdated with a note, it shows Check requested and is still cited",
            "error" not in flagged and row(wire).get("state") == "check_requested" and cited(),
            {"flag": flagged, "row": row(wire)},
        )

        opsai("doc", "verify", card, "--until", due)
        yesterday = (today - timedelta(days=1)).isoformat()
        set_back = opsai("bulk", "review", card, "--review-due", yesterday)
        shown = row(card)
        check(
            "6 with its review date past, verification has expired: review overdue",
            (shown.get("state"), shown.get("staleReason")) == ("verification_expired", "Review overdue"),
            {"bulk": set_back, "row": shown},
        )
    finish()


main()
