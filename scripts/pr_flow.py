#!/usr/bin/env python3
"""The pull request flow's steps that run on GitHub Actions, each through `gh`. Stdlib only.

  verify --branch B     `make gha-verify`: start verify-full.yml on B, watch it, print each failed job's first error
  failures --run ID     each failed job of a run with its first error line
  ready                 ci.yml job `ready`: fails when CodeQL or a job is red; in the merge queue also when a pull
                        request of the group has no valid `reviewed` label (review_problems). A label older than the
                        head's push still holds when the push only merged develop in: head's files are exactly the
                        reviewed commit's with develop's changes applied (carried_over)
  queue-failure         queue-retry.yml: a failed merge queue run reruns its failed jobs once; a second failure
                        comments each failed job and its first error line; a green rerun queues the request again.
                        A failed push run on develop (a full run every time) reruns its failed jobs once, nothing else
  overlap --pr N        ci.yml job `plan`, pull requests only: warns when an older open pull request changes the same
                        shared CI file (SHARED_CI); never fails
  --self-test           every decision below on planted input

The decisions are pure functions (first_error, ready_reasons, queue_step, develop_push_step, overlap_warnings); the
commands around them only read and write GitHub. `--dry-run` on queue-failure prints what would be done and changes
nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable

WORKFLOW = "verify-full.yml"
RED = ("failure", "cancelled", "timed_out")
STAMP = re.compile(r"^\S*\d{4}-\d\d-\d\dT[\d:.]+Z ?")
WRITERS = ("admin", "maintain", "write")
QUEUE_BRANCH = re.compile(r"^gh-readonly-queue/[^/]+(?:/.+)?/pr-(\d+)-[0-9a-f]+$")
# The files every pull request's checks run through: two pull requests that change one of them conflict late.
SHARED_CI = re.compile(r"^(\.github/workflows/[^/]+|scripts/ci-plan\.sh|make/checks\.mk|scripts/pr_flow\.py)$")


def first_error(log: str) -> str:
    """The line of a failed step's log that names the failure, without its timestamp. A real log holds many lines that
    only look like errors (a self-test printing its planted failure, a command echoed with `grep FAILED` in it), so the
    order is: a pytest FAILED or ERROR line, the entry under `make checks`' own "check(s) failed:" list, a workflow
    annotation (a warning raised inside a passing test is annotated too, so it comes after), a pytest E line, make's own
    error, then the last line. The runner's "Process completed with exit code" says nothing."""
    lines = [STAMP.sub("", raw.split("\t")[-1]).rstrip() for raw in log.splitlines()]
    lines = [ln for ln in lines if ln.strip() and "Process completed with exit code" not in ln]
    listed = [lines[k + 1] for k, ln in enumerate(lines[:-1]) if "check(s) failed:" in ln]
    picks = (
        [ln for ln in lines if re.match(r"(FAILED|ERROR) \S+(::| - )", ln)],
        listed,
        [ln for ln in lines if "##[error]" in ln],
        [ln for ln in lines if ln.startswith("E   ")],
        [ln for ln in lines if ln.startswith("make: ***")],
        lines[-1:],
    )
    line = next((found[0] for found in picks if found), "no log")
    return line.replace("##[error]", "").strip(" -")[:300]


def ready_reasons(needs: dict[str, dict[str, str]], codeql: dict[str, str]) -> list[str]:
    """Why a pull request is not ready for the queue; empty when it is."""
    reasons = [f"job {name} is {job.get('result')}" for name, job in sorted(needs.items()) if job.get("result") in RED]
    reasons += [
        f"CodeQL {name} is {result}" for name, result in sorted(codeql.items()) if result not in ("success", "neutral")
    ]
    return reasons


def queue_step(attempt: int, conclusion: str) -> str:
    """What a finished merge queue run asks for: rerun (first failure), comment (it failed again), requeue (the rerun
    passed, and the queue had already dropped the pull request), or nothing."""
    # A cancelled run is the queue rebuilding its group, not a failure of this pull request.
    if conclusion in ("failure", "timed_out"):
        return "rerun" if attempt <= 1 else "comment"
    return "requeue" if conclusion == "success" and attempt > 1 else "nothing"


