#!/usr/bin/env python3
"""ci-ok's verdict: red when any job of this run failed or was cancelled, including a use case shard.

A job that sets `continue-on-error` reports success to `needs` while its own check is red, so the `needs` result alone
lets a red use case job through. The run's job list (the Actions API) keeps the real conclusion. Only this run's jobs
count: the use cases the pull request does not touch are not picked, so their shards end green, and the nightly's reds
belong to another workflow.

  python3 scripts/ci_ok.py <needs.json> <jobs.json>     jobs.json: the API's {"jobs": [{"name", "conclusion"}]}
  python3 scripts/ci_ok.py --fetch <jobs.json>          reads this run's jobs with gh (GITHUB_REPOSITORY, GITHUB_RUN_ID)
  python3 scripts/ci_ok.py --codeql                     a new high or critical CodeQL alert in apps/ or services/
                                                        (PR_NUMBER, HEAD_SHA, BASE_REF; skipped without a pull request)
  python3 scripts/ci_ok.py --self-test

`actions/runs/<id>/jobs` can answer 502 for every request while the run's check runs still answer, so --fetch tries the
jobs list once, then falls back to the check runs of this run's check suite. Both failing is a failure, never a pass.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_usecases
import pr_flow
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
        f"job {j['name']}: {j.get('conclusion')}" + (f" ({j['why']})" if j.get("why") else "")
        for j in jobs
        if j.get("name") != SELF and j.get("conclusion") in RED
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


def _pages(text: str) -> list[Any]:
    """`gh api --paginate` prints one JSON document per page, back to back."""
    dec, i, out = json.JSONDecoder(), 0, list[Any]()
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        obj, i = dec.raw_decode(text, i)
        out.append(obj)
    return out


def fetch_jobs(repo: str, run_id: str) -> list[dict[str, Any]]:
    try:
        jobs: list[dict[str, Any]] = (
            json.loads(_gh(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100")).get("jobs") or []
        )
        if not jobs:
            # ci-ok's own job is always in the list, so an empty one is a failed read, not a green run.
            raise RuntimeError("the jobs list came back empty")
        return jobs
    except (RuntimeError, ValueError) as first:
        print(f"ci-ok: jobs list failed ({first}); reading this run's check runs instead")
    run = json.loads(_gh(f"repos/{repo}/actions/runs/{run_id}"))
    suite, sha = run["check_suite_id"], run["head_sha"]
    runs: list[dict[str, Any]] = [
        c
        for page in _pages(_gh(f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--paginate"))
        for c in page.get("check_runs", [])
        # Another workflow's runs and an older attempt sit on the same commit, in other suites.
        if dict[str, Any](c.get("check_suite") or {}).get("id") == suite
    ]
    if not runs:
        raise RuntimeError(f"no check runs in suite {suite}")
    return [{"id": c.get("id"), "name": c["name"], "conclusion": c.get("conclusion")} for c in runs]


# CodeQL findings that block: high or critical security severity (rule.security_severity_level; rule.severity is the
# query's own error/warning level) in shipped code. Anything else is printed and passes.
BLOCKING_SEVERITY = {"high", "critical"}
GATED_PATHS = ("apps/", "services/", "packages/", "sdk/")


def codeql_verdict(pr_alerts: list[dict[str, Any]], base_open: set[int]) -> tuple[list[str], list[str]]:
    """(blocking, reported) lines for the alerts open on the pull request's merge ref that are not open on its base.

    `?pr=` also lists alerts the base already has (alert 212 shows on develop and on pull requests 370 and 446), and
    with that filter most_recent_instance names the merge ref, so it cannot tell new from old. An alert keeps its number
    on every ref, so the base's open numbers are what is subtracted.
    """
    blocking: list[str] = []
    reported: list[str] = []
    for a in pr_alerts:
        if a.get("number") in base_open or a.get("state", "open") != "open":
            continue
        rule: dict[str, Any] = a.get("rule") or {}
        instance: dict[str, Any] = a.get("most_recent_instance") or {}
        loc: dict[str, Any] = instance.get("location") or {}
        sev = str(rule.get("security_severity_level") or "none")
        path = str(loc.get("path", "?"))
        line = f"#{a['number']} {sev} {rule.get('id', '?')} at {path}:{loc.get('start_line', '?')}"
        (blocking if sev in BLOCKING_SEVERITY and path.startswith(GATED_PATHS) else reported).append(line)
    return blocking, reported


def _alerts(repo: str, query: str) -> list[dict[str, Any]]:
    endpoint = f"repos/{repo}/code-scanning/alerts?{query}&state=open&per_page=100"
    try:
        # Each page of this endpoint is a list of alerts, not an object.
        return [a for page in _pages(_gh(endpoint, "--paginate")) for a in page]
    except (RuntimeError, ValueError) as exc:
        raise RuntimeError(f"could not read {endpoint}: {exc}") from exc


def codeql(env: dict[str, str]) -> int:
    """ci-ok's CodeQL step: red on a new high or critical alert in shipped code (GATED_PATHS) that is not dismissed."""
    event = env.get("GITHUB_EVENT_NAME", "")
    pr, sha = env.get("PR_NUMBER", ""), env.get("HEAD_SHA", "")
    if event != "pull_request" or not pr:
        # A queue group and a push have no pull request; the pull request's own run judged its alerts.
        print(f"ci-ok CodeQL: {event or 'no event'}: no pull request, so no new-alert check")
        return 0
    if env.get("DRAFT") == "true" or env.get("PLAN_MAY_SKIP") == "true":
        # A draft runs nothing yet; the rc or hotfix pull request into main is judged by release-gate.
        print("ci-ok CodeQL: a draft, or an rc or hotfix pull request into main: no new-alert check here")
        return 0
    if env.get("TRIVIAL") == "true":
        print("ci-ok CodeQL: the pull request changes no file, so CodeQL did not run")
        return 0
    repo = env["GITHUB_REPOSITORY"]
    try:
        # The same wait as pr_flow.py ready; a name maps to its conclusion, or to its status if still running.
        runs = pr_flow.codeql_runs(sha, int(env.get("CODEQL_WAIT", "600")), int(env.get("CODEQL_POLL", "20")))
        if not runs or any(v in ("queued", "in_progress", "pending", "waiting", "requested") for v in runs.values()):
            why = "; ".join(f"{n} is {v}" for n, v in runs.items()) or "no CodeQL analysis reported on this commit"
            print(f"ci-ok CodeQL: still waiting at the deadline: {why}; rerun ci-ok when it finishes")
            return 1
        failed = [f"{n} concluded {v}" for n, v in runs.items() if v not in ("success", "neutral", "skipped")]
        if failed:
            # A failed analysis reports no alerts, so an empty alert list would read as clean.
            print(f"ci-ok CodeQL: {'; '.join(failed)}; an analysis that did not finish cannot clear the pull request")
            return 1
        base = env.get("BASE_REF") or "develop"
        base_open = {a["number"] for a in _alerts(repo, f"ref=refs/heads/{base}")}
        blocking, reported = codeql_verdict(_alerts(repo, f"pr={pr}"), base_open)
    except (RuntimeError, ValueError, KeyError, SystemExit) as exc:
        # Fail closed: an unread alert list must not pass a pull request.
        print(f"ci-ok CodeQL: {exc}")
        return 1
    for line in reported:
        print(f"ci-ok CodeQL (reported, not gating): {line}")
    for line in blocking:
        print(f"ci-ok CodeQL: new alert, fix or dismiss it: {line}")
    if not blocking:
        print(f"ci-ok CodeQL: no new high or critical CodeQL alert in {' or '.join(GATED_PATHS)} against {base}")
    return 1 if blocking else 0


