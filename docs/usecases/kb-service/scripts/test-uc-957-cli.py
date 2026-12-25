# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-957 open a deck or Word file as pages, cli layer: docs/usecases/kb-service/open-a-deck-or-word-file-as-pages.md,
stories S5 and S8 (steps 5 and 12). With no converter worker, a pushed deck still gives its text to `opsai kb text`,
and `opsai kb set-source` changes the source's settings, reading the address from a saved profile. Own kb-service with its files-service and documents-service; no model is called."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, data, finish, kb

_api = importlib.util.spec_from_file_location("uc957_api", Path(__file__).with_name("test-uc-957-api.py"))
assert _api and _api.loader
api = importlib.util.module_from_spec(_api)
_api.loader.exec_module(api)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-957-cli-") as tmp, kb(Path(tmp) / "files") as k:
        base = data(k.post("/v1/knowledge-bases", json={"name": "Claims intake", "owner": "maya@harborpine.example"}))
        src = data(k.post("/v1/sources", json={"type": "push", "name": "Project files", "kbIds": [base["id"]]}))
        body = {"name": "project-update.pptx", "content": base64.b64encode(api.deck(closing="Questions")).decode(), "mime": api.PPTX}
        item = data(k.post(f"/v1/sources/{src['id']}/items", json=body))["item"]
        config = Path(tmp) / "ops-config.json"
        kb_url = str(k.base_url).rstrip("/")
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": {"kb": kb_url}}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))
        env = {**os.environ, "OPS_CONFIG": str(config)}
        env.pop("VIRTUAL_ENV", None)
        argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", "text", item["id"]]
        ran = subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=300)
        check(
            "5 with no converter, opsai kb text still prints the deck's slide text",
            ran.returncode == 0
            and "[p1 text] The event queue went live in three regions" in ran.stdout
            and "[p3 text] Replay after an outage is tested every quarter" in ran.stdout,
            {"out": ran.stdout[-600:], "err": ran.stderr[-400:]},
        )
        check(
            "5 a slide of pictures says it was not described, and a slide with only a title prints its title",
            "not described" in ran.stdout and "[p4 text] Questions" in ran.stdout,
            {"out": ran.stdout[-900:]},
        )

        def opsai(*args: str) -> dict[str, Any]:
            argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", *args, "--json"]
            ran = subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=300)
            return json.loads(ran.stdout) if ran.returncode == 0 and ran.stdout.strip() else {"error": ran.stderr[-400:]}

        # Two settings are named, one of them inside the cleaning stage: the source reads both back, and the name and
        # the stage's other switches, which were not named, are as they were.
        before = opsai("source", src["id"])
        saved = opsai("set-source", src["id"], "--collection", "claims", "--duplicates", "skip")
        shown = opsai("source", src["id"])
        kept = {k: v for k, v in (before.get("cleaning") or {}).items() if k != "duplicates"}
        check(
            "12 opsai kb set-source saves only the settings named, and opsai kb source reads them back",
            saved.get("collection") == "claims"
            and shown.get("collection") == "claims"
            and (shown.get("cleaning") or {}) == {**kept, "duplicates": "skip"}
            and bool(kept)
            and (shown.get("name"), shown.get("parsing")) == ("Project files", before.get("parsing")),
            {"saved": saved.get("collection") or saved, "before": before.get("cleaning"), "shown": shown.get("cleaning")},
        )
    finish()


main()
