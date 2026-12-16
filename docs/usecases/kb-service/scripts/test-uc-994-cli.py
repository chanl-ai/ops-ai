# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-994 a document says what it is and what it claims, cli layer: docs/usecases/kb-service/a-document-says-what-it-is.md,
step 5. `opsai kb card` prints the card of the api script's document, reading the address from a saved profile."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
from pathlib import Path

from usecase_harness import ROOT, check, finish

_api = importlib.util.spec_from_file_location("uc994_api", Path(__file__).with_name("test-uc-994-api.py"))
assert _api and _api.loader
api = importlib.util.module_from_spec(_api)
_api.loader.exec_module(api)


def main() -> None:
    with api.stack() as (k, item, _before, _card), tempfile.TemporaryDirectory(prefix="uc-994-cli-") as tmp:
        config = Path(tmp) / "ops-config.json"
        kb_url = str(k.base_url).rstrip("/")
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": {"kb": kb_url}}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))
        env = {**os.environ, "OPS_CONFIG": str(config)}
        env.pop("VIRTUAL_ENV", None)
        argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", "card", item]
        ran = subprocess.run(argv, env=env, capture_output=True, text=True, check=False, timeout=300)
        check(
            "5 opsai kb card prints the document's type, author and date, its summary and each claim it keeps",
            ran.returncode == 0
            and "Refund policy, Finance team, 2026-11-02" in ran.stdout
            and "Refunds over 500 dollars need the finance lead." in ran.stdout
            and "never written" not in ran.stdout,
            {"out": ran.stdout[-600:], "err": ran.stderr[-400:]},
        )
    finish()


if __name__ == "__main__":
    main()
