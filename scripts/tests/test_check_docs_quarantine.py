"""The docs check skips the client-sample rule on a use case page whose own `| Id |` row is quarantined as a whole
(an entry with no layer), and keeps checking it when only one layer of it is quarantined.

The pages and the quarantine list are planted in a temporary folder, so the test needs no real use case and does not
expire with config/quarantine.json."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "check-docs.mjs"
PAGE = "docs/usecases/parcels/a-parcel-is-tracked.md"
BAD_SAMPLE = 'client = OpsAI(profile="work")'
PAGE_TEXT = f"""# Track a parcel

Status: draft for review.

| Use case | |
|---|---|
| Id | `uc-901` |

```python
{BAD_SAMPLE}
```
"""
BAD_LINE = PAGE_TEXT.split("\n").index(BAD_SAMPLE) + 1


def check(root: Path, entries: list[dict[str, str]]) -> subprocess.CompletedProcess[str]:
    """Run the real script, from a folder holding only the planted page, its docs index and the quarantine list."""
    (root / PAGE).parent.mkdir(parents=True)
    (root / PAGE).write_text(PAGE_TEXT)
    (root / "docs/README.md").write_text("Pages: `usecases/parcels/a-parcel-is-tracked.md`\n")
    quarantine = root / "quarantine.json"
    quarantine.write_text(json.dumps({"entries": entries}))
    env = {**os.environ, "OPS_QUARANTINE_FILE": str(quarantine)}
    return subprocess.run(["node", str(CHECK), PAGE], cwd=root, env=env, capture_output=True, text=True, check=False)


def test_whole_page_entry_skips_the_page_and_removing_it_turns_it_red(tmp_path: Path) -> None:
    skipped = check(tmp_path / "listed", [{"id": "uc-901"}])
    assert skipped.returncode == 0, skipped.stderr

    unlisted = check(tmp_path / "unlisted", [{"id": "uc-902"}])
    assert unlisted.returncode == 1
    assert f"{PAGE}: line {BAD_LINE}: OpsAI(profile) no longer exists" in unlisted.stderr


def test_layer_entry_alone_leaves_the_page_checked_and_red(tmp_path: Path) -> None:
    result = check(tmp_path, [{"id": "uc-901:ui"}])
    assert result.returncode == 1
    assert f"{PAGE}: line {BAD_LINE}: OpsAI(profile) no longer exists" in result.stderr