def develop_push_step(branch: str, attempt: int, conclusion: str) -> str:
    """What a finished push run on develop asks for: rerun (its first failure), or nothing. Every push to develop runs
    every job, so a flaky job fails it more often than it failed the path-planned run. There is no pull request to
    comment on or queue; a second failure is for whoever watches develop."""
    failed = conclusion in ("failure", "timed_out")
    return "rerun" if branch == "develop" and attempt <= 1 and failed else "nothing"


def queue_pr(branch: str) -> int | None:
    m = QUEUE_BRANCH.match(branch)
    return int(m.group(1)) if m else None


def failure_comment(failed: list[tuple[str, str]], url: str) -> str:
    rows = "\n".join(f"- `{name}`: {line}" for name, line in failed) or "- no failed job could be read"
    head = f"The merge queue run failed twice ({url}), so this pull request is out of the queue."
    return f"{head}\n\n{rows}\n\nFix it, then `make requeue PR=<n>`."


def gh(*args: str, check: bool = True, stdin: str | None = None) -> str:
    r = subprocess.run(["gh", *args], capture_output=True, text=True, input=stdin, check=False)
    if check and r.returncode != 0:
        sys.exit(f"gh {' '.join(args[:4])}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def repo() -> str:
    return (
        os.environ.get("GITHUB_REPOSITORY")
        or gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()
    )


def failures(run: str) -> list[tuple[str, str]]:
    """Each failed job with the first error of its failed steps (`gh run view --log-failed`: job, step, line)."""
    jobs = json.loads(gh("run", "view", run, "--json", "jobs"))["jobs"]
    # ci-ok and ready only repeat that another job failed.
    red = [job["name"] for job in jobs if job.get("conclusion") in RED and job["name"] not in ("ci-ok", "ready")]
    logs: dict[str, list[str]] = {}
    for raw in gh("run", "view", run, "--log-failed", check=False).splitlines():
        logs.setdefault(raw.split("\t", 1)[0], []).append(raw)
    return [(name, first_error("\n".join(logs[name])) if name in logs else "no log of a failed step") for name in red]


def print_failures(run: str) -> int:
    failed = failures(run)
    for name, line in failed:
        print(f"{name}: {line}")
    return len(failed)


def cmd_verify(branch: str) -> int:
    before = {
        r["databaseId"]
        for r in json.loads(
            gh(
                "run",
                "list",
                "--workflow",
                WORKFLOW,
                "--branch",
                branch,
                "--event",
                "workflow_dispatch",
                "--json",
                "databaseId",
                "-L",
                "20",
            )
        )
    }
    gh("workflow", "run", WORKFLOW, "--ref", branch)
    run = ""
    for _ in range(30):
        time.sleep(4)
        runs = json.loads(
            gh(
                "run",
                "list",
                "--workflow",
                WORKFLOW,
                "--branch",
                branch,
                "--event",
                "workflow_dispatch",
                "--json",
                "databaseId,url",
                "-L",
                "20",
            )
        )
        new = [r for r in runs if r["databaseId"] not in before]
        if new:
            run = str(new[0]["databaseId"])
            print(f"gha-verify: {branch} runs at {new[0]['url']}", flush=True)
            break
    if not run:
        sys.exit(f"gha-verify: {WORKFLOW} was started on {branch} but no run appeared")
    green = (
        subprocess.run(
            ["gh", "run", "watch", run, "--exit-status", "--interval", "30"], stdout=subprocess.DEVNULL, check=False
        ).returncode
        == 0
    )
    if green:
        print(f"gha-verify: {branch} is green")
        return 0
    print(f"gha-verify: {branch} is red; the first error of each failed job:")
    print_failures(run)
    return 1


def git(*args: str, cwd: str | None = None) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, errors="replace", cwd=cwd, check=True)
    return done.stdout


def has_commit(sha: str, cwd: str | None) -> bool:
    found = subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True, cwd=cwd, check=False)
    return found.returncode == 0


