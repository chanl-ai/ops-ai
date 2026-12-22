#!/usr/bin/env python3
"""The store tests ci.yml's `store-mssql` job runs on PostgreSQL and SQL Server, kept in scripts/mssql-store-tests.json.

  mssql_store_tests.py units                      the job's matrix as JSON: the shared packages, one entry per service
  mssql_store_tests.py units --for [--also A,B]   the entries a change picks: changed paths on stdin, one per line, and
                                                  --also names services the plan reaches through a changed package
  mssql_store_tests.py files <service>            that service's test files, one line (what its matrix entry runs)

scripts/ci-plan.sh prints the picked entries as `mssql_jobs`; scripts/ci_local.py picks through `pick` too.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterable
from pathlib import Path

DATA = Path(__file__).with_name("mssql-store-tests.json")
# A change here reaches every unit: the shared store compiles into each service's schema, the database driver comes from
# the lock file, and the unit list is the job's.
EVERY_UNIT = ("packages/ops_store/", "deploy/database/", "scripts/mssql-store-tests.json", "uv.lock", "pyproject.toml")


def services() -> dict[str, list[str]]:
    return json.loads(DATA.read_text(encoding="utf-8"))["services"]


def units() -> list[dict[str, str]]:
    return [{"unit": "packages"}, *({"unit": s} for s in sorted(services()))]


def pick(changed: Iterable[str], also: Iterable[str] = ()) -> list[str]:
    """The units a change needs: every unit for the shared store or the database scripts, else the services whose
    folder changed or that `also` names (the plan's dependants of a changed package) and the `packages` unit for a
    change under packages/. A service with no entry in the file has no unit."""
    paths = list(changed)
    known = services()
    if any(p.startswith(EVERY_UNIT) for p in paths):
        return [e["unit"] for e in units()]
    picked = {p.split("/")[1] for p in paths if p.startswith("services/") and p.count("/") > 1}
    picked = {s for s in picked | set(also) if s in known}
    return (["packages"] if any(p.startswith("packages/") for p in paths) else []) + sorted(picked)


def main(argv: list[str]) -> int:
    if argv == ["units"]:
        print(json.dumps(units(), separators=(",", ":")))
        return 0
    if argv[:2] == ["units", "--for"] and len(argv) in (2, 4) and (len(argv) == 2 or argv[2] == "--also"):
        also = argv[3].split(",") if len(argv) == 4 else []
        picked = pick((ln for ln in sys.stdin.read().splitlines() if ln), also)
        print(json.dumps([{"unit": u} for u in picked], separators=(",", ":")))
        return 0
    if len(argv) == 2 and argv[0] == "files" and argv[1] in services():
        print(" ".join(services()[argv[1]]))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
