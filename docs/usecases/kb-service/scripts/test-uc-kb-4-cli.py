# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-4 search several knowledge bases in one call, cli layer:
docs/usecases/kb-service/search-several-bases-at-once.md, step 8: one `opsai kb search <base> --kb <base>` over both.
The CLI cannot set a minimum score, so the two bases' floors are set as fixtures. Own kb-service; keyword search, no model."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, finish, in_team, kb

QUESTION = "outgoing domestic wire costs"
HALF = "A domestic wire is taken at the branch."


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-kb-4-cli-") as tmp, kb(Path(tmp) / "files") as k:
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

        def base(name: str, floor: float, text: str) -> str:
            made = str(opsai("create", name, "--owner", "maya@harborpine.example").get("id"))
            source = str(opsai("add-source", f"{name} feed", "--kb", made).get("id"))
            opsai("push", source, "--name", name, "--title", name, "--text", text)
            retrieval = {"retrieval": {"searchMode": "keyword", "threshold": floor}}
            k.patch(f"/v1/knowledge-bases/{made}", headers=in_team("team_ops"), json=retrieval).raise_for_status()
            return made

        strict = base("Strict wire rules", 0.9, HALF)
        loose = base("Branch notes", 0.0, f"{HALF} Ask a teller.")
        alone = opsai("search", strict, QUESTION)
        both = opsai("search", strict, QUESTION, "--kb", loose)
        check(
            "8 one command over both bases answers from the loose base only, and the strict base alone answers nothing",
            "error" not in alone
            and not alone.get("passages")
            and [(p.get("title"), p.get("kbId")) for p in both.get("passages", [])] == [("Branch notes", loose)],
            {"strict alone": alone, "both": both},
        )
    finish()


main()