def fetch_missing(shas: list[str], cwd: str | None) -> None:
    """Fetch what the carry-over compares when the checkout lacks it: a queue run starts from a checkout of depth 1.
    A shallow checkout holds a commit without its parents, so a merge base cannot be found even when every sha is
    there; history is fetched whenever the checkout is shallow."""
    shallow = git("rev-parse", "--is-shallow-repository", cwd=cwd).strip() == "true"
    missing = [sha for sha in shas if not has_commit(sha, cwd)]
    if not missing and not shallow:
        return
    git("fetch", "--quiet", "--no-tags", *(["--unshallow"] if shallow else []), "origin", *missing, cwd=cwd)


def with_develop_applied(reviewed: str, develop: str, cwd: str | None = None) -> str | None:
    """The tree of `reviewed` with what develop did up to `develop` (a develop commit) applied to it, or None when that
    patch does not apply. It is applied to an index of its own, so nothing in the checkout moves. Not `git merge-tree
    --write-tree`: that needs git 2.38, and the git on a person's path may be older."""
    fork = git("merge-base", reviewed, develop, cwd=cwd).strip()
    # Fixed prefixes and no renames, drivers or textconv: a person's diff.* settings must not change what `apply` reads.
    flags = ["--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color"]
    patch = subprocess.run(
        ["git", "diff", *flags, "--src-prefix=a/", "--dst-prefix=b/", fork, develop],
        capture_output=True,
        cwd=cwd,
        check=True,
    ).stdout
    if not patch:
        return git("rev-parse", f"{reviewed}^{{tree}}", cwd=cwd).strip()
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        subprocess.run(["git", "read-tree", reviewed], capture_output=True, cwd=cwd, env=env, check=True)
        applied = subprocess.run(
            ["git", "apply", "--cached", "--whitespace=nowarn", "-"],
            input=patch,
            capture_output=True,
            cwd=cwd,
            env=env,
            check=False,
        )
        if applied.returncode:
            return None
        written = subprocess.run(
            ["git", "write-tree"], capture_output=True, text=True, cwd=cwd, env=env, check=True
        ).stdout
        return written.strip()


def carried_over(reviewed: str, head: str, develop: str, cwd: str | None = None) -> tuple[bool, str]:
    """Whether a review given while the branch was at `reviewed` still covers `head`, a later head of the same pull
    request: head's files are exactly the reviewed commit's with develop's changes (up to the develop commit head last
    merged) applied, nothing else. That holds when develop was merged in cleanly, and not when a commit changed the
    pull request, a conflict fix rewrote a line of it, or a changed line moved. Anything that cannot be compared says
    no; the second value is why."""
    try:
        fetch_missing([reviewed, head, develop], cwd)
        merged = with_develop_applied(reviewed, git("merge-base", head, develop, cwd=cwd).strip(), cwd)
        same = merged is not None and merged == git("rev-parse", f"{head}^{{tree}}", cwd=cwd).strip()
    except (subprocess.CalledProcessError, OSError) as err:
        detail = (getattr(err, "stderr", "") or str(err)).strip().splitlines()
        return False, f"the diffs could not be compared: {detail[0] if detail else err.__class__.__name__}"
    return (True, "") if same else (False, "the pull request's own diff changed since the review")


def reviewed_head(log: list[dict], label_at: str) -> str | None:
    """The sha the branch pointed at when the label was given: `after` of the newest push strictly before the label
    (a push in the same second as the label counts as after it, as in review_problems)."""
    before = [e for e in log if e["timestamp"] < label_at]
    return max(before, key=lambda e: e["timestamp"])["after"] if before else None


