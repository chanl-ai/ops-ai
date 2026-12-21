"""uc-025, cli layer: `opsai audit export` as a person types it, run in this process as `opsai` runs it, signed in as
the dev seed's admin (`--as admin`): the file is written where --out says, as the server sent it. On a running
stack (`make up`, `OPS_PORT_OFFSET` for a lane)."""

from __future__ import annotations

import csv
import io
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai.cli import main as opsai  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def main() -> int:
    urls = api_as.addresses("local")
    os.chdir(ROOT)
    for svc, url in urls.items():
        os.environ.setdefault(f"OPS_{svc.upper()}_PORT", url.rsplit(":", 1)[1])
    with tempfile.TemporaryDirectory() as folder:
        first, out = Path(folder) / "first.jsonl", Path(folder) / "audit.csv"
        # A run's database may hold no other entries, so the second export reads the first one's own entry.
        opsai(["audit", "export", "--format", "jsonl", "--out", str(first), "--as", "admin"])
        code = opsai(["audit", "export", "--action", "audit.export", "--out", str(out), "--as", "admin"])
        text = out.read_text() if out.exists() else ""
        rows = list(csv.DictReader(io.StringIO(text)))
        check(
            "1 opsai audit export writes a CSV of the matching entries to --out",
            code == 0 and bool(rows) and {r["action"] for r in rows} == {"audit.export"},
            (code, text[:300]),
        )
        check("2 the file's columns start with when and who", list(rows[0])[:3] == ["at", "actorName", "actorEmail"]
              if rows else False, text[:200])
    print(f"uc-025 cli: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
