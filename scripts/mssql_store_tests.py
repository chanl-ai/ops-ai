#!/usr/bin/env python3
"""The store tests ci.yml's `store-mssql` job runs on SQL Server, kept in scripts/mssql-store-tests.json.

  mssql_store_tests.py units                  the job's matrix as JSON: the shared packages, then each service
  mssql_store_tests.py files <service> [i/n]  that service's test files, one line, or those of one of its shards

scripts/ci-plan.sh prints `units` as `mssql_jobs`; scripts/ci_local.py reads the same file for a local run.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import test_shard

DATA = Path(__file__).with_name("mssql-store-tests.json")


def services() -> dict[str, list[str]]:
    return json.loads(DATA.read_text(encoding="utf-8"))["services"]


# A service whose files take too long for one job runs as this many, each with its own SQL Server. As one job,
# platform-service's took 21 to 31 minutes and agents-service's 16, and kb-service's were at 66% when the job's 45
# minutes ended (measured 2026-12).
SHARDS = {"agents-service": 2, "kb-service": 3, "platform-service": 3}


def units() -> list[dict[str, str]]:
    out = [{"unit": "packages"}]
    for s in sorted(services()):
        n = SHARDS.get(s, 0)
        out += [{"unit": s, "shard": f"{i}/{n}"} for i in range(1, n + 1)] if n else [{"unit": s}]
    return out


def files(service: str, shard: str = "") -> list[str]:
    """The service's test files; with a shard ("1/2"), that part of them, split as the test shards are."""
    picked = services()[service]
    if not shard:
        return picked
    home = DATA.parent.parent / "services" / service
    i, n = (int(x) for x in shard.split("/"))
    return [str(p.relative_to(home)) for p in test_shard.split([home / f for f in picked], n)[i - 1]]


def main(argv: list[str]) -> int:
    if argv == ["units"]:
        print(json.dumps(units(), separators=(",", ":")))
        return 0
    if len(argv) in (2, 3) and argv[0] == "files" and argv[1] in services():
        shard = argv[2] if len(argv) == 3 else ""
        if not shard or shard in [e.get("shard") for e in units() if e["unit"] == argv[1]]:
            print(" ".join(files(argv[1], shard)))
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
