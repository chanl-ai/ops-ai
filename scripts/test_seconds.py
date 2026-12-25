"""Refreshes scripts/test_seconds.json, the seconds each test file takes, from the newest green push run of develop.

  uv run python scripts/test_seconds.py        (`make test-seconds`)

CI's pytest prints every test's setup, call and teardown time (`--durations=0` in ci.yml's PYTEST_ADDOPTS); this adds
them up by file from the logs of the `<service> test i/n` jobs. Run by hand: nothing in CI calls it, and a table that is
old, or lacks a file, only makes the shards less even (scripts/test_shard.py).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

import test_shard

REPO = "chanl-ai/ops-ai"
DURATION = re.compile(r" (\d+\.\d+)s (?:setup|call|teardown) +(tests/[^:\s]+\.py)::")
JOB = re.compile(r"^([a-z]+-service) test \d+/\d+$")


def read(log: str) -> dict[str, float]:
    """{test file: seconds} from one job's log."""
    files: dict[str, float] = {}
    for took, file in DURATION.findall(log):
        files[file] = round(files.get(file, 0.0) + float(took), 2)
    return files


def gh(path: str) -> str:
    return subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True, timeout=300).stdout


def newest() -> tuple[str, dict[str, dict[str, float]]]:
    """(the run's URL, {service: {file: seconds}}) of the newest green push run of develop that printed durations."""
    path = f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=develop&event=push&status=success&per_page=30"
    for run in json.loads(gh(path))["workflow_runs"]:
        jobs = json.loads(gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100"))["jobs"]
        suites: dict[str, dict[str, float]] = {}
        for job in jobs:
            found = JOB.match(job["name"])
            if found and job["conclusion"] == "success":
                suites.setdefault(found.group(1), {}).update(read(gh(f"repos/{REPO}/actions/jobs/{job['id']}/logs")))
        suites = {service: files for service, files in suites.items() if files}
        if suites:
            return run["html_url"], suites
    return "", {}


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
