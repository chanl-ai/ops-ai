"""uc-025, sdk layer (test-uc-025-api.py is the api layer): the audit log export a script makes with the Python SDK,
as the team's admin. The export comes back as the file's text, CSV or JSON lines, and is itself recorded. On a
running stack (`make up`, `OPS_PORT_OFFSET` for a lane)."""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai import OpsAI  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def main() -> int:
    urls = api_as.addresses("local")
    session = api_as.token("local", "admin", urls)
    email, password = api_as.credentials("local", "admin")
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops:
        audit = ops.raw.platform
        # A run's database may hold no other entries, so the second export reads the first one's own entry.
        lines = audit.audit_export(format="jsonl")
        check("1 a JSON lines export comes back as the file's text", isinstance(lines, str), lines)
        text = audit.audit_export(format="csv", action="audit.export")
        rows = list(csv.DictReader(io.StringIO(text))) if isinstance(text, str) else []
        check(
            "2 a CSV export with a filter holds only matching entries, the first export among them",
            bool(rows) and {r["action"] for r in rows} == {"audit.export"},
            str(text)[:300],
        )
        recorded = audit.audit_read(action="audit.export")["data"]
        parsed = [json.loads(x) for x in lines.splitlines()] if isinstance(lines, str) else []
        check(
            "3 each export is recorded with its format and count",
            [r["detail"]["format"] for r in recorded[:2]] == ["csv", "jsonl"]
            and recorded[1]["detail"]["rows"] == len(parsed),
            recorded[:2],
        )
    print(f"uc-025 sdk: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
