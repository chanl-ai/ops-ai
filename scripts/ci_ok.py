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

import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_usecases
import quarantine

RED = {"failure", "cancelled", "timed_out"}
# ci-ok is still running when it reads the list.
SELF = "ci-ok"


def problems(needs: dict[str, Any], jobs: list[dict[str, Any]], *, plan_may_skip: bool = False) -> list[str]:
    """`plan_may_skip`: a draft, or the rc or hotfix pull request into main, which plan nothing by design."""
    out = [f"needs {k}: {v.get('result')}" for k, v in sorted(needs.items()) if v.get("result") in RED]
    plan = needs.get("plan", {}).get("result")
    if plan != "success" and not plan_may_skip and "plan" in needs:
        # With the plan skipped every job it gates skips too, which would read as green.
        out.append(f"needs plan: {plan}, so no check ran")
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
    # A shard exits red when a use case fails that config/quarantine.json does not cover (ci_usecases.classify), so its
    # job conclusion follows that list: the nightly's red uc-040 and uc-390 are covered, a new red uc-999 is not.
    held = quarantine.active(quarantine.load(), dt.date(2026, 12, 4))
    own = {"uc-723"}  # a pull request's own use case, held by the nightly list too
    assert "uc-723" in held, "the nightly list no longer holds uc-723"
    own_red = any(
        r["status"] == "failed"
        for r in ci_usecases.classify([{"id": "uc-723", "code": 1}], ci_usecases.without_own(held, list(own)))
    )
    shard_red = {
        uid: any(r["status"] == "failed" for r in ci_usecases.classify([{"id": uid, "code": 1}], held))
        for uid in ("uc-040", "uc-390", "uc-999")
    }
    quarantined = [
        {"name": "usecases (1)", "conclusion": "failure" if shard_red["uc-040"] or shard_red["uc-390"] else "success"}
    ]
    uncovered = [{"name": "usecases (2)", "conclusion": "failure" if shard_red["uc-999"] else "success"}]
    own_job = [{"name": "usecases (3)", "conclusion": "failure" if own_red else "success"}]
    cases = [
        ("a quarantined use case the diff changes", problems(masked_needs, own_job), True),
        ("only quarantined use cases failed", problems(masked_needs, quarantined), False),
        ("a use case outside the quarantine failed", problems(masked_needs, uncovered), True),
        ("recorded red use case shards", problems(masked_needs, recorded), True),
        ("a passing pull request", problems(masked_needs, green), False),
        (
            "use case shards the diff does not pick are skipped",
            problems(masked_needs, [{"name": "usecases (4)", "conclusion": "skipped"}]),
            False,
        ),
        ("a failed needs result", problems({"checks": {"result": "failure"}}, green), True),
        ("plan skipped, every job skipped", problems({"plan": {"result": "skipped"}}, [], plan_may_skip=False), True),
        (
            "plan skipped on a draft or rc pull request",
            problems({"plan": {"result": "skipped"}}, [], plan_may_skip=True),
            False,
        ),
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
    found = problems(
        needs, jobs, plan_may_skip=os.environ.get("DRAFT") == "true" or os.environ.get("PLAN_MAY_SKIP") == "true"
    )
    for line in found:
        print(f"ci-ok: {line}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
