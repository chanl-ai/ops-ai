"""The docs check skips the client-sample rule on a use case page quarantined as a whole, read from
config/quarantine.json, and goes red on the same page once its entry is removed."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = "docs/usecases/tools-and-apps/an-app-key-never-comes-back.md"


def check(quarantine: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "OPS_QUARANTINE_FILE": str(quarantine)}
    command = ["node", "scripts/check-docs.mjs", PAGE]
    return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)


def test_page_goes_red_once_it_leaves_quarantine(tmp_path: Path) -> None:
    listed = json.loads((ROOT / "config/quarantine.json").read_text())
    assert any(e["id"] == "uc-013" for e in listed["entries"])
    assert check(ROOT / "config/quarantine.json").returncode == 0

    listed["entries"] = [e for e in listed["entries"] if e["id"] != "uc-013"]
    left = tmp_path / "quarantine.json"
    left.write_text(json.dumps(listed))
    result = check(left)
    assert result.returncode == 1
    assert f"{PAGE}: line 30: OpsAI(profile) no longer exists" in result.stderr
