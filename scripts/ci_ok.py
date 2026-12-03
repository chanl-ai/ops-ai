#!/usr/bin/env python3
"""ci-ok's verdict: red when any job of this run failed or was cancelled, including a use case shard.

A job that sets `continue-on-error` reports success to `needs` while its own check is red, so the `needs` result alone
lets a red use case job through. The run's job list (the Actions API) keeps the real conclusion. Only this run's jobs
count: the use cases the pull request does not touch are not picked, so their shards end green, and the nightly's reds
belong to another workflow.

  python3 scripts/ci_ok.py <needs.json> <jobs.json>     jobs.json: the API's {"jobs": [{"name", "conclusion"}]}
  python3 scripts/ci_ok.py --self-test
"""

from __future__ import annotations

import json
import sys
from typing import Any

RED = {"failure", "cancelled", "timed_out"}
# ci-ok is still running when it reads the list.
SELF = "ci-ok"


def problems(needs: dict[str, Any], jobs: list[dict[str, Any]]) -> list[str]:
    out = [f"needs {k}: {v.get('result')}" for k, v in sorted(needs.items()) if v.get("result") in RED]
    out += [
        f"job {j['name']}: {j.get('conclusion')}" for j in jobs if j.get("name") != SELF and j.get("conclusion") in RED
    ]
    return out


def self_test() -> int:
    # Job results recorded from the pull request run 47134294348 (head 091c52b4a): three use case shards red, and
    # `needs` reported success for all of them because the job was continue-on-error.
    masked_needs = {"plan": {"result": "success"}, "usecases": {"result": "success"}, "checks": {"result": "success"}}
    recorded = [
        {"name": "checks", "conclusion": "success"},
        {"name": "usecases (1)", "conclusion": "failure"},
        {"name": "usecases (2)", "conclusion": "failure"},
        {"name": "usecases (3)", "conclusion": "success"},
        {"name": "usecases (4)", "conclusion": "failure"},
        {"name": "docs", "conclusion": "skipped"},
    ]
    green = [
        {"name": n, "conclusion": c}
        for n, c in [
            ("checks", "success"),
            ("usecases (1)", "success"),
            ("usecases (2)", "success"),
            ("docs", "skipped"),
        ]
    ]
    cases = [
        ("recorded red use case shards", problems(masked_needs, recorded), True),
        ("a passing pull request", problems(masked_needs, green), False),
        (
            "use case shards the diff does not pick are skipped",
            problems(masked_needs, [{"name": "usecases (4)", "conclusion": "skipped"}]),
            False,
        ),
        ("a failed needs result", problems({"checks": {"result": "failure"}}, green), True),
    ]
    bad = [
        f"{n}: {'red' if got else 'green'}, expected {'red' if want else 'green'}"
        for n, got, want in cases
        if bool(got) != want
    ]
    for name, got, _ in cases:
        print(f"  {name}: {'RED ' + '; '.join(got) if got else 'green'}")
    for b in bad:
        print(f"ci_ok self-test FAILED: {b}")
    if not bad:
        print(f"ci_ok self-test: {len(cases)} cases passed")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[0]) as f:
        needs = json.load(f)
    with open(argv[1]) as f:
        jobs = json.load(f).get("jobs", [])
    found = problems(needs, jobs)
    for line in found:
        print(f"ci-ok: {line}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
