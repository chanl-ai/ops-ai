"""Refreshes scripts/test_seconds.json, the seconds each test file takes, from the newest green push run of develop.

  uv run python scripts/test_seconds.py        (`make test-seconds`)

CI's pytest prints every test's setup, call and teardown time (`--durations=0` in ci.yml's PYTEST_ADDOPTS); this adds
them up by file from the logs of the `<service> test i/n` jobs. A service is read from a run only when all its n parts
are there and green, because a run leaves out a part whose stored result it reuses; otherwise an older run supplies it.
Run by hand: nothing in CI calls it, and a table that is old, or lacks a file, only makes the shards less even
(scripts/test_shard.py).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import test_shard

REPO = "chanl-ai/ops-ai"
DURATION = re.compile(r" (\d+\.\d+)s (?:setup|call|teardown) +(tests/[^:\s]+\.py)::")
JOB = re.compile(r"^([a-z]+-service) test (\d+)/(\d+)$")


def read(log: str) -> dict[str, float]:
    """{test file: seconds} from one job's log."""
    files: dict[str, float] = {}
    for took, file in DURATION.findall(log):
        files[file] = round(files.get(file, 0.0) + float(took), 2)
    return files


def gh(path: str) -> str:
    return subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True, timeout=300).stdout


def sharded() -> dict[str, int]:
    """{service: how many test parts the plan gives it}, from scripts/ci-plan.sh."""
    plan = Path(__file__).with_name("ci-plan.sh").read_text(encoding="utf-8")
    line = next(line for line in plan.splitlines() if line.startswith("declare -A SHARDS="))
    return {service: int(n) for service, n in re.findall(r"\[([a-z-]+)\]=(\d+)", line)}


def newest() -> tuple[str, dict[str, dict[str, float]]]:
    """(the URLs of the runs used, {service: {file: seconds}}): each sharded service from the newest green push run of
    develop that holds all its parts and printed durations."""
    path = f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=develop&event=push&status=success&per_page=30"
    wanted = set(sharded())
    urls: list[str] = []
    suites: dict[str, dict[str, float]] = {}
    for run in json.loads(gh(path))["workflow_runs"]:
        parts: dict[str, dict[int, int]] = {}
        counts: dict[str, int] = {}
        for job in json.loads(gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100"))["jobs"]:
            found = JOB.match(job["name"])
            if found and found[1] in wanted - set(suites) and job["conclusion"] == "success":
                parts.setdefault(found[1], {})[int(found[2])] = job["id"]
                counts[found[1]] = int(found[3])
        for service, jobs in parts.items():
            if len(jobs) < counts[service]:
                continue
            read_parts = [read(gh(f"repos/{REPO}/actions/jobs/{job}/logs")) for job in jobs.values()]
            if all(read_parts):
                suites[service] = {f: s for files in read_parts for f, s in files.items()}
                if run["html_url"] not in urls:
                    urls.append(run["html_url"])
        if wanted <= set(suites):
            break
    return " ".join(urls), suites


def main() -> int:
    url, suites = newest()
    if not suites:
        print("test-seconds: no green develop run printed durations yet; the table is unchanged", file=sys.stderr)
        return 1
    table = {**test_shard.seconds(), **suites}
    note = f"Seconds per test file, by `make test-seconds` from {url}"
    text = json.dumps({"_note": note, "suites": table}, indent=1, sort_keys=True)
    test_shard.TABLE.write_text(text + "\n", encoding="utf-8")
    print(f"test-seconds: {sum(len(f) for f in suites.values())} files of {', '.join(sorted(suites))} from {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
