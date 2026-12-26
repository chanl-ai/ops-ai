"""Prints the test files of one shard of a suite, for CI to run a long suite across several runners at once.

Usage: python scripts/test_shard.py <tests dir> <i>/<n> | --parts <tests dir> | --checks <i>/<n> <check>...
--parts prints how many test parts the suite needs for each to run about PART_SECONDS; --checks prints the checks of
one part of `make checks`, in the order given.
Each test file goes to exactly one shard. Files are weighed by the seconds they took (scripts/test_seconds.json,
`make test-seconds`) and placed heaviest first on the lightest shard, so the shards end close together. A file the
table lacks is weighed by how many tests it defines, at the suite's seconds per test; with no table every file is.
An old table only splits less evenly. The split depends only on the files and the table, both committed, so every
runner computes the same one.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections.abc import Callable
from pathlib import Path

TABLE = Path(__file__).with_name("test_seconds.json")
# Test time a part should hold, so that its job, with about a minute of setup, ends at about 8 minutes.
PART_SECONDS = 420
# No suite is split further: each part pays a runner, a checkout, a setup and a database.
MAX_PARTS = 10
# What a check the table has not measured is taken to cost.
UNMEASURED_CHECK = 5.0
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


def check_seconds(table: Path = TABLE) -> dict[str, float]:
    """{check: seconds} of `make checks`; empty when the table cannot be read or holds none."""
    try:
        return {name: float(s) for name, s in json.loads(table.read_text(encoding="utf-8"))["checks"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"test_shard: checks weighed alike, {table.name} holds no seconds for them: {error!r}", file=sys.stderr)
        return {}


def check_part(names: list[str], i: int, n: int, table: Path = TABLE) -> list[str]:
    known = check_seconds(table)
    placed = split([Path(x) for x in names], n, lambda p: known.get(p.name, UNMEASURED_CHECK))
    mine = {p.name for p in placed[i - 1]}
    return [name for name in names if name in mine]


def weights(tests: Path, table: Path = TABLE) -> dict[Path, float]:
    files = sorted(tests.rglob("test_*.py"))
    known = seconds(table).get(tests.parent.name, {})
    timed = {f: known[k] for f in files if (k := f.relative_to(tests.parent).as_posix()) in known}
    counted = sum(weigh(f) for f in timed)
    if known and len(timed) < len(files):
        # The one sign that the table is old: `make test-seconds` refreshes it.
        print(f"test_shard: {len(files) - len(timed)} of {len(files)} files are not in {table.name}", file=sys.stderr)
    each = sum(timed.values()) / counted if counted else 1.0
    return {f: timed.get(f, weigh(f) * each) for f in files}


def shards(tests: Path, n: int, table: Path = TABLE) -> list[list[Path]]:
    by_file = weights(tests, table)
    return split(list(by_file), n, lambda f: by_file[f])


def parts(tests: Path, table: Path = TABLE) -> int:
    return min(MAX_PARTS, max(1, math.ceil(sum(weights(tests, table).values()) / PART_SECONDS)))


def split(files: list[Path], n: int, weight: Callable[[Path], float] = weigh) -> list[list[Path]]:
    out: list[list[Path]] = [[] for _ in range(n)]
    load = [0.0] * n
    weights = {f: weight(f) for f in files}
    for f in sorted(files, key=lambda p: (-weights[p], p.as_posix())):
        i = load.index(min(load))
        out[i].append(f)
        load[i] += weights[f]
    return [sorted(s) for s in out]


def part(text: str) -> tuple[int, int] | None:
    if not re.fullmatch(r"\d+/\d+", text):
        return None
    i, n = (int(x) for x in text.split("/"))
    return (i, n) if 1 <= i <= n else None


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--parts":
        print(parts(Path(argv[2])))
        return 0
    if len(argv) > 3 and argv[1] == "--checks":
        if not (found := part(argv[2])):
            print(f"test_shard: {argv[2]} is not a part i/n with i between 1 and n", file=sys.stderr)
            return 2
        print(" ".join(check_part(argv[3:], *found)))
        return 0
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