def fetch(out_path: str) -> int:
    try:
        jobs = fetch_jobs(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"])
    except (RuntimeError, ValueError, KeyError) as exc:
        print(f"ci-ok: could not read this run's jobs or check runs: {exc}")
        return 1
    for job in jobs:
        # Which entry of the check list failed is in the job's annotation (keep_going.sh writes one per failed check);
        # the job's log is not always readable. An annotation that cannot be read changes no verdict.
        if job.get("name") != SELF and job.get("conclusion") in RED and job.get("id"):
            job["why"] = pr_flow.failure_annotation(job["id"])
    with open(out_path, "w") as f:
        json.dump({"jobs": jobs}, f)
    return 0


def fetch_self_test() -> list[str]:
    """Runs --fetch against a fake gh on PATH. JOBS=502 makes the jobs list fail; CHECKS=fail fails the check runs."""
    fake = r"""#!/usr/bin/env bash
case "$2" in
  */annotations*) echo '[{"annotation_level":"failure","title":"Check failed",
"message":"make docs-verify (exit 1) [in /w]"},{"annotation_level":"notice","message":"noise"}]' ;;
  */jobs*) [ "$JOBS" = ok ] && echo '{"jobs":[{"name":"checks","conclusion":"success"}]}' && exit 0
           [ "$JOBS" = red ] && echo '{"jobs":[{"id":5,"name":"checks","conclusion":"failure"}]}' && exit 0
           [ "$JOBS" = empty ] && echo '{"total_count":0,"jobs":[]}' && exit 0
           echo "gh: Server Error (HTTP 502)" >&2; exit 1 ;;
  */check-runs*) [ "$CHECKS" = fail ] && { echo "gh: Server Error (HTTP 502)" >&2; exit 1; }
    echo '{"check_runs":[{"name":"checks","conclusion":"success","check_suite":{"id":7}},
{"name":"usecases (1)","conclusion":"'"${RED:-success}"'","check_suite":{"id":7}}]}'
    echo '{"check_runs":[{"name":"other workflow","conclusion":"failure","check_suite":{"id":8}}]}' ;;
  *) echo '{"check_suite_id":'"${SUITE:-7}"',"head_sha":"abc"}' ;;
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
            # An empty list on a 200 is a failed read: needs alone would pass a run whose shards are red.
            ("jobs answer an empty list, check runs hold a red", {"JOBS": "empty", "RED": "failure"}, 0, True),
            ("jobs 502, no check runs in this run's suite", {"JOBS": "502", "SUITE": "9"}, 1, None),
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
        # The log of 44 of the 60 failed queue runs could not be read, so a red `checks` job named no entry of the list;
        # its failure annotation (keep_going.sh writes one per failed check) is read through the API instead.
        out.unlink(missing_ok=True)
        subprocess.run(
            [sys.executable, __file__, "--fetch", str(out)],
            env={**base, "JOBS": "red"},
            capture_output=True,
            check=False,
        )
        found = problems({}, json.loads(out.read_text())["jobs"]) if out.exists() else []
        named = any("make docs-verify (exit 1)" in line for line in found)
        print(f"  a red job's failure annotation names the failing check: {'named' if named else 'not named'}")
        if not named:
            bad.append(f"a red job does not name its failing check: {found}")
    return bad


CODEQL_FAKE = r"""#!/usr/bin/env bash
# Alerts: 212 high in apps/ is open on develop too; NEW lists what else the pull request's merge ref holds.
case "$*" in
  # pr_flow.codeql_runs asks with --jq for the `analyze *` runs; a running one has no conclusion yet.
  *check-runs*--jq*) c='"'"${CONCLUSION:-success}"'"'; [ "${STATUS:-completed}" = completed ] || c=null
    echo '[{"name":"analyze python","status":"'"${STATUS:-completed}"'","conclusion":'"$c"'}]' ;;
  *alerts*pr=*) [ "$ALERTS" = down ] && { echo "gh: Service Unavailable (HTTP 503)" >&2; exit 1; }
    # PAGED: 100 old alerts on the first page; the rest comes as a second page, only to a paginated read.
    if [ -n "$PAGED" ]; then
      printf '['; for i in $(seq 1000 1099); do [ $i -gt 1000 ] && printf ','
        printf '{"number":%s,"state":"open"}' $i; done
      echo ']'; case "$*" in *--paginate*) ;; *) exit 0 ;; esac
    fi
    echo '[{"number":212,"state":"open","rule":{"id":"js/xss","security_severity_level":"high"},
