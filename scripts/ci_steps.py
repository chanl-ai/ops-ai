#!/usr/bin/env python3
"""The local twin of every CI step, from one list (scripts/ci_steps.json).

  ci_steps.py --check              fail when a `run:` step in ci.yml or in an action under .github/actions has no twin
                                   and no no_local_twin reason, two steps of one job or action share a name, or the
                                   list names a job, action or step that is gone
                                   (running them is scripts/ci_local.py, `make ci-local`, which reads this list)
  ci_steps.py --self-test          plants one unlisted step and one stale entry and sees both refused

A step is named by its `name:`, else by the first line of its command.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
ACTIONS = ROOT / ".github/actions"
LIST = ROOT / "scripts/ci_steps.json"


def step_id(step: dict[str, Any]) -> str:
    if step.get("name"):
        return str(step["name"])
    lines = [ln.strip() for ln in str(step["run"]).splitlines() if ln.strip() and not ln.strip().startswith("#")]
    return lines[0]


def ci_steps(workflow: dict[str, Any]) -> dict[str, list[str]]:
    return {
        job: [step_id(s) for s in body.get("steps", []) if "run" in s]
        for job, body in workflow["jobs"].items()
        if any("run" in s for s in body.get("steps", []))
    }


def check(workflow: dict[str, Any], listed: dict[str, list[dict[str, str]]], where: str = "ci.yml") -> list[str]:
    """Pure: the problems between the steps of `where` and the list."""
    problems: list[str] = []
    actual = ci_steps(workflow)
    for job, steps in actual.items():
        entries = {e["step"]: e for e in listed.get(job, [])}
        for sid, count in Counter(steps).items():
            if count > 1:
                problems.append(
                    f"{job}: {count} steps are {sid!r}, so one entry would cover them all; give each its own `name:`"
                )
        for sid in steps:
            e = entries.get(sid)
            if e is None:
                problems.append(f"{job}: step {sid!r} has no twin or no_local_twin reason in scripts/ci_steps.json")
            elif not (e.get("twin") or e.get("no_local_twin")):
                problems.append(f"{job}: step {sid!r} is listed with neither a twin nor a no_local_twin reason")
    for job, entries in listed.items():
        if job not in actual:
            problems.append(f"{job}: listed, but {where} has no such job with run steps")
            continue
        for e in entries:
            if e["step"] not in actual[job]:
                problems.append(f"{job}: listed step {e['step']!r} is not in {where}")
    return problems


def load() -> tuple[dict[str, Any], dict[str, list[dict[str, str]]]]:
    return yaml.safe_load(WORKFLOW.read_text()), json.loads(LIST.read_text())["jobs"]


def load_actions() -> tuple[dict[str, Any], dict[str, list[dict[str, str]]]]:
    """The repository's own actions, each read as one job; a step moved into one keeps its entry."""
    jobs = {p.parent.name: yaml.safe_load(p.read_text())["runs"] for p in sorted(ACTIONS.glob("*/action.y*ml"))}
    return {"jobs": jobs}, json.loads(LIST.read_text())["actions"]


def self_test() -> int:
    # A made-up workflow: on the real one this went red together with --check and said nothing more.
    workflow: dict[str, Any] = {"jobs": {"docs": {"steps": [{"name": "listed", "run": "true"}]}}}
    listed = {"docs": [{"step": "listed", "twin": "true"}]}
    assert check(workflow, listed) == [], check(workflow, listed)
    extra = {"jobs": {**workflow["jobs"], "planted": {"steps": [{"run": "echo planted"}]}}}
    unlisted = check(extra, listed)
    stale = check(workflow, {**listed, "docs": [*listed["docs"], {"step": "gone step", "twin": "true"}]})
    ok = any("echo planted" in p for p in unlisted) and any("gone step" in p for p in stale)
    print("planted unlisted step:", unlisted[:1])
    print("planted stale entry:", stale[:1])
    print("ci_steps self-test: " + ("ok, both refused" if ok else "FAILED, a planted miss was accepted"))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    problems = check(*load()) + check(*load_actions(), where=".github/actions")
    print("\n".join(problems) if problems else "ci steps: every ci.yml and action run step has a twin or a reason")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