def review_problems(
    pr: dict,
    events: list[dict],
    pushed_at: str,
    permission: Callable[[str], str],
    carried: Callable[[str], tuple[bool, str]] | None = None,
) -> list[str]:
    """Why a pull request into develop may not enter the merge queue; empty when it may. It needs a `reviewed` label
    that was given after its head was pushed (the last `labeled` or `unlabeled` event of that label decides), by
    someone with write access, and no `hold`. A label older than the head's push still counts when `carried(label time)`
    says the review covers this head (only develop was merged in). Times are the API's UTC `...Z` strings, which sort
    as text."""
    if "hold" in pr["labels"]:
        return ["it carries `hold`"]
    marks = sorted(
        (e for e in events if e["event"] in ("labeled", "unlabeled") and e["label"] == "reviewed"),
        key=lambda e: e["at"],
    )
    last = marks[-1] if marks else None
    if last is None or last["event"] != "labeled" or "reviewed" not in pr["labels"]:
        return ["it has no `reviewed` label given by a person (or the label was taken off)"]
    out = []
    if last["at"] <= pushed_at:
        kept, why = carried(last["at"]) if carried else (False, "")
        if not kept:
            out.append(
                f"`reviewed` was given at {last['at']}, not after the head was pushed at {pushed_at}"
                + (f" ({why})" if why else "")
            )
    access = permission(last["actor"])
    if access not in WRITERS:
        out.append(f"{last['actor']} gave `reviewed` with {access or 'no'} access, not write")
    return out


