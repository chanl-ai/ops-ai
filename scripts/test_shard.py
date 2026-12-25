"""Prints the test files of one shard of a suite, for CI to run a long suite across several runners at once.

Usage: python scripts/test_shard.py <tests dir> <i>/<n>
Each test file goes to exactly one shard. Files are weighed by the seconds they took (scripts/test_seconds.json,
`make test-seconds`) and placed heaviest first on the lightest shard, so the shards end close together. A file the
table lacks is weighed by how many tests it defines, at the suite's seconds per test; with no table every file is.
An old table only splits less evenly. The split depends only on the files and the table, both committed, so every
runner computes the same one.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

TABLE = Path(__file__).with_name("test_seconds.json")
TEST = re.compile(r"^\s*(?:async\s+)?def\s+test_", re.MULTILINE)


def weigh(path: Path) -> int:
    return max(1, len(TEST.findall(path.read_text(encoding="utf-8"))))


def seconds(table: Path = TABLE) -> dict[str, dict[str, float]]:
    """{service: {test file, from the service's folder: seconds}}; empty when the table cannot be read."""
    try:
        suites = json.loads(table.read_text(encoding="utf-8"))["suites"]
        return {service: {f: float(s) for f, s in files.items()} for service, files in suites.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        # stderr: CI takes this script's output as the list of files.
        print(f"test_shard: files weighed by their tests, {table.name} was not read: {error!r}", file=sys.stderr)
        return {}


def shards(tests: Path, n: int, table: Path = TABLE) -> list[list[Path]]:
    files = sorted(tests.rglob("test_*.py"))
    known = seconds(table).get(tests.parent.name, {})
    timed = {f: known[k] for f in files if (k := f.relative_to(tests.parent).as_posix()) in known}
    counted = sum(weigh(f) for f in timed)
    if known and len(timed) < len(files):
        # The one sign that the table is old: `make test-seconds` refreshes it.
        print(f"test_shard: {len(files) - len(timed)} of {len(files)} files are not in {table.name}", file=sys.stderr)
    each = sum(timed.values()) / counted if counted else 1.0
    return split(files, n, lambda f: timed.get(f, weigh(f) * each))


def split(files: list[Path], n: int, weight: Callable[[Path], float] = weigh) -> list[list[Path]]:
    out: list[list[Path]] = [[] for _ in range(n)]
    load = [0.0] * n
    weights = {f: weight(f) for f in files}
    for f in sorted(files, key=lambda p: (-weights[p], p.as_posix())):
        i = load.index(min(load))
        out[i].append(f)
        load[i] += weights[f]
    return [sorted(s) for s in out]


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not re.fullmatch(r"\d+/\d+", argv[2]):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    tests = Path(argv[1])
    i, n = (int(x) for x in argv[2].split("/"))
    if not 1 <= i <= n:
        print(f"test_shard: shard {i} is not between 1 and {n}", file=sys.stderr)
        return 2
    base = tests.parent
    print(" ".join(str(p.relative_to(base)) for p in shards(tests, n)[i - 1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