"most_recent_instance":{"location":{"path":"apps/console/src/web-preview.tsx","start_line":3}}}'"${NEW:-}"']' ;;
  *alerts*ref=refs/heads/develop*) echo '[{"number":212,"state":"open"}]' ;;
  *) echo "unexpected gh call: $*" >&2; exit 1 ;;
esac
"""


def _alert(number: int, sev: str, path: str) -> str:
    return (
        f',{{"number":{number},"state":"open","rule":{{"id":"py/x","security_severity_level":"{sev}"}},'
        f'"most_recent_instance":{{"location":{{"path":"{path}","start_line":1}}}}}}'
    )


CODEQL_CASES = 12


def codeql_self_test() -> list[str]:
    """Runs --codeql against a fake gh: (name, env, exit code wanted, a line the output must hold)."""
    pr = {"GITHUB_EVENT_NAME": "pull_request", "PR_NUMBER": "5", "HEAD_SHA": "abc", "BASE_REF": "develop"}
    cases = [
        ("an alert already open on develop", pr, 0, "no new high or critical CodeQL alert"),
        ("a new high alert in apps/", {**pr, "NEW": _alert(300, "high", "apps/console/a.ts")}, 1, "#300"),
        ("a new critical alert in services/", {**pr, "NEW": _alert(301, "critical", "services/x/a.py")}, 1, "#301"),
        ("a new medium alert in services/", {**pr, "NEW": _alert(302, "medium", "services/x/a.py")}, 0, "no new"),
        ("a new high alert in scripts/ is reported", {**pr, "NEW": _alert(303, "high", "scripts/a.py")}, 0, "#303"),
        ("the alert API is down", {**pr, "ALERTS": "down"}, 1, "code-scanning/alerts?pr=5"),
        ("CodeQL still running at the deadline", {**pr, "STATUS": "in_progress"}, 1, "analyze python is in_progress"),
        ("a new high alert in packages/", {**pr, "NEW": _alert(304, "high", "packages/ops_store/a.py")}, 1, "#304"),
        ("an analysis that failed", {**pr, "CONCLUSION": "failure"}, 1, "analyze python concluded failure"),
        ("a new alert on the second page", {**pr, "PAGED": "1", "NEW": _alert(305, "high", "sdk/py/a.py")}, 1, "#305"),
        ("a merge queue group", {"GITHUB_EVENT_NAME": "merge_group"}, 0, "merge_group: no pull request"),
        ("a pull request that changes no file", {**pr, "TRIVIAL": "true"}, 0, "changes no file"),
    ]
    assert len(cases) == CODEQL_CASES
    bad: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        gh = Path(tmp, "gh")
        gh.write_text(CODEQL_FAKE)
        gh.chmod(0o755)
        base = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "o/r"}
        base.update({"CODEQL_WAIT": "0", "CODEQL_POLL": "0"})
        for name, env, want_code, want_line in cases:
            done = subprocess.run(
                [sys.executable, __file__, "--codeql"],
                env={**base, **env},
                capture_output=True,
                text=True,
                check=False,
            )
            out = done.stdout + done.stderr
            print(f"  CodeQL, {name}: exit {done.returncode}")
            if done.returncode != want_code or want_line not in out:
                bad.append(f"CodeQL, {name}: exit {done.returncode}, output {out.strip()[-300:]!r}")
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
    # A shard exits red when a use case fails that the quarantine does not cover (ci_usecases.classify), so its job
    # conclusion follows that list: uc-040 and uc-390 are covered, a new red uc-999 is not. The list is a fixture, not
    # config/quarantine.json: unparking a use case there must not change what this self-test proves.
    fixture = {"entries": [{"id": uid, "expires": "2026-12-26"} for uid in ("uc-040", "uc-390", "uc-723")]}
    held = quarantine.active(fixture)
    own = {"uc-723"}  # a pull request's own use case, held by the quarantine list too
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
    bad = fetch_self_test() + codeql_self_test()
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
        print(f"ci_ok self-test: {len(cases)} cases, 5 fetch cases and {CODEQL_CASES} CodeQL cases passed")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if argv == ["--codeql"]:
        return codeql(dict(os.environ))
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
    if found and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            summary.write("### ci-ok failed\n" + "".join(f"- {line}\n" for line in found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
