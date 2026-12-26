"""Refreshes scripts/test_seconds.json, the seconds each test file takes, from the newest push runs of develop.

  uv run python scripts/test_seconds.py        (`make test-seconds`)

CI's pytest prints every test's setup, call and teardown time (`--durations=0` in ci.yml's PYTEST_ADDOPTS); this adds
them up by file from the logs of the `<service> test i/n` and `script tests i/n` jobs, and takes the seconds of each
check of `make checks` from the `== <name>` lines of the `checks i/n` jobs (a full run names both `repo ...`). One is
read from a finished run, green or red (a red use case says nothing about a test's time), only when all its n parts
are there and green, because a run leaves out a part whose stored result it
reuses; otherwise an older run supplies it.
Run by hand: nothing in CI calls it, and a table that is old, or lacks a file, only makes the shards less even
(scripts/test_shard.py).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import test_shard

REPO = "chanl-ai/ops-ai"
DURATION = re.compile(r" (\d+\.\d+)s (?:setup|call|teardown) +(?:scripts/)?(tests/[^:\s]+\.py)::")
# The check list and the script tests are read whole too, as runs from before their halves name them.
# A file whose tests are all under pytest's 5 ms floor, or skipped, prints no duration: its result lines name it.
RAN = re.compile(r" (?:PASSED|XFAIL|XPASS|SKIPPED \[\d+\]) +(?:scripts/)?(tests/[^:\s]+\.py):")
JOB = re.compile(r"^(?:repo )?(?:([a-z]+-service) test(?= )|(script tests|scripts)|(checks))(?: (\d+)/(\d+))?$")
LINE = re.compile(r"^\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.?\d*Z (.*)$")
# What ends the last section: the list's own report (scripts/keep_going.sh) or the next step.
ENDS = ("== ", "verify: ", "##[group]", "Post job cleanup")


def read(log: str) -> dict[str, float]:
    """{test file: seconds} from one job's log."""
    files: dict[str, float] = dict.fromkeys(RAN.findall(log), 0.0)
    for took, file in DURATION.findall(log):
        files[file] = round(files.get(file, 0.0) + float(took), 2)
    return files


def read_checks(log: str) -> dict[str, float]:
    """{check: seconds} from one job's log: from its `== name` line to the next."""
    took: dict[str, float] = {}
    name, since = "", datetime.min
    for line in log.splitlines():
        found = LINE.match(line)
        if not found or not found[2].startswith(ENDS):
            continue
        when = datetime.fromisoformat(found[1])
        if name:
            took[name] = took.get(name, 0.0) + max(1.0, (when - since).total_seconds())
        name, since = found[2][3:] if found[2].startswith("== ") else "", when
    return took


def gh(path: str) -> str:
    return subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True, timeout=300).stdout


def sharded() -> dict[str, int]:
    """{service: how many test parts the plan gives it}: the services scripts/ci-plan.sh shards."""
    plan = Path(__file__).with_name("ci-plan.sh").read_text(encoding="utf-8")
    line = next(line for line in plan.splitlines() if line.startswith("SHARDED=("))
    services = Path(__file__).resolve().parents[1] / "services"
    return {name: test_shard.parts(services / name / "tests") for name in line[len("SHARDED=(") : -1].split()}


def newest() -> tuple[str, dict[str, dict[str, float]]]:
    """(the URLs of the runs used, {suite: {file or check: seconds}}): each sharded service, `scripts` and `checks`
    from the newest finished push run of develop that holds all its parts green and printed them."""
    path = f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=develop&event=push&status=completed&per_page=30"
    wanted = {*sharded(), "scripts", "checks"}
    urls: list[str] = []
    suites: dict[str, dict[str, float]] = {}
    for run in json.loads(gh(path))["workflow_runs"]:
        parts: dict[str, dict[int, int]] = {}
        counts: dict[str, int] = {}
        for job in json.loads(gh(f"repos/{REPO}/actions/runs/{run['id']}/jobs?per_page=100"))["jobs"]:
            found = JOB.match(job["name"])
            suite = found and (found[1] or (found[2] and "scripts") or found[3])
            if found and suite in wanted - set(suites) and job["conclusion"] == "success":
                parts.setdefault(suite, {})[int(found[4] or 1)] = job["id"]
                counts[suite] = int(found[5] or 1)
        for service, jobs in parts.items():
            if len(jobs) < counts[service]:
                continue
            reader = read_checks if service == "checks" else read
            read_parts = [reader(gh(f"repos/{REPO}/actions/jobs/{job}/logs")) for job in jobs.values()]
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
        print("test-seconds: no develop run printed durations yet; the table is unchanged", file=sys.stderr)
        return 1
    checks = suites.pop("checks", None) or test_shard.check_seconds()
    table = {**test_shard.seconds(), **suites}
    note = f"Seconds per test file and per check, by `make test-seconds` from {url}"
    text = json.dumps({"_note": note, "suites": table, "checks": checks}, indent=1, sort_keys=True)
    test_shard.TABLE.write_text(text + "\n", encoding="utf-8")
    print(f"test-seconds: {sum(len(f) for f in suites.values())} files of {', '.join(sorted(suites))} from {url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
