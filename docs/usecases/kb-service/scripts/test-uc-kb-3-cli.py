# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-3 clean up a knowledge base's documents, cli layer:
docs/usecases/kb-service/clean-up-a-bases-documents.md, steps 2 to 6 with `opsai kb bulk` and `opsai kb doc restore`.
The CLI has no view filters and no export. Own kb-service; no model is called."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, finish, kb

QUESTION = "outgoing domestic wire costs"
OWNER = "r.menon@harborpine.example"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-kb-3-cli-") as tmp, kb(Path(tmp) / "files") as k:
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

        base = str(opsai("create", "Branch pages", "--owner", "maya@harborpine.example").get("id"))
        source = str(opsai("add-source", "Branch pages feed", "--kb", base).get("id"))

        def push(name: str, title: str, text: str) -> str:
            reply = opsai("push", source, "--name", name, "--title", title, "--text", text)
            return str((reply.get("item") or {}).get("id"))

        wire = push("wire-fees", "Wire fees", "An outgoing domestic wire costs 25 dollars.")
        card = push("card-limits", "Card limits", "A debit card withdraws 500 dollars a day.")
        hours = push("branch-hours", "Branch hours", "Branches open at nine on weekdays.")

        def rows() -> dict[str, dict[str, Any]]:
            found = opsai("documents", base)
            return {r["id"]: r for r in found} if isinstance(found, list) else {}

        def cited() -> bool:
            return any(p.get("title") == "Wire fees" for p in opsai("search", base, QUESTION).get("passages", []))

        opsai("doc", "verify", wire)
        owned = opsai("bulk", "owner", wire, card, "--owner", OWNER)
        seen = rows()
        check(
            "2 an owner set on two documents shows on both, each named in the result",
            owned.get("done") == 2
            and sorted(r["title"] for r in owned.get("results", [])) == ["Card limits", "Wire fees"]
            and [seen.get(i, {}).get("owner") for i in (wire, card)] == [OWNER, OWNER],
            {"result": owned, "owners": {i: r.get("owner") for i, r in seen.items()}},
        )
        check("setup: the base cites Wire fees before it is retired", cited(), "not cited")
        retired = opsai("bulk", "retire", wire, card)
        check(
            "3 two retired documents leave the list",
            retired.get("done") == 2 and set(rows()) == {hours},
            {"result": retired, "listed": list(rows())},
        )
        check("4 search does not cite a retired document's fact", not cited(), "Wire fees was cited")

        push("wire-fees", "Wire fees", "An outgoing domestic wire costs 30 dollars.")
        synced = opsai("sync", source, "--wait")
        check(
            "5 a sync after the retired document changed leaves it retired",
            synced.get("status") == "success" and wire not in rows() and not cited(),
            {"run": synced, "listed": list(rows())},
        )
        opsai("doc", "restore", wire)
        back = rows().get(wire, {})
        check(
            "6 restored, it is cited again and verified as before",
            cited() and back.get("verified") is True,
            {key: back.get(key) for key in ("state", "verified")},
        )
    finish()


main()