def permission_of(actor: str) -> str:
    done = subprocess.run(
        ["gh", "api", f"repos/{repo()}/collaborators/{actor}/permission", "--jq", ".permission"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def pushes(branch: str) -> list[dict]:
    """The pushes to `branch`, newest first, each `{after, timestamp}`: GET /repos/{owner}/{repo}/activity, force
    pushes included. Any API error raises."""
    raw = gh(
        "api", f"repos/{repo()}/activity?ref=refs/heads/{branch}&per_page=100", "--jq", "[.[] | {after, timestamp}]"
    )
    return json.loads(raw)


def pushed_at(log: list[dict], sha: str) -> str:
    """When `sha` was pushed: the timestamp of the newest push in `log` whose `after` is the sha. A commit first pushed
    to a side branch counts from its push to this one. No entry for the sha raises."""
    for entry in log:
        if entry["after"] == sha:
            return str(entry["timestamp"])
    raise ValueError(f"no push of {sha[:8]} among the latest {len(log)}")


def review_facts(number: int) -> tuple[dict, list[dict], str]:
    """One pull request's facts: the pull request (with its head sha and the pushes to its branch), the timeline events
    of the `reviewed` label, and when its head was pushed to its branch."""
    info = json.loads(gh("api", f"repos/{repo()}/pulls/{number}"))
    raw = gh(
        "api",
        "--paginate",
        f"repos/{repo()}/issues/{number}/timeline?per_page=100",
        "--jq",
        '[.[] | select(.event | IN("labeled","unlabeled"))'
        ' | {event, label: (.label.name // ""), actor: (.actor.login // ""), at: .created_at}]',
    )
    events = [e for line in raw.splitlines() if line.strip() for e in json.loads(line)]
    log = pushes(info["head"]["ref"])
    pr = {
        "base": info["base"]["ref"],
        "labels": [x["name"] for x in info["labels"]],
        "head": info["head"]["ref"],
        "author": info["user"]["login"],
        "fork": info["head"]["repo"] is None or info["head"]["repo"]["full_name"] != info["base"]["repo"]["full_name"],
        "head_sha": info["head"]["sha"],
        "pushes": log,
    }
    return pr, events, pushed_at(log, info["head"]["sha"])


def queue_review_reasons() -> list[str]:
    """In a queue entry's run, the pull request that entry is (named by its branch, gh-readonly-queue/develop/pr-N-sha)
    must hold a valid review. Every entry of a group has its own run and the queue merges only when each is green, so
    judging only the named pull request covers the group. A failure to read any of it fails. A pull request's own run
    cannot judge this: a label starts no run, so it would stay red until a push."""
    try:
        number = queue_pr(os.environ.get("GROUP_REF", "").removeprefix("refs/heads/"))
        if number is None:
            return ["the queue branch names no pull request"]
        pr, events, pushed = review_facts(number)
        develop = os.environ.get("QUEUE_BASE") or "origin/develop"

        def carried(label_at: str) -> tuple[bool, str]:
            reviewed = reviewed_head(pr["pushes"], label_at)
            if reviewed is None:
                return False, "no push of the branch is known from before the label"
            return carried_over(reviewed, pr["head_sha"], develop)

        reasons = [] if pr["base"] == "develop" else [f"its base is {pr['base']}, not develop"]
        reasons += review_problems(pr, events, pushed, permission_of, carried)
        return [f"#{number}: {why}" for why in reasons]
    except (SystemExit, KeyError, ValueError, TypeError) as err:
        return [f"the review could not be checked ({err}); the queue run fails closed"]


def codeql_runs(sha: str, wait: int, poll: int = 20) -> dict[str, str]:
    """Each `analyze *` check run on the commit with its conclusion, or its status if it is still running at the end of
    `wait` seconds. Also used by ci_ok.py --codeql."""
    deadline = time.time() + wait
    while True:
        runs = json.loads(
            gh(
                "api",
                f"repos/{repo()}/commits/{sha}/check-runs?per_page=100",
                "--jq",
                '[.check_runs[] | select(.name | startswith("analyze "))]',
            )
        )
        if (runs and all(r["status"] == "completed" for r in runs)) or time.time() >= deadline:
            return {r["name"]: (r["conclusion"] or r["status"]) for r in runs}
        time.sleep(poll)


def cmd_ready() -> int:
    needs = json.loads(os.environ.get("NEEDS") or "{}")
    sha, event = os.environ.get("HEAD_SHA", ""), os.environ.get("GITHUB_EVENT_NAME", "")
    codeql = {}
    # The merge queue tests a pull request on develop's tip, so a stale base is not checked here; CodeQL
    # reports on pull requests only (codeql.yml). A pull request that changes no file runs no CodeQL (TRIVIAL).
    if event == "pull_request" and sha and os.environ.get("TRIVIAL") != "true":
        codeql = codeql_runs(sha, int(os.environ.get("CODEQL_WAIT", "2400")))
        if not codeql:
            codeql = {"analysis": "missing"}
    reasons = ready_reasons(needs, codeql)
    if event == "merge_group":
        reasons += queue_review_reasons()
    for r in reasons:
        print(f"::error title=Not ready::{r}")
    print("ready: " + ("no, see above" if reasons else "every job passed, CodeQL is green"))
    return 1 if reasons else 0


def changed_files(number: int) -> list[str]:
    raw = gh("api", "--paginate", f"repos/{repo()}/pulls/{number}/files?per_page=100", "--jq", ".[].filename")
    return raw.split()


def overlap_warnings(number: int, shared: list[str], older: dict[int, list[str]]) -> list[str]:
    """One warning per older open pull request that changes a shared CI file this one changes."""
    both = ((other, sorted(set(shared) & set(files))) for other, files in sorted(older.items()))
    return [
        f"#{number} and #{other} both change {', '.join(common)}; the one merged second may have to resolve a conflict"
        for other, common in both
        if common
    ]


def cmd_overlap(number: int) -> int:
    """ci.yml job `plan`, pull requests only: warn on this pull request when an older open one into develop changes
    the same shared CI file (SHARED_CI). The newer pull request carries the warning, so each pair is named once. It
    informs and never blocks: it returns 0 whatever it finds, and when GitHub cannot be read."""
    try:
        shared = [f for f in changed_files(number) if SHARED_CI.match(f)]
        if not shared:
            print("overlap: this pull request changes no shared CI file")
            return 0
        listing = gh(
            "pr",
            "list",
            "--state",
            "open",
            "--base",
            "develop",
            "--limit",
            "200",
            "--json",
            "number",
            "--jq",
            ".[].number",
        )
        older = {n: changed_files(n) for n in sorted(int(x) for x in listing.split()) if n < number}
    except (SystemExit, ValueError) as err:
        print(f"overlap: could not be checked ({err}); nothing is blocked")
        return 0
    warnings = overlap_warnings(number, shared, older)
    for w in warnings:
        print(f"::warning title=Shared CI file::{w}")
    print(f"overlap: {len(warnings)} older open pull request(s) change a shared CI file this one changes")
    return 0


def cmd_queue_failure(run: str, attempt: int, conclusion: str, *, branch: str, url: str, dry: bool) -> int:
    if branch == "develop":
        step = develop_push_step(branch, attempt, conclusion)
        print(f"develop push run {run} attempt {attempt}: {conclusion}, so {step}")
        if step == "rerun" and not dry:
            gh("run", "rerun", run, "--failed")
        return 0
    pr, step = queue_pr(branch), queue_step(attempt, conclusion)
    print(f"queue run {run} attempt {attempt} on {branch}: {conclusion}, so {step}" + (f" (#{pr})" if pr else ""))
    if dry or step == "nothing" or pr is None:
        return 0
    state = json.loads(gh("pr", "view", str(pr), "--json", "state,isDraft"))
    if state["state"] != "OPEN":
        print(f"#{pr} is {state['state']}; nothing to do")
        return 0
    if step == "rerun":
        gh("run", "rerun", run, "--failed")
    elif step == "comment":
        gh("pr", "comment", str(pr), "--body", failure_comment(failures(run), url))
        label_add(pr, "queue-failed")
    elif step == "requeue":
        gh("pr", "merge", str(pr), "--auto", "--merge")
    return 0


def label_add(number: int, name: str) -> None:
    """Add a label through the REST issues API: `gh pr edit` fails on this repository's classic Projects."""
    gh("api", "-X", "POST", f"repos/{repo()}/issues/{number}/labels", "-f", f"labels[]={name}")


def self_test() -> int:
    log = (
        "checks\tmake\t2026-11-26T10:00:00.1Z == ci-local-self-test\n"
        "checks\tmake\t2026-11-26T10:00:00.2Z ci-local: 2 jobs run, 1 failed, 0 skipped {'x: red': 'failed'}\n"
        "checks\tmake\t2026-11-26T10:00:01.1Z verify: 1 check(s) failed:\n"
        "checks\tmake\t2026-11-26T10:00:01.2Z   - node scripts/changelog-check.mjs --entries (exit 1)\n"
        "checks\tmake\t2026-11-26T10:00:01.3Z make: *** [make/checks.mk:167: checks] Error 1\n"
        "checks\tmake\t2026-11-26T10:00:02.1Z ##[error]Process completed with exit code 2.\n"
    )
    pytest_log = (
        "j\ts\t2026-11-26T10:00:00Z grep -E ' (FAILED|ERROR)' log\n"
        "j\ts\t2026-11-26T10:00:01Z FAILED tests/test_x.py::test_y - boom"
    )
    noisy = (
        "j\ts\t2026-11-26T10:00:00Z ##[error]  raise RuntimeError('x')\nj\ts\t2026-11-26T10:00:01Z FAILED a.py::t - no"
    )
    green = {"checks": {"result": "success"}, "docs": {"result": "skipped"}}
    cases = [
        (
            "the failed check is named, not a self-test's planted failure or the runner's exit line",
            first_error(log),
            "node scripts/changelog-check.mjs --entries (exit 1)",
        ),
        (
            "a pytest failure is named, not the command that greps for one",
            first_error(pytest_log),
            "FAILED tests/test_x.py::test_y - boom",
        ),
        (
            "a failed test wins over an annotation raised inside a passing one",
            first_error(noisy),
            "FAILED a.py::t - no",
        ),
        ("a cancelled queue run is the queue regrouping, not a failure", queue_step(1, "cancelled"), "nothing"),
        (
            "a log with no error line gives its last line",
            first_error("a\tb\t2026-11-26T10:00:00Z one\na\tb\t2026-11-26T10:00:01Z two"),
            "two",
        ),
        (
            "an annotation loses its marker",
            first_error("j\ts\t2026-11-26T10:00:00Z ##[error]Staging not deployed"),
            "Staging not deployed",
        ),
        ("a green, current pull request is ready", ready_reasons(green, {"analyze python": "success"}), []),
        (
            "a red CodeQL analysis is not ready",
            ready_reasons(green, {"analyze python": "failure"}),
            ["CodeQL analyze python is failure"],
        ),
        (
            "a CodeQL analysis that never reported is not ready",
            len(ready_reasons(green, {"analysis": "missing"})),
            1,
        ),
        (
            "a red or cancelled job is not ready",
            ready_reasons({"checks": {"result": "failure"}, "docs": {"result": "cancelled"}}, {}),
            ["job checks is failure", "job docs is cancelled"],
        ),
        ("a first queue failure reruns the failed jobs", queue_step(1, "failure"), "rerun"),
        ("a second queue failure comments", queue_step(2, "failure"), "comment"),
        ("a green rerun queues the pull request again", queue_step(2, "success"), "requeue"),
        ("a green first run does nothing", queue_step(1, "success"), "nothing"),
        (
            "a first failure of a develop push reruns the failed jobs",
            develop_push_step("develop", 1, "failure"),
            "rerun",
        ),
        ("a second failure of a develop push does not", develop_push_step("develop", 2, "failure"), "nothing"),
        ("a green rerun of a develop push queues nothing", develop_push_step("develop", 2, "success"), "nothing"),
        ("another branch is never rerun as develop", develop_push_step("rc/1.2.0", 1, "failure"), "nothing"),
        ("the queue branch names its pull request", queue_pr("gh-readonly-queue/develop/pr-266-0a1b2c3d"), 266),
        ("any other branch names none", queue_pr("fix/console-chat-card-links"), None),
        (
            "the comment lists each failed job with its line",
            "- `checks`: boom" in failure_comment([("checks", "boom")], "u"),
            True,
        ),
        (
            "the review is the push before the label, not the one in the same second",
            reviewed_head(
                [
                    {"after": "c", "timestamp": "2026-12-10T10:00:00Z"},
                    {"after": "b", "timestamp": "2026-12-10T09:00:00Z"},
                ],
                "2026-12-10T10:00:00Z",
            ),
            "b",
        ),
        ("no push before the label is no reviewed head", reviewed_head([], "2026-12-10T10:00:00Z"), None),
        (
            "an older pull request on the same CI file is named",
            overlap_warnings(12, ["make/checks.mk"], {5: ["make/checks.mk"], 9: ["README.md"]}),
            ["#12 and #5 both change make/checks.mk; the one merged second may have to resolve a conflict"],
        ),
        (
            "a workflow, the plan script, the check list and this gate are shared CI files, a sibling script is not",
            [bool(SHARED_CI.match(f)) for f in (".github/workflows/ci.yml", "scripts/ci-plan.sh", "make/checks.mk")]
            + [bool(SHARED_CI.match(f)) for f in ("scripts/pr_flow.py", "scripts/pr_status.py", "make/pr.mk")],
            [True, True, True, True, False, False],
        ),
    ]
    bad = [f"{name}: got {got!r}, expected {want!r}" for name, got, want in cases if got != want]
    for b in bad:
        print(f"pr_flow self-test FAILED: {b}")
    if not bad:
        print(f"pr_flow self-test: {len(cases)} cases passed")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", choices=["verify", "failures", "ready", "queue-failure", "overlap"])
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--pr", type=int, default=0)
    ap.add_argument("--branch", default="")
    ap.add_argument("--run", default="")
    ap.add_argument("--attempt", type=int, default=1)
    ap.add_argument("--conclusion", default="failure")
    ap.add_argument("--url", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.command == "verify":
        return cmd_verify(a.branch or sys.exit("usage: pr_flow.py verify --branch <branch>"))
    if a.command == "failures":
        return 1 if print_failures(a.run or sys.exit("usage: pr_flow.py failures --run <id>")) else 0
    if a.command == "ready":
        return cmd_ready()
    if a.command == "overlap":
        return cmd_overlap(a.pr or sys.exit("usage: pr_flow.py overlap --pr <number>"))
    if a.command == "queue-failure":
        return cmd_queue_failure(a.run, a.attempt, a.conclusion, branch=a.branch, url=a.url, dry=a.dry_run)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
