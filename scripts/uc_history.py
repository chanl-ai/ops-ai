#!/usr/bin/env python3
"""The saved runs of one use case, newest first: date, commit, layer, result and the first FAIL line.

    python3 scripts/uc_history.py <uc-id> [N]

The runner keeps two records per layer (the latest run and the last green one, packages/usecase-runner/src/stories.ts
saveRun and saveGreen), found under OPS_EVIDENCE_DIR (default .logs/usecases/<n>/ in the tree, or the flat
uc-<n>-<layer>[.green].json files in a shared evidence folder). So at most two lines per layer exist; N only trims.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def evidence_root() -> Path:
    return Path(os.environ.get("OPS_EVIDENCE_DIR") or ROOT / ".logs" / "usecases")


def log_of(path: Path) -> Path:
    return path.with_name(path.name.removesuffix(".green.json").removesuffix(".json") + ".log")


def records(uc: str) -> list[dict]:
    num = re.sub(r"^uc-", "", uc)
    base = evidence_root()
    found: list[dict] = []
    for path in [*base.glob(f"{num}/*.json"), *base.glob(f"uc-{num}-*.json")]:
        try:
            run = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        run["_green"] = path.name.endswith(".green.json")
        run["_log"] = log_of(path)
        found.append(run)
    return sorted(found, key=lambda r: r.get("at", ""), reverse=True)


def first_fail(run: dict) -> str:
    failed = (run.get("checks") or {}).get("failed") or []
    if failed:
        return failed[0]
    log = run["_log"]
    if run.get("exit") and log.exists():
        for text in log.read_text(errors="replace").splitlines():
            if text.startswith("FAIL"):
                return text
    return ""


def line(run: dict) -> str:
    ok = run.get("exit") == 0 and not (run.get("checks") or {}).get("failed")
    parts = (
        run.get("at", "?")[:19],
        (run.get("commit") or "?")[:9],
        f"{run.get('layer', '?'):4}",
        "PASS" if ok else "FAIL",
        "(green)" if run["_green"] else "(latest)",
        first_fail(run),
    )
    return " ".join(p for p in parts if p)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    uc, n = argv[0], int(argv[1]) if len(argv) > 1 else 10
    runs = records(uc)[:n]
    if not runs:
        print(f"no saved run of {uc} under {evidence_root()}")
        return 1
    print("\n".join(line(r) for r in runs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
