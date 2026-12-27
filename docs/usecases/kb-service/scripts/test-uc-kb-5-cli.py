# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-5 work a knowledge base's unanswered questions, cli layer:
docs/usecases/kb-service/work-a-bases-unanswered-questions.md, step 8: `opsai kb unanswered list`, `assign` and `solve`.
Own kb-service; keyword search, no model."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, finish, in_team, kb

MISS = "Can I pay a mortgage in bitcoin?"
OWNER = "maya@harborpine.example"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-kb-5-cli-") as tmp, kb(Path(tmp) / "files") as k:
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

        made = str(opsai("create", "Payment rules", "--owner", OWNER).get("id"))
        retrieval = {"retrieval": {"searchMode": "keyword"}}
        k.patch(f"/v1/knowledge-bases/{made}", headers=in_team("team_ops"), json=retrieval).raise_for_status()
        for _ in range(2):
            body = {"kbIds": [made], "question": MISS}
            k.post("/v1/knowledge-bases/search", headers=in_team("team_ops"), json=body).raise_for_status()

        def questions(status: str) -> Any:
            rows = opsai("unanswered", "list", made, "--status", status)
            return rows if isinstance(rows, dict) else [(r["question"], r["count"], r.get("assignee")) for r in rows]

        opened = opsai("unanswered", "list", made, "--status", "open")
        check(
            "8 the CLI lists the base's one open question, asked twice, with no assignee",
            questions("open") == [(MISS, 2, None)],
            opened,
        )
        first = str(opened[0]["id"]) if isinstance(opened, list) and opened else "none"
        assigned = opsai("unanswered", "assign", first, OWNER)
        check("3 assigned from the CLI, it names that person", questions("open") == [(MISS, 2, OWNER)], assigned)
        solved = opsai("unanswered", "solve", first)
        check(
            "3 solved from the CLI, it leaves Open and is listed under Solved",
            questions("open") == [] and questions("solved") == [(MISS, 2, OWNER)],
            solved,
        )
    finish()


main()
