#!/usr/bin/env python3
"""ci-ok's verdict: red when any job of this run failed or was cancelled, including a use case shard.

A job that sets `continue-on-error` reports success to `needs` while its own check is red, so the `needs` result alone
lets a red use case job through. The run's job list (the Actions API) keeps the real conclusion. Only this run's jobs
count: the use cases the pull request does not touch are not picked, so their shards end green, and the nightly's reds
belong to another workflow.

  python3 scripts/ci_ok.py <needs.json> <jobs.json>     jobs.json: the API's {"jobs": [{"name", "conclusion"}]}
  python3 scripts/ci_ok.py --fetch <jobs.json>          reads this run's jobs with gh (GITHUB_REPOSITORY, GITHUB_RUN_ID)
  python3 scripts/ci_ok.py --self-test

`actions/runs/<id>/jobs` can answer 502 for every request while the run's check runs still answer, so --fetch tries the
jobs list once, then falls back to the check runs of this run's check suite. Both failing is a failure, never a pass.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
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


def _gh(*args: str) -> str:
    done = subprocess.run(["gh", "api", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(
            (done.stderr or done.stdout).strip().splitlines()[-1]
            if (done.stderr or done.stdout).strip()
            else "gh failed"
        )
    return done.stdout


def _pages(text: str) -> list[dict[str, Any]]:
    """`gh api --paginate` prints one JSON document per page, back to back."""
    dec, i, out = json.JSONDecoder(), 0, []
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        obj, i = dec.raw_decode(text, i)
        out.append(obj)
    return out


def fetch_jobs(repo: str, run_id: str) -> list[dict[str, Any]]:
    try:
        return json.loads(_gh(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")).get("jobs", [])
    except (RuntimeError, ValueError) as first:
        print(f"ci-ok: jobs list failed ({first}); reading this run's check runs instead")
    run = json.loads(_gh(f"repos/{repo}/actions/runs/{run_id}"))
    suite, sha = run["check_suite_id"], run["head_sha"]
    runs = [
        c
        for page in _pages(_gh(f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--paginate"))
        for c in page.get("check_runs", [])
        # Another workflow's runs and an older attempt sit on the same commit, in other suites.
        if (c.get("check_suite") or {}).get("id") == suite
    ]
    if not runs:
        raise RuntimeError(f"no check runs in suite {suite}")
    return [{"name": c["name"], "conclusion": c.get("conclusion")} for c in runs]


def fetch(out_path: str) -> int:
    try:
        jobs = fetch_jobs(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"])
    except (RuntimeError, ValueError, KeyError) as exc:
        print(f"ci-ok: could not read this run's jobs or check runs: {exc}")
        return 1
    with open(out_path, "w") as f:
        json.dump({"jobs": jobs}, f)
    return 0


def fetch_self_test() -> list[str]:
    """Runs --fetch against a fake gh on PATH. JOBS=502 makes the jobs list fail; CHECKS=fail fails the check runs."""
    fake = r"""#!/usr/bin/env bash
case "$2" in
  */jobs*) [ "$JOBS" = ok ] && echo '{"jobs":[{"name":"checks","conclusion":"success"}]}' && exit 0
           echo "gh: Server Error (HTTP 502)" >&2; exit 1 ;;
  */check-runs*) [ "$CHECKS" = fail ] && { echo "gh: Server Error (HTTP 502)" >&2; exit 1; }
    echo '{"check_runs":[{"name":"checks","conclusion":"success","check_suite":{"id":7}},
{"name":"usecases (1)","conclusion":"'"${RED:-success}"'","check_suite":{"id":7}}]}'
    echo '{"check_runs":[{"name":"other workflow","conclusion":"failure","check_suite":{"id":8}}]}' ;;
  *) echo '{"check_suite_id":7,"head_sha":"abc"}' ;;
esac
"""
    bad: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        gh = Path(tmp, "gh")
        gh.write_text(fake)
        gh.chmod(0o755)
        base = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "1"}
        out = Path(tmp, "jobs.json")
        for name, env, want_code, want_red in [
            ("jobs 502, check runs answer, all green", {"JOBS": "502"}, 0, False),
            ("jobs 502, check runs answer, one red", {"JOBS": "502", "RED": "failure"}, 0, True),
            ("jobs and check runs both fail", {"JOBS": "502", "CHECKS": "fail"}, 1, None),
        ]:
            out.unlink(missing_ok=True)
            done = subprocess.run(
                [sys.executable, __file__, "--fetch", str(out)],
                env={**base, **env},
                capture_output=True,
                text=True,
                check=False,
            )
            red = None
            if out.exists():
                red = bool(problems({}, json.loads(out.read_text())["jobs"]))
            print(
                f"  {name}: exit {done.returncode}, {'red' if red else 'green' if red is not None else 'no jobs file'}"
            )
            if done.returncode != want_code or red != want_red:
                bad.append(f"{name}: exit {done.returncode}, red {red}")
    return bad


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
    bad = fetch_self_test()
    bad += [
        f"{n}: {'red' if got else 'green'}, expected {'red' if want else 'green'}"
        for n, got, want in cases
        if bool(got) != want
    ]
    for name, got, _ in cases:
        print(f"  {name}: {'RED ' + '; '.join(got) if got else 'green'}")
    for b in bad:
        print(f"ci_ok self-test FAILED: {b}")
    if not bad:
        print(f"ci_ok self-test: {len(cases)} cases and 3 fetch cases passed")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if len(argv) == 2 and argv[0] == "--fetch":
        return fetch(argv[1])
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
