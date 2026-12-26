#!/usr/bin/env python3
"""The pull request flow's steps that run on GitHub Actions, each through `gh`. Stdlib only.

  verify --branch B     `make gha-verify`: start verify-full.yml on B, watch it, print each failed job's first error
  failures --run ID     each failed job of a run with its first error line
  ready                 ci.yml job `ready`: fails when CodeQL or a job is red; in the merge queue also when a pull
                        request of the group has no valid `reviewed` label (review_problems), or its newest review
                        verdict (a comment line `Code review at <sha>, level <standard|strong>: pass`, a formal GitHub
                        review, or a delta line `..., since <sha>: pass` for the commits added after a reviewed one)
                        is missing, malformed, says changes or is weaker than its paths need (verdict_problems; the
                        paths that need strong are in config/review-levels.txt). A verdict and a `reviewed` label older
                        than the head's push still hold when the review is bound to the same diff (kept_over): the
                        push only merged develop in (head's files are exactly what merging develop into the reviewed
                        commit gives, carried_over; needs git 2.38, so every call runs the newest git found on PATH and
                        in GIT_DIRS), or the pull request's own diff in its reviewed paths is unchanged, every changed
                        line in its place (a rebase, an amend, a bot's regenerate commit: same_reviewed_diff, which
                        compares git's own trees and needs 2.38 only where develop changed a file the pull request also
                        changes)
  queue-failure         queue-retry.yml: a failed merge queue run whose every failed job shows a runner or network
                        fault (INFRA_SIGNS, never a line of a test's own output and never a job's timeout) queues its
                        head again once, on a fresh batch built on develop's tip, with
                        the token the workflow makes from the GitHub App secrets QUEUE_APP_ID and QUEUE_APP_KEY, passed
                        in QUEUE_TOKEN (an enqueue made with the workflow's own token starts no run); with no token, or
                        one GitHub refuses, it comments the failed jobs and `make requeue PR=<n>`, labels the pull
                        request queue-failed, and a refused token fails the run. A red the code carries is handed to a
                        person at once the same way, since a retry lands on the same red, and so is a head whose review
                        no longer holds (review_reasons_of, with the reason). A second failure of the same
                        head comments each failed job, its first error line and the pull requests ahead in the batch,
                        and drops it. A job that failed in this queue run and in the one before it opens one issue
                        labelled `queue-paused`, and while one is open nothing is put back (close it once the cause is
                        fixed, which starts the count again: only queue runs that started after the newest closed one
                        was closed are compared; `queue-paused` prints it and exits 1). When gh cannot open that issue
                        or read the run before, the pull request is still handed to a person and nothing is put back.
                        A failed push run on develop (the full run, when one was due) reruns its failed jobs once, from
                        main's copy of queue-retry.yml only once that copy starts for develop
  queue-paused          prints the open `queue-paused` issue and exits 1, or exits 0 with none
  overlap --pr N        ci.yml job `plan`, pull requests only: warns when an older open pull request changes the same
                        shared CI file (SHARED_CI); never fails
  --self-test           every decision below on planted input

The decisions are pure functions (first_error, ready_reasons, queue_step, develop_push_step, overlap_warnings); the
commands around them only read and write GitHub. `--dry-run` on queue-failure prints what would be done and changes
nothing.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

WORKFLOW = "verify-full.yml"
RED = ("failure", "cancelled", "timed_out")
STAMP = re.compile(r"^\S*\d{4}-\d\d-\d\dT[\d:.]+Z ?")
WRITERS = ("admin", "maintain", "write")
# Seconds a short gh lookup may take before the caller treats it as failed: a gh that never answers (network down, a
# login prompt on a closed terminal) would otherwise hold a push or a gate for ever. Not for `gh run watch`.
GH_TIMEOUT = 30
QUEUE_BRANCH = re.compile(r"^gh-readonly-queue/[^/]+(?:/.+)?/pr-(\d+)-[0-9a-f]+$")
# What a red from the runner or the network looks like, as an annotation or a log line, against a red the code carries.
# Only the first is worth a retry: a retry of the second lands on the same red. A job's timeout is not here: every job
# sets timeout-minutes, so a timeout is a hang the code carries (a deadlock, a wait that never returns) and a retry
# lands on the same hang. A line of a test's own output never counts either (runner_fault): the service under test
# answering 5xx, or a test that resolves a bad host, prints the same words.
INFRA_SIGNS = re.compile(
    r"runner has received a shutdown signal|lost communication with the server|received request to deprovision"
    r"|the job was not acquired|no space left on device"
    r"|tls handshake timeout|temporary failure in name resolution|could not resolve host|toomanyrequests"
    r"|\b(?:http|status)[ :]+(?:429|5\d\d)\b|api rate limit exceeded",
    re.IGNORECASE,
)
# The lines of a pytest log that are a test's own: a FAILED or ERROR line naming a test, and the `E` lines under it.
TEST_FAILED = re.compile(r"(?:FAILED|ERROR) \S+(?:::| - )")
TEST_DETAIL = "E   "
# The label of the issue that holds the queue: while one is open nothing is put back (queue_paused).
PAUSE_LABEL = "queue-paused"
# The files every pull request's checks run through: two pull requests that change one of them conflict late.
SHARED_CI = re.compile(r"^(\.github/workflows/[^/]+|scripts/ci-plan\.sh|make/checks\.mk|scripts/pr_flow\.py)$")
# The review verdict: the first line of a comment from someone with write access. The paths that need a strong review
# are listed in LEVELS_FILE, which the queue reads from develop's tip so a pull request cannot loosen the list it is
# judged by.
LEVELS_FILE = "config/review-levels.txt"
REVIEW_LEVELS = ("standard", "strong")  # weakest first
VERDICT_START = "code review at"
# `Code review at <sha>, level <word>[, since <sha>]: pass|changes` in any case, then whatever follows the result (a
# full stop, or `, looks fine`). The level word is checked against REVIEW_LEVELS afterwards. A line from before the
# levels has no `, level X` and is a standard verdict, so pull requests reviewed then keep it. `since <sha>` marks a
# delta verdict: the reviewer read only the commits added after <sha>, and an earlier pass at <sha> covers the rest.
VERDICT_LINE = re.compile(
    rf"{VERDICT_START}\s+([0-9a-f]{{7,40}})(?:\s*,\s*level\s+(\w+))?(?:\s*,\s*since\s+([0-9a-f]{{7,40}}))?"
    r"\s*:\s*(pass|changes)\b",
    re.IGNORECASE,
)
# The commit a verdict line names, however the rest of it reads: a delta looks at the newest line about its commit, and
# a line it cannot read as a verdict is still about that commit.
VERDICT_NAMES = re.compile(rf"{VERDICT_START}\s+([0-9a-f]{{7,40}})", re.IGNORECASE)
FILE_LIST_CAP = 3000  # GitHub lists at most this many files of a pull request
# The docs review: a pull request that changes a public page (a path in PAGES_FILE, which the gate reads from develop's
# tip like LEVELS_FILE) needs a comment from someone with write access whose first line is exactly
# `Docs review at <first 9 of the head>: pass` and whose second line is `Reader check: <what a reader can now do, or
# what was removed>`. A lint cannot see noise, so the reviewer says what the page now does for a reader. A pull request
# that adds a page under docs/guide also carries a `New page reason:` line in its body, as a new plan page carries its
# new-page-reason comment.
PAGES_FILE = "config/docs-public-paths.txt"
DOCS_VERDICT_START = "docs review at"
DOCS_VERDICT = re.compile(r"Docs review at ([0-9a-f]{9}): (pass|changes)\s*")
READER_LINE = "`Reader check: <what a reader can now do, or what was removed>`"
DOCS_SHAPE = f"`Docs review at <first 9 of the head>: pass`, then a line {READER_LINE}"
READER_CHECK = re.compile(r"Reader check: (\S.*)")
NEW_PAGE = re.compile(r"^docs/guide/.+\.md$")
NEW_PAGE_REASON = re.compile(r"^New page reason:[ \t]*(.*)$", re.MULTILINE)
MIN_WORDS = {"reader check": 3, "new page reason": 5}  # fewer words cannot say what changed, or what was checked
# The timeline events the gate reads, as gh prints them (one array per page): label changes, comments and formal
# reviews. A comment's author is `user` on a comment and `actor` on a label change; a review has `user`, `submitted_at`,
# `state` and the commit it was given on (`commit_id`).
TIMELINE_JQ = (
    '[.[] | select(.event | IN("labeled","unlabeled","commented","reviewed"))'
    ' | {event, label: (.label.name // ""), actor: (.actor.login // .user.login // ""),'
    ' at: (.created_at // .submitted_at // ""), body: (.body // ""),'
    ' state: ((.state // "") | ascii_downcase), commit: (.commit_id // "")}]'
)
# Files a bot rebuilds from reviewed code (ci.yml job `generated-commit`): the OpenAPI documents and the SDKs' generated
# layer. A change to only these leaves a verdict standing, unless the path is also a strong one
# (config/review-levels.txt).
GENERATED = (
    # \Z, not $: git names a path exactly, and `$` also matches before a final newline in the name.
    re.compile(r"^services/[^/]+/openapi\.json\Z"),
    re.compile(r"^sdk/typescript/src/generated/"),
    re.compile(r"^sdk/python/src/ops_ai/_generated/"),
)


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
        [ln for ln in lines if TEST_FAILED.match(ln)],
        listed,
        [ln for ln in lines if "##[error]" in ln],
        [ln for ln in lines if ln.startswith(TEST_DETAIL)],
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


def put_back_mark(head: str) -> str:
    """The hidden line on the comment that puts a head back in the queue; a second red of the same head finds it."""
    return f"<!-- queue-put-back {head} -->"


def queue_step(conclusion: str, head: str, comments: list[str], *, infra: bool = True, paused: bool = False) -> str:
    """What a red merge queue run asks for: putback (the head's first red, and a fault of the runner or the network:
    queue it again, so it lands on a fresh batch built on develop's tip), drop (that head was already put back once),
    handoff (a red the code carries, which a retry would repeat, or a queue that is paused: a person decides), or
    nothing. A rerun of the old batch repeated a red carried by a pull request ahead of this one, on the same base, and
    then dropped this one."""
    # A cancelled run is the queue rebuilding its group, not a failure of this pull request.
    if conclusion not in ("failure", "timed_out"):
        return "nothing"
    if paused:
        return "handoff"
    if any(put_back_mark(head) in body for body in comments):
        return "drop"
    return "putback" if infra else "handoff"


def runner_fault(line: str) -> bool:
    """True when a failed job's first error is a fault of the runner or the network (INFRA_SIGNS) and not a line of a
    test's own output (a pytest FAILED or ERROR line, or an `E` line under it): a test sees any status or host failure
    the code can cause, so such a line says nothing about the runner."""
    return not (TEST_FAILED.match(line) or line.startswith(TEST_DETAIL)) and bool(INFRA_SIGNS.search(line))


def infrastructure_failure(failed: list[tuple[str, str]]) -> bool:
    """True when every failed job's first error is a runner or network fault (runner_fault). A run whose failed jobs
    could not be read is not one: nothing says a retry would end differently."""
    return bool(failed) and all(runner_fault(line) for _, line in failed)


def ahead_of(run: str, branch: str, pr: int) -> list[int]:
    """The pull requests merged into the batch ahead of `pr`: any of them may have carried the red."""
    base = branch.split("/")[1]
    batch = json.loads(gh("run", "view", run, "--json", "headSha"))["headSha"]
    jq = '.commits[].commit.message | split("\\n")[0]'
    lines = gh("api", f"repos/{repo()}/compare/{base}...{batch}", "--jq", jq, check=False)
    found = [int(n) for n in re.findall(r"^Merge pull request #(\d+)", lines, re.M)]
    return [n for n in dict.fromkeys(found) if n != pr]


def develop_push_step(branch: str, attempt: int, conclusion: str) -> str:
    """What a finished push run on develop asks for: rerun (its first failure), or nothing. A full run of develop runs
    every job, so a flaky job fails it more often than it failed the path-planned run. There is no pull request to
    comment on or queue. Not reached until queue-retry.yml on main starts for develop (GitHub runs main's copy, which
    starts for the merge queue only): until then `make ci-full-run` is what runs a red develop again, and the full run
    itself opens the issue `develop is red` (scripts/ci_clock.py)."""
    failed = conclusion in ("failure", "timed_out")
    return "rerun" if branch == "develop" and attempt <= 1 and failed else "nothing"


def queue_pr(branch: str) -> int | None:
    m = QUEUE_BRANCH.match(branch)
    return int(m.group(1)) if m else None


def failure_comment(
    failed: list[tuple[str, str]],
    url: str,
    ahead: list[int],
    *,
    pr: int | None = None,
    head: str | None = None,
    then: str = "Fix it, then",
) -> str:
    """The comment that leaves a pull request for a person: the head sentence, each failed job's first error, who was
    ahead in the batch, and the command that queues it again. The default head is the second failure's drop."""
    rows = "\n".join(f"- `{name}`: {line}" for name, line in failed) or "- no failed job could be read"
    head = head or f"The merge queue run failed twice on this head ({url}), so this pull request is out of the queue."
    carried = (
        "Ahead of it in the batch: " + ", ".join(f"#{n}" for n in ahead) + "; the red may be theirs."
        if ahead
        else "Nothing was ahead of it in the batch."
    )
    return f"{head}\n\n{rows}\n\n{carried}\n\n{then} `make requeue PR={'<n>' if pr is None else pr}`."


def gh(
    *args: str,
    check: bool = True,
    stdin: str | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """gh's output; a failure exits with gh's message when `check` is set. `timeout` (seconds) raises
    subprocess.TimeoutExpired instead of waiting for ever; a caller that passes it handles that. `env` is the
    environment of this one process, for a call that needs another token than the process's own."""
    r = subprocess.run(
        ["gh", *args], capture_output=True, text=True, input=stdin, check=False, timeout=timeout, env=env
    )
    if check and r.returncode != 0:
        sys.exit(f"gh {' '.join(args[:4])}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def repo() -> str:
    return (
        os.environ.get("GITHUB_REPOSITORY")
        or gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner", timeout=GH_TIMEOUT).strip()
    )


def ci_ok(sha: str, slug: str = "{owner}/{repo}", gh_bin: str = "gh") -> str:
    """The newest `ci-ok` check run of exactly `sha`: its conclusion, or its status while it has none (`in_progress`);
    `none` when the commit has no such run; "" when gh could not say (an error, no answer within GH_TIMEOUT, no gh
    installed, not JSON). The one reader of the required job, for the merge queue (pr_status.py) and the box gate
    (box_gate.py): a caller that wants a green compares with `success`, so "" is never one. `slug` defaults to the
    repository of the current directory (gh fills the placeholders)."""
    try:
        done = subprocess.run(
            [gh_bin, "api", f"repos/{slug}/commits/{sha}/check-runs?check_name=ci-ok&filter=all&per_page=100"],
            capture_output=True,
            text=True,
            check=False,
            timeout=GH_TIMEOUT,
        )
        if done.returncode:
            return ""
        # check_name narrows the list on GitHub's side; the name test keeps it narrow if that is ever ignored, because a
        # newer green run of another job (lint) must not read as the answer for ci-ok.
        runs = sorted(
            (r for r in json.loads(done.stdout)["check_runs"] if isinstance(r, dict) and r.get("name") == "ci-ok"),
            key=lambda r: str(r.get("started_at") or ""),
        )
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return ""
    return str(runs[-1].get("conclusion") or runs[-1].get("status") or "") if runs else "none"


def failure_annotation(job_id: int | str) -> str:
    """The first failure annotation of a job's check run (a job id is its check run's id), as one line, or "" when it
    has none or GitHub cannot say. The runner's own failures (a shutdown, a lost connection, a timeout) and the checks
    keep_going.sh names are annotations, and `gh run view --log-failed` printed nothing for 2 of 2 failed queue runs
    tried. The runner's bare "Process completed with exit code N" says nothing and is skipped."""
    try:
        raw = gh("api", f"repos/{repo()}/check-runs/{job_id}/annotations?per_page=50", timeout=GH_TIMEOUT)
        notes = json.loads(raw)
    except (SystemExit, ValueError, OSError, subprocess.TimeoutExpired):
        return ""
    for note in notes if isinstance(notes, list) else []:
        text = first_line(str(note.get("message") or ""))
        if note.get("annotation_level") == "failure" and text and "Process completed with exit code" not in text:
            return text[:300]
    return ""


def red_jobs(run: str) -> list[tuple[str, int | None]]:
    """Each failed job of a run, by name and id. ci-ok, ready and verify only repeat that another job failed."""
    jobs = json.loads(gh("run", "view", run, "--json", "jobs"))["jobs"]
    return [
        (job["name"], job.get("databaseId"))
        for job in jobs
        if job.get("conclusion") in RED and job["name"] not in ("ci-ok", "ready", "verify")
    ]


def failures(run: str) -> list[tuple[str, str]]:
    """Each failed job with the first error of its failed steps (`gh run view --log-failed`: job, step, line). A job
    whose log gh cannot read, or whose failure annotation is a runner or network fault, is named by that annotation."""
    red = red_jobs(run)
    logs: dict[str, list[str]] = {}
    for raw in gh("run", "view", run, "--log-failed", check=False).splitlines():
        logs.setdefault(raw.split("\t", 1)[0], []).append(raw)
    out = []
    for name, job_id in red:
        line = first_error("\n".join(logs[name])) if name in logs else ""
        note = failure_annotation(job_id) if job_id else ""
        if note and (not line or runner_fault(note)):
            line = note
        out.append((name, line or "no log of a failed step"))
    return out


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


# Folders searched for a git besides PATH: a Mac's PATH can lead to an old git (2.33) while a newer one is installed.
GIT_DIRS = ("/usr/bin", "/opt/homebrew/bin", "/usr/local/bin")


def git_version(binary: str) -> tuple[int, ...]:
    """What `binary --version` says as numbers, such as (2, 54, 0); empty when it cannot be run or says nothing."""
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(int(n) for n in re.findall(r"\d+", out)[:3])


@functools.cache
def newest_git(path: str, extra: tuple[str, ...]) -> str:
    """The newest git among those found along `path` and in the folders `extra`; the earlier one when two are alike,
    so a machine with one git is unchanged. `make relabel` runs on a person's machine and the queue on a runner, and
    both judge the carry-over (carried_over) with whatever git this names, so neither is held to an old one."""
    found: dict[str, tuple[int, ...]] = {}
    for folder in [*path.split(os.pathsep), *extra]:
        # A relative folder (`.`, `bin`, an empty entry) is a folder of the checkout the gate runs in, and a git there
        # would be the pull request's own file.
        binary = shutil.which("git", path=folder) if os.path.isabs(folder) else None
        if binary and binary not in found:
            found[binary] = git_version(binary)
    return max(found, key=lambda b: found[b], default="git")


def git_cmd(*args: str) -> list[str]:
    """A git command line, run by the newest git on the machine."""
    return [newest_git(os.environ.get("PATH", ""), GIT_DIRS), *args]


def git(*args: str, cwd: str | None = None) -> str:
    done = subprocess.run(git_cmd(*args), capture_output=True, text=True, errors="replace", cwd=cwd, check=True)
    return done.stdout


def has_commit(sha: str, cwd: str | None) -> bool:
    found = subprocess.run(git_cmd("cat-file", "-e", f"{sha}^{{commit}}"), capture_output=True, cwd=cwd, check=False)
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


MERGE_TREE_GIT = (2, 38)


def merged_tree(reviewed: str, develop: str, cwd: str | None = None) -> str | None:
    """The tree git makes by merging the develop commit `develop` into `reviewed`, or None when the merge conflicts.
    `git merge-tree --write-tree` is a real three-way merge from the two commits' merge base, so a hunk lands where
    the merge puts it; applying develop's patch does not, because `git apply` takes the nearest matching context and a
    function moved in the pull request can take a hunk meant for another. Nothing in the checkout moves."""
    done = subprocess.run(
        git_cmd("merge-tree", "--write-tree", reviewed, develop), capture_output=True, text=True, cwd=cwd, check=False
    )
    if done.returncode == 1:
        return None
    if done.returncode:
        raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, done.stderr)
    return done.stdout.splitlines()[0].strip()


def carried_over(reviewed: str, head: str, develop: str, cwd: str | None = None) -> tuple[bool, str]:
    """Whether a review given while the branch was at `reviewed` still covers `head`, a later head of the same pull
    request: head's files are exactly what merging develop (the develop commit head last merged) into the reviewed
    commit gives, nothing else. That holds when develop was merged in cleanly, and not when a commit changed the pull
    request, a conflict fix rewrote a line of it, or a changed line moved. Anything that cannot be compared says no, and
    git older than 2.38 cannot merge this way: it says no and never compares another way. The second value is why."""
    try:
        merge_tree_ready(cwd)
        fetch_missing([reviewed, head, develop], cwd)
        merged = merged_tree(reviewed, git("merge-base", head, develop, cwd=cwd).strip(), cwd)
        same = merged is not None and merged == git("rev-parse", f"{head}^{{tree}}", cwd=cwd).strip()
    except ValueError as err:
        return False, str(err)
    except (subprocess.CalledProcessError, OSError) as err:
        detail = (getattr(err, "stderr", "") or str(err)).strip().splitlines()
        return False, f"the diffs could not be compared: {detail[0] if detail else err.__class__.__name__}"
    return (True, "") if same else (False, "the pull request's own diff changed since the review")


def merge_tree_ready(cwd: str | None = None) -> None:
    """Raises ValueError, saying why, when the git the gate runs cannot merge two commits into a tree: a comparison that
    needs the merge never falls back to another way of reading it."""
    version = tuple(int(n) for n in re.findall(r"\d+", git("version", cwd=cwd))[:2])
    if version < MERGE_TREE_GIT:
        raise ValueError(f"git {version[0]}.{version[1]} is older than 2.38, which the carry-over needs; review again")


def tree_paths(left: str, right: str, cwd: str | None = None) -> set[str]:
    """The paths whose content or mode differs between two commits or trees, as git names them (`--name-only -z`: NUL
    separated bytes, each decoded without loss). Nothing here reads patch text, where a lone carriage return or a
    line that looks like a header can move content under another path."""
    show = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none", "--name-only", "-z")
    done = subprocess.run(git_cmd(*show, left, right), capture_output=True, cwd=cwd, check=True)
    return {raw.decode("utf-8", "surrogateescape") for raw in done.stdout.split(b"\0") if raw}


def own_changes(
    reviewed: str, head: str, develop: str, relevant: Callable[[str], bool], cwd: str | None = None
) -> set[str]:
    """The relevant paths where the pull request's own change in `head` is not the one in `reviewed`, compared on git's
    trees with every line in its place. A path develop left alone between the two commits' merge bases must be the same
    file in both. A path develop changed is compared with what merging develop into `reviewed` gives (the carry-over's
    merge, git 2.38), because the same lines can land in another function there. A path neither commit changes against
    develop is not the pull request's. Raises ValueError when the merge is needed and git is too old, and
    CalledProcessError or OSError when a commit cannot be read: the caller says no."""
    fetch_missing([reviewed, head, develop], cwd)
    base_before = git("merge-base", develop, reviewed, cwd=cwd).strip()
    base_after = git("merge-base", develop, head, cwd=cwd).strip()
    own = {p for p in tree_paths(base_before, reviewed, cwd) | tree_paths(base_after, head, cwd) if relevant(p)}
    by_develop = tree_paths(base_before, base_after, cwd)
    differ = tree_paths(reviewed, head, cwd)
    changed = {p for p in own if p in differ and p not in by_develop}
    merged_in = own & by_develop
    if merged_in:
        merge_tree_ready(cwd)
        merged = merged_tree(reviewed, base_after, cwd)
        changed |= merged_in if merged is None else merged_in & tree_paths(merged, head, cwd)
    return changed


def reviewed_path(path: str, strong: list[re.Pattern[str]]) -> bool:
    """Whether a change to `path` is part of what a reviewer reads: every path but the generated ones, and a generated
    path that is also a strong path (a strong match is never split off)."""
    return not any(g.search(path) for g in GENERATED) or any(s.search(path) for s in strong)


def same_reviewed_diff(
    reviewed: str, head: str, develop: str, strong: list[re.Pattern[str]], cwd: str | None = None
) -> tuple[bool, str]:
    """Whether the commit `reviewed` and `head` carry the same diff against develop in every reviewed path, with each
    changed line in the same place (own_changes). A rebase, an amend, a develop merge or a bot's regenerate commit
    leaves it alone; a changed hunk that moved, even to a function with the same lines, does not. A merge is only
    needed where develop changed a file the pull request also changes. Anything that cannot be compared says no."""
    try:
        moved = sorted(own_changes(reviewed, head, develop, lambda p: reviewed_path(p, strong), cwd))
    except ValueError as err:
        return False, f"the diffs could not be compared: {err}"
    except (subprocess.CalledProcessError, OSError) as err:
        detail = (getattr(err, "stderr", "") or str(err)).strip().splitlines()
        return False, f"the diffs could not be compared: {detail[0] if detail else err.__class__.__name__}"
    if moved:
        more = f" and {len(moved) - 1} more" if len(moved) > 1 else ""
        return False, f"the pull request's own diff changed since the review ({moved[0]}{more})"
    return True, ""


def kept_over(
    reviewed: str, head: str, develop: str, strong: list[re.Pattern[str]], cwd: str | None = None
) -> tuple[bool, str]:
    """Whether a review given at `reviewed` still covers `head`: develop was merged in cleanly (carried_over), or the
    pull request's own diff in its reviewed paths is the one reviewed, in the same place (same_reviewed_diff; it needs
    git 2.38 only where develop changed a file the pull request also changes). The reason is carried_over's when
    neither holds."""
    carried, why = carried_over(reviewed, head, develop, cwd)
    if carried:
        return True, ""
    same, why_same = same_reviewed_diff(reviewed, head, develop, strong, cwd)
    if same:
        return True, ""
    return False, (why if why_same.startswith("the diffs could not") else why_same)


def delta_reaches(
    since: str, sha: str, develop: str, strong: list[re.Pattern[str]], cwd: str | None = None
) -> tuple[bool, str]:
    """Whether the commits added after `since`, up to `sha`, leave every strong path alone, so a delta verdict may speak
    for them: a change under a strong path needs a full review. A strong path is always a reviewed one (a generated path
    that is also strong is not split off)."""
    try:
        moved = sorted(own_changes(since, sha, develop, lambda p: any(s.search(p) for s in strong), cwd))
    except ValueError as err:
        return False, f"the added commits could not be compared: {err}"
    except (subprocess.CalledProcessError, OSError) as err:
        detail = (getattr(err, "stderr", "") or str(err)).strip().splitlines()
        return False, f"the added commits could not be compared: {detail[0] if detail else err.__class__.__name__}"
    if moved:
        return False, f"the added commits change {moved[0]}, a strong path, which needs a full review"
    return True, ""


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


def read_levels(text: str) -> list[re.Pattern[str]]:
    """The strong-path patterns of config/review-levels.txt: lines `strong <regex>`, blank lines and `#` comments
    skipped. A line of any other shape, a regex that does not compile or a file with no pattern raises, so a damaged
    list refuses the queue; an empty one would make every pull request standard."""
    found = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        level, _, pattern = line.partition(" ")
        if level != "strong" or not pattern.strip():
            raise ValueError(f"{LEVELS_FILE} line {number} is not `strong <regex>`")
        try:
            found.append(re.compile(pattern.strip()))
        except re.error as err:
            raise ValueError(f"{LEVELS_FILE} line {number}: {err}") from err
    if not found:
        raise ValueError(f"{LEVELS_FILE} lists no path")
    return found


def level_needed(pr: dict, strong: list[re.Pattern[str]]) -> tuple[str, str]:
    """The review level a pull request's changed paths need, and what sets it: the first path a strong pattern matches.
    GitHub lists at most FILE_LIST_CAP files, so a pull request with that many may hide a strong path and needs one."""
    if pr["changed_files"] >= FILE_LIST_CAP:
        return "strong", f"it changes {pr['changed_files']} files and GitHub lists at most {FILE_LIST_CAP}"
    hit = next((f for f in pr["files"] if any(p.search(f) for p in strong)), None)
    return ("strong", hit) if hit else ("standard", "")


def first_line(body: str) -> str:
    """The first line of a comment, without the blank space around it; empty for a comment with no text."""
    return next(iter(body.strip().splitlines()), "").strip()


def verdict_text(event: dict) -> str:
    """The verdict line an event holds, or "". A comment holds one when its first line starts `Code review at`. A formal
    GitHub review holds the first line of its body when that starts so; with no such line, an approval is a standard
    pass and a request for changes a standard `changes`, both at the commit the review was given on. A dismissed review,
    or one that only comments, holds none."""
    if event["event"] not in ("commented", "reviewed") or event.get("state") == "dismissed":
        return ""
    first = first_line(event["body"])
    if first.lower().startswith(VERDICT_START):
        return first
    sha = event.get("commit", "")
    wording = {"approved": "pass", "changes_requested": "changes"}.get(event.get("state", ""))
    return f"{VERDICT_START.capitalize()} {sha}, level standard: {wording}" if sha and wording else ""


def verdict_problems(
    pr: dict,
    events: list[dict],
    permission: Callable[[str], str],
    strong: list[re.Pattern[str]],
    covers: Callable[[str], tuple[bool, str]],
    *,
    delta: Callable[[str, str], tuple[bool, str]] | None = None,
) -> list[str]:
    """Why a pull request's review verdicts do not clear it for the queue; empty when they do. A verdict is the first
    line of a comment or of a formal review's body, `Code review at <sha>, level <standard|strong>: pass|changes` in any
    case with anything after the result, or a formal approval or request for changes (verdict_text), from someone with
    write access; later lines are not read. It speaks for the head when `covers(sha)` says so (the sha is the head, or a
    commit whose review carried over, or whose diff is the head's). The newest such line decides: `changes` refuses;
    `pass` refuses when its level is below what the changed paths need (level_needed), and a strong pass clears a
    standard path; a line without `, level X` (written before the levels) is a standard verdict; a first line that
    starts `Code review at` but does not read that way (an unknown level, a result that is neither word) refuses; no
    verdict refuses. A delta verdict, `..., since <sha>: pass`, says the reviewer read only the commits added after
    <sha>: it holds when `delta(sha, since)` finds them clear of strong paths and the newest earlier verdict that names
    <sha> is a pass (a `changes` after the pass refuses), and then stands at the level of the full review it builds on.
    Anyone without write access is not read."""
    need, because = level_needed(pr, strong)
    lines = [
        (e, text)
        for e in sorted((x for x in events if x["event"] in ("commented", "reviewed")), key=lambda x: x["at"])
        if (text := verdict_text(e))
    ]
    writes: dict[str, bool] = {}

    def writer(who: str) -> bool:
        if who not in writes:
            writes[who] = permission(who) in WRITERS
        return writes[who]

    def basis(i: int) -> tuple[str, str]:
        """The level the verdict `lines[i]` speaks for, or "" and why it cannot stand: its own when it is a full
        review; a delta verdict's is the level of the pass it builds on, once the added commits are clear."""
        found = VERDICT_LINE.match(lines[i][1])
        level = ((found.group(2) if found else "") or "standard").lower()
        since = (found.group(3) or "").lower() if found else ""
        if level not in REVIEW_LEVELS:
            return "", f"the verdict it builds on has an unknown level ({level})"
        if not since:
            return level, ""
        ok, why = delta(found.group(1).lower(), since) if delta else (False, "this check cannot read a delta verdict")
        if not ok:
            return "", why
        # The newest verdict that names `since` is the one a delta builds on: a pass that a later `changes` on the same
        # commit refused is not covered, and a delta of its own is followed down to the full review under it.
        for j in range(i - 1, -1, -1):
            named = VERDICT_NAMES.match(lines[j][1])
            if named is None or not writer(lines[j][0]["actor"]):
                continue
            about = named.group(1).lower()
            if not (about.startswith(since) or since.startswith(about)):
                continue
            earlier = VERDICT_LINE.match(lines[j][1])
            if earlier is None:
                return "", f"the newest verdict on {since} is malformed ({lines[j][1][:60]!r})"
            if earlier.group(4).lower() != "pass":
                return "", f"the newest verdict on {since} says {earlier.group(4).lower()}, not pass"
            return basis(j)
        return "", f"it builds on {since}, which has no earlier pass"

    elsewhere = ""
    for i in range(len(lines) - 1, -1, -1):
        e, line = lines[i]
        who = e["actor"]
        if not writer(who):
            continue
        found = VERDICT_LINE.match(line)
        level = ((found.group(2) if found else "") or "standard").lower()
        if not found or level not in REVIEW_LEVELS:
            shape = "`Code review at <sha>, level <standard|strong>: pass`"
            return [f"the newest review verdict line is malformed ({line[:80]!r}); it reads {shape}"]
        sha, result = found.group(1).lower(), found.group(4).lower()
        covered, why = covers(sha)
        if not covered:
            elsewhere = elsewhere or f"the newest verdict is for {sha}, not the head: {why}"
            continue
        if result == "changes":
            return [f"the newest review verdict on its head says changes ({who} at {e['at']})"]
        level, why = basis(i)
        if not level:
            return [f"the newest review verdict on its head is a delta that cannot stand: {why}"]
        if REVIEW_LEVELS.index(level) < REVIEW_LEVELS.index(need):
            return [f"its paths need a {need} review ({because}); the newest pass is {level} ({who} at {e['at']})"]
        return []
    shape = "a comment line `Code review at <sha>, level <standard|strong>: pass` from someone with write access"
    return [f"it has no review verdict on its head ({shape})" + (f"; {elsewhere}" if elsewhere else "")]


def full_sha(pr: dict, sha: str, cwd: str | None = None) -> str | None:
    """The full commit id a verdict's sha names: the head or a commit pushed to the branch, else a commit the checkout
    holds. None when it names none, or two."""
    known = {c for c in [pr["head_sha"], *(p["after"] for p in pr["pushes"])] if c.startswith(sha)}
    if known:
        return known.pop() if len(known) == 1 else None
    done = subprocess.run(
        git_cmd("rev-parse", "--verify", "-q", f"{sha}^{{commit}}"),
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )
    return done.stdout.strip() or None


def verdict_covers(
    pr: dict, develop: str, cwd: str | None = None, strong: list[re.Pattern[str]] | None = None
) -> Callable[[str], tuple[bool, str]]:
    """The `covers` of verdict_problems: a sha speaks for the head when it is the head's, or when it names a commit of
    this pull request whose review kept_over holds (develop was merged in, or the diff in the reviewed paths is the
    same: a rebase, an amend, a bot's regenerate commit). A sha the gate cannot name as one commit says no."""

    def covers(sha: str) -> tuple[bool, str]:
        if pr["head_sha"].startswith(sha):
            return True, ""
        full = full_sha(pr, sha, cwd)
        if full is None:
            return False, f"{sha} is not one commit of this pull request that the gate can find"
        return kept_over(full, pr["head_sha"], develop, strong or [], cwd)

    return covers


def verdict_delta(
    pr: dict, develop: str, cwd: str | None = None, strong: list[re.Pattern[str]] | None = None
) -> Callable[[str, str], tuple[bool, str]]:
    """The `delta` of verdict_problems: the added commits are those between two commits of this pull request, named by
    a delta verdict; delta_reaches judges them."""

    def delta(sha: str, since: str) -> tuple[bool, str]:
        added, earlier = full_sha(pr, sha, cwd), full_sha(pr, since, cwd)
        if added is None or earlier is None:
            return False, f"{since} or {sha} is not one commit of this pull request that the gate can find"
        return delta_reaches(earlier, added, develop, strong or [], cwd)

    return delta


def strong_paths(develop: str, cwd: str | None = None) -> list[re.Pattern[str]]:
    """The strong-path patterns from `develop`'s copy of the list: a pull request cannot loosen the list it is judged
    by. Raises ValueError when the list cannot be read or is damaged, so every caller fails closed."""
    try:
        text = git("show", f"{develop}:{LEVELS_FILE}", cwd=cwd)
    except (subprocess.CalledProcessError, OSError) as err:
        raise ValueError(f"{LEVELS_FILE} could not be read from {develop}") from err
    return read_levels(text)


def verdict_reasons(
    pr: dict,
    events: list[dict],
    develop: str,
    cwd: str | None = None,
    covers: Callable[[str], tuple[bool, str]] | None = None,
) -> list[str]:
    """verdict_problems with its inputs read: the strong paths from `develop`'s copy of the list, git for the
    carry-over and the diffs, and GitHub for who may write. Used by the queue run and by `make queue`, so they never
    disagree. `covers` stands in for verdict_covers when a caller needs a narrower rule (`make queue` asks which verdict
    names the head itself)."""
    strong = strong_paths(develop, cwd)
    covering = covers or verdict_covers(pr, develop, cwd, strong)
    delta = verdict_delta(pr, develop, cwd, strong)
    reasons = verdict_problems(pr, events, permission_of, strong, covering, delta=delta)
    pages, new_pages = page_lists(develop, cwd)
    return reasons + docs_review_problems(pr, events, permission_of, pages, covering, new_pages=new_pages)


def read_page_lists(text: str) -> tuple[list[re.Pattern[str]], list[re.Pattern[str]]]:
    """The patterns of config/docs-public-paths.txt: `page <regex>` lines (a change to a matching path needs a docs
    review) and `newpage <regex>` lines (a matching path that is added is a new reader page: it needs the review and a
    `New page reason:` too; a list with none keeps NEW_PAGE, the guide). Blank lines and `#` comments are skipped. A
    damaged line, a regex that does not compile or a file with no `page` pattern raises, so a damaged list refuses the
    queue; an empty one would exempt every pull request from the docs review."""
    found: dict[str, list[re.Pattern[str]]] = {"page": [], "newpage": []}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        kind, _, pattern = line.partition(" ")
        if kind not in found or not pattern.strip():
            raise ValueError(f"{PAGES_FILE} line {number} is not `page <regex>` or `newpage <regex>`")
        try:
            found[kind].append(re.compile(pattern.strip()))
        except re.error as err:
            raise ValueError(f"{PAGES_FILE} line {number}: {err}") from err
    if not found["page"]:
        raise ValueError(f"{PAGES_FILE} lists no path")
    return found["page"], found["newpage"] or [NEW_PAGE]


def read_page_paths(text: str) -> list[re.Pattern[str]]:
    """The `page` patterns of the list (see read_page_lists)."""
    return read_page_lists(text)[0]


def page_lists(develop: str, cwd: str | None = None) -> tuple[list[re.Pattern[str]], list[re.Pattern[str]]]:
    """The page and newpage patterns from `develop`'s copy of the list, so a pull request cannot loosen the list it is
    judged by. The tree's own copy is read only while develop has none (the pull request that adds the list). Raises
    ValueError when no copy can be read or one is damaged, so every caller fails closed."""
    try:
        text = git("show", f"{develop}:{PAGES_FILE}", cwd=cwd)
    except (subprocess.CalledProcessError, OSError):
        try:
            text = (Path(cwd) if cwd else Path.cwd()).joinpath(PAGES_FILE).read_text()
        except OSError as err:
            raise ValueError(f"{PAGES_FILE} could not be read from {develop} or the checkout") from err
    return read_page_lists(text)


def docs_review_problems(
    pr: dict,
    events: list[dict],
    permission: Callable[[str], str],
    pages: list[re.Pattern[str]],
    covers: Callable[[str], tuple[bool, str]],
    *,
    new_pages: list[re.Pattern[str]] | None = None,
) -> list[str]:
    """Why a pull request that changes a public page may not enter the queue; empty when it changes none or holds a
    docs review. The review is the first line of a comment from someone with write access, exactly `Docs review at
    <sha9>: pass` (or `: changes`), and its second line `Reader check:` with at least MIN_WORDS words. The newest such
    comment that speaks for the head (`covers`, the code verdict's rule: only develop merged in, or the same diff)
    decides: `changes` refuses and a malformed newest line refuses. A file added where `new_pages` match (the folders of
    the reader tabs; docs/guide when none are given) is a new page: it needs the review and a `New page reason:` line in
    the body. GitHub lists at most FILE_LIST_CAP files, so a pull request with that many may hide a page."""
    new_pages = [NEW_PAGE] if new_pages is None else new_pages
    added = [f for f in pr.get("added", []) if any(p.search(f) for p in new_pages)]
    page = next((f for f in pr["files"] if any(p.search(f) for p in pages)), None) or (added[0] if added else None)
    capped = pr["changed_files"] >= FILE_LIST_CAP
    if page is None and not capped:
        return []
    because = page or f"it changes {pr['changed_files']} files and GitHub lists at most {FILE_LIST_CAP}"
    out = []
    if added:
        said = [m.group(1).strip() for m in NEW_PAGE_REASON.finditer(pr.get("body") or "")]
        if not any(len(s.split()) >= MIN_WORDS["new page reason"] for s in said):
            more = f" and {len(added) - 1} more" if len(added) > 1 else ""
            out.append(
                f"it adds {added[0]}{more} and its body has no line `New page reason: <the pages checked and why none "
                f"fits>` of at least {MIN_WORDS['new page reason']} words"
            )
    comments = sorted((e for e in events if e["event"] == "commented"), key=lambda e: e["at"])
    writes: dict[str, bool] = {}
    elsewhere = ""
    for e in reversed(comments):
        first = first_line(e["body"])
        who = e["actor"]
        if not first.lower().startswith(DOCS_VERDICT_START):
            continue
        if who not in writes:
            writes[who] = permission(who) in WRITERS
        if not writes[who]:
            continue
        found = DOCS_VERDICT.fullmatch(first)
        if not found:
            return [*out, f"the newest docs review line is malformed ({first[:80]!r}); it reads {DOCS_SHAPE}"]
        sha, result = found.group(1), found.group(2)
        covered, why = covers(sha)
        if not covered:
            elsewhere = elsewhere or f"the newest docs review is for {sha}, not the head: {why}"
            continue
        if result == "changes":
            return [*out, f"the newest docs review on its head says changes ({who} at {e['at']})"]
        lines = e["body"].strip().splitlines()
        check = READER_CHECK.fullmatch(lines[1].strip()) if len(lines) > 1 else None
        if check is None or len(check.group(1).split()) < MIN_WORDS["reader check"]:
            words = MIN_WORDS["reader check"]
            return [*out, f"the docs review on its head has no second line {READER_LINE} of at least {words} words"]
        return out
    need = f"it changes {because}, which needs a docs review: a comment {DOCS_SHAPE}, from someone with write access"
    return [*out, need + (f"; {elsewhere}" if elsewhere else "")]


def permission_of(actor: str) -> str:
    """The actor's permission on the repository, or "" (no write access) when gh fails, hangs or is not installed."""
    try:
        done = subprocess.run(
            ["gh", "api", f"repos/{repo()}/collaborators/{actor}/permission", "--jq", ".permission"],
            capture_output=True,
            text=True,
            check=False,
            timeout=GH_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired, SystemExit):
        # SystemExit: repo() exits when gh cannot name the repository.
        return ""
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
    """One pull request's facts: the pull request (with its head sha, the pushes to its branch and the paths it
    changes), the timeline events of the `reviewed` label and the comments (each with its text, for the review
    verdict), and when its head was pushed to its branch."""
    info = json.loads(gh("api", f"repos/{repo()}/pulls/{number}"))
    raw = gh("api", "--paginate", f"repos/{repo()}/issues/{number}/timeline?per_page=100", "--jq", TIMELINE_JQ)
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
        "files": changed_files(number),
        "changed_files": info["changed_files"],
        "added": added_files(number),
        "body": info.get("body") or "",
    }
    return pr, events, pushed_at(log, info["head"]["sha"])


def review_reasons_of(number: int, develop: str) -> list[str]:
    """Why pull request `number` does not hold a valid review for the merge queue: its `reviewed` label (given after the
    last push, or carried over it) and a review verdict that clears its paths, judged against `develop`. Empty when it
    holds. The queue's run asks it for each entry, and the put-back after a red queue run asks it before it enqueues, so
    the two never disagree. A failure to read any of it is a reason."""
    try:
        pr, events, pushed = review_facts(number)
        strong = strong_paths(develop)

        def carried(label_at: str) -> tuple[bool, str]:
            reviewed = reviewed_head(pr["pushes"], label_at)
            if reviewed is None:
                return False, "no push of the branch is known from before the label"
            return kept_over(reviewed, pr["head_sha"], develop, strong)

        reasons = [] if pr["base"] == "develop" else [f"its base is {pr['base']}, not develop"]
        reasons += review_problems(pr, events, pushed, permission_of, carried)
        reasons += verdict_reasons(pr, events, develop)
        return [f"#{number}: {why}" for why in reasons]
    except (SystemExit, KeyError, ValueError, TypeError, subprocess.CalledProcessError, OSError) as err:
        return [f"#{number}: the review could not be checked ({err}); it fails closed"]


def queue_review_reasons() -> list[str]:
    """In a queue entry's run, the pull request that entry is (named by its branch, gh-readonly-queue/develop/pr-N-sha)
    must hold a valid review. Every entry of a group has its own run and the queue merges only when each is green, so
    judging only the named pull request covers the group. A failure to read any of it fails. A pull request's own run
    cannot judge this: a label starts no run, so it would stay red until a push."""
    number = queue_pr(os.environ.get("GROUP_REF", "").removeprefix("refs/heads/"))
    if number is None:
        return ["the queue branch names no pull request"]
    return review_reasons_of(number, os.environ.get("QUEUE_BASE") or "origin/develop")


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
    """The paths a pull request changes, one per line (a path may hold a space); a renamed file under its old name too,
    so moving a file out of a strong path is seen. GitHub lists at most FILE_LIST_CAP."""
    raw = gh(
        "api",
        "--paginate",
        f"repos/{repo()}/pulls/{number}/files?per_page=100",
        "--jq",
        ".[] | .filename, (.previous_filename // empty)",
    )
    return raw.splitlines()


def added_files(number: int) -> list[str]:
    """The paths a pull request adds (GitHub's `added` status), one per line: a new page needs its reason."""
    raw = gh(
        "api",
        "--paginate",
        f"repos/{repo()}/pulls/{number}/files?per_page=100",
        "--jq",
        '.[] | select(.status == "added") | .filename',
    )
    return raw.splitlines()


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


NO_TOKEN_UNSET = "the repository secrets QUEUE_APP_ID and QUEUE_APP_KEY are not set, so no queue token was made"
NO_TOKEN_MINT_FAILED = (
    "the repository secrets QUEUE_APP_ID and QUEUE_APP_KEY are set but no queue token could be made from them (a wrong"
    " key or id, or the GitHub App is no longer installed on this repository)"
)


def app_secrets_set() -> bool:
    """Whether the workflow was given both App secrets. It sets QUEUE_APP_SET from their presence, never their values.
    Set with no token means the mint failed, which a missing secret does not."""
    return os.environ.pop("QUEUE_APP_SET", "").strip().lower() == "true"


def queue_token() -> str:
    """The queue token the workflow made from the repository's GitHub App, read once and taken out of this process's
    environment, so no gh call but the merge call can inherit it. An enqueue needs a token that starts merge_group runs:
    one made with the workflow's own token starts none, and the pull request waits out the queue's timeout. A step that
    made no token gives the empty string, so an empty or blank value is no token."""
    return os.environ.pop("QUEUE_TOKEN", "").strip()


def merge_env(token: str) -> dict[str, str]:
    """This process's environment with `token` as the token gh takes (GH_TOKEN before GITHUB_TOKEN); it goes to the one
    process that enqueues, never into an argument."""
    return {**{k: v for k, v in os.environ.items() if k != "GITHUB_TOKEN"}, "GH_TOKEN": token}


def open_pause() -> int | None:
    """The number of the open issue that holds the queue (labelled PAUSE_LABEL), or None. A listing gh cannot give
    reads as no pause, so a GitHub outage never holds every pull request."""
    try:
        listing = json.loads(
            gh(
                "issue",
                "list",
                "--label",
                PAUSE_LABEL,
                "--state",
                "open",
                "--json",
                "number",
                "--limit",
                "1",
                check=False,
            )
            or "[]"
        )
    except ValueError:
        return None
    return int(listing[0]["number"]) if listing else None


def instant(text: str) -> datetime | None:
    """A timestamp as GitHub prints it (`2026-12-21T09:00:00Z`), or None when it is not one."""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def pause_closed_at() -> datetime | None:
    """When the newest closed PAUSE_LABEL issue was closed, or None when none was. Raises ValueError when gh cannot give
    the listing, which is not the same as none. The newest of the 20 most recently opened, because gh lists by when an
    issue was opened and a pause opened first may have been closed last."""
    try:
        listing = json.loads(
            gh(
                "issue",
                "list",
                "--label",
                PAUSE_LABEL,
                "--state",
                "closed",
                "--json",
                "closedAt",
                "--limit",
                "20",
                timeout=GH_TIMEOUT,
            )
            or "[]"
        )
    except (SystemExit, subprocess.TimeoutExpired) as err:
        raise ValueError(f"the closed pause issues could not be listed: {err}") from err
    closed = [instant(str(item.get("closedAt") or "")) for item in listing if isinstance(item, dict)]
    return max((t for t in closed if t), default=None)


def repeated_jobs(run: str, names: set[str], batch: set[int]) -> set[str] | None:
    """The jobs of the failed queue run `run` that also failed in the queue run before it: the newest earlier merge
    group run of ci.yml that ended green or red (a cancelled one is the queue rebuilding its group, a running one has no
    result) and started after the newest pause issue was closed, so that closing the issue starts the count again.
    One job red in two groups in a row is not one pull request's red. `batch` is the pull request of `run` and the ones
    ahead of it in its batch: their runs carry the same red once per entry, not another group's. A job named i/n is the
    same job whatever n is: n follows the seconds table (scripts/test_shard.py). None when gh cannot
    give the listing, the closed pause or the earlier run's jobs: the caller does not know whether the red repeats."""
    if not names:
        return set()
    try:
        since = pause_closed_at()
        listing = json.loads(
            gh(
                "run",
                "list",
                "--workflow",
                "ci.yml",
                "--event",
                "merge_group",
                "--status",
                "completed",
                "--limit",
                "20",
                "--json",
                "databaseId,conclusion,headBranch,startedAt",
                timeout=GH_TIMEOUT,
            )
            or "[]"
        )

        def after_the_pause(r: dict) -> bool:
            started = instant(str(r.get("startedAt") or ""))
            return since is None or (started is not None and started > since)

        before = [
            r
            for r in listing
            if int(r["databaseId"]) < int(run)
            and r.get("conclusion") in ("success", "failure", "timed_out")
            and queue_pr(r.get("headBranch", "")) not in batch
            and after_the_pause(r)
        ]
        if not before:
            return set()
        last = max(before, key=lambda r: int(r["databaseId"]))
        if last["conclusion"] == "success":
            return set()
        earlier = {re.sub(r"/\d+$", "", name) for name, _ in red_jobs(str(last["databaseId"]))}
        return {name for name in names if re.sub(r"/\d+$", "", name) in earlier}
    except (SystemExit, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None


def open_pause_issue(run: str, url: str, names: set[str]) -> int | None:
    """Opens the issue that holds the queue and returns its number (None when GitHub gave none back, or refused: the
    caller still hands the pull request to a person, so a gh error here never leaves it unsaid)."""
    jobs = ", ".join(sorted(names))
    body = (
        f"{jobs} failed in the merge queue run before this one and again in {url}, so the cause is not one pull"
        " request's. While this issue is open the queue retry puts nothing back, and"
        " `python3 scripts/pr_flow.py queue-paused` says the queue is held. Find the cause, fix it on develop or in the"
        " runner, then close this issue."
    )
    make_label = ("label", "create", PAUSE_LABEL, "--description", "The merge queue is held", "--color", "B60205")
    gh(*make_label, "--force", check=False)
    title = f"Merge queue paused: {jobs} failed in two queue groups in a row"
    try:
        made = gh("issue", "create", "--title", title, "--label", PAUSE_LABEL, "--body", body, timeout=GH_TIMEOUT)
    except (SystemExit, subprocess.TimeoutExpired) as err:
        print(f"::warning title=Queue pause not opened::{first_line(str(err))[:200]}")
        return None
    found = re.search(r"/(\d+)\s*$", made)
    return int(found.group(1)) if found else None


def cmd_queue_paused() -> int:
    number = open_pause()
    if number is None:
        print("queue: not paused")
        return 0
    print(f"queue: paused by issue #{number}; close it once the cause is fixed")
    return 1


def hand_off(
    pr: int, run: str, url: str, branch: str, why: str, *, failed: list[tuple[str, str]] | None = None
) -> None:
    """Leaves the pull request to a person: the failed jobs and the command that queues it again, with no put-back mark
    (the head was not put back, so a person's `make requeue` that fails again is still its second try), and the
    queue-failed label."""
    note = failure_comment(
        failures(run) if failed is None else failed,
        url,
        ahead_of(run, branch, pr),
        pr=pr,
        head=why,
        then="Once the red is fixed, to queue it again run",
    )
    gh("pr", "comment", str(pr), "--body", note)
    label_add(pr, "queue-failed")


def cmd_queue_failure(run: str, attempt: int, conclusion: str, *, branch: str, url: str, dry: bool) -> int:
    token = queue_token()
    app_set = app_secrets_set()
    if branch == "develop":
        step = develop_push_step(branch, attempt, conclusion)
        print(f"develop push run {run} attempt {attempt}: {conclusion}, so {step}")
        if step == "rerun" and not dry:
            gh("run", "rerun", run, "--failed")
        return 0
    pr = queue_pr(branch)
    if pr is None or conclusion not in ("failure", "timed_out"):
        print(f"queue run {run} on {branch}: {conclusion}, so nothing")
        return 0
    state = json.loads(gh("pr", "view", str(pr), "--json", "state,isDraft,headRefOid,comments"))
    if state["state"] != "OPEN":
        print(f"#{pr} is {state['state']}; nothing to do")
        return 0
    head = state["headRefOid"]
    failed = failures(run)
    paused = open_pause()
    batch = {pr, *ahead_of(run, branch, pr)}
    # None: the run before could not be read, so whether the red repeats is not known and the head is not put back.
    repeat = set() if paused else repeated_jobs(run, {name for name, _ in failed}, batch)
    infra = infrastructure_failure(failed)
    step = queue_step(
        conclusion,
        head,
        [c.get("body", "") for c in state.get("comments", [])],
        infra=infra,
        paused=bool(paused or repeat or repeat is None),
    )
    print(f"queue run {run} on {branch}: {conclusion}, so {step} #{pr} at {head[:9]}")
    if dry:
        return 0
    if step == "handoff":
        if repeat:
            paused = open_pause_issue(run, url, repeat)
            held = f"issue #{paused}" if paused else "its issue could not be opened: open one labelled queue-paused"
            why = (
                f"The merge queue run failed ({url}), and {', '.join(sorted(repeat))} also failed in the queue run"
                f" before it, so the queue is paused ({held}) and nothing is put back until it is closed."
            )
        elif repeat is None and infra:
            why = (
                f"The merge queue run failed ({url}), and the queue run before it could not be read to tell whether the"
                " red repeats, so this pull request was not put back."
            )
        elif paused:
            why = f"The merge queue run failed ({url}) while the queue is paused (#{paused}): nothing is put back."
        else:
            why = (
                f"The merge queue run failed ({url}) on a red the code carries, not the runner, so this pull request"
                " was not put back: a retry would repeat it."
            )
        hand_off(pr, run, url, branch, why, failed=failed)
        return 0
    if step == "putback":
        # Auto-merge enqueues with no review check, so a head whose label or verdict no longer holds would go back in
        # and fail `ready` alone, over and over. The gate `make queue` applies runs first; a head that fails it is a
        # person's.
        broken = review_reasons_of(pr, os.environ.get("QUEUE_BASE") or "origin/develop")
        if broken:
            hand_off(
                pr,
                run,
                url,
                branch,
                f"The merge queue run failed ({url}). This pull request was not put back in the queue: its review does"
                f" not hold ({'; '.join(broken)[:600]}).",
                failed=failed,
            )
            return 0
        if not token:
            no_token = NO_TOKEN_MINT_FAILED if app_set else NO_TOKEN_UNSET
            hand_off(
                pr,
                run,
                url,
                branch,
                f"The merge queue run failed ({url}). This pull request was not put back in the queue: {no_token}, and"
                " an enqueue made with the workflow's own token starts no run, so it would wait out the queue timeout.",
            )
            if app_set:
                print(f"::error title=No queue token::{no_token}")
                return 1
            print(f"::warning title=No queue token::{no_token}, so a red head is handed to a person, not queued")
            return 0
        try:
            gh("pr", "merge", str(pr), "--auto", "--merge", env=merge_env(token))
        except SystemExit as refused:
            # An expired or revoked token fails here, after the failure: the pull request must not claim it is queued.
            reason = str(refused.code).replace(token, "***").splitlines()[0][:200]
            print(f"::error title=Queue token refused::{reason}")
            hand_off(
                pr,
                run,
                url,
                branch,
                f"The merge queue run failed ({url}), and GitHub refused the queue token when it tried to put this pull"
                f" request back ({reason}), so it is out of the queue. Whoever owns the GitHub App needs to check its"
                " installation and permissions.",
            )
            return 1
        note = f"The merge queue run failed ({url}); this head goes back in the queue once, on a fresh batch."
        gh("pr", "comment", str(pr), "--body", f"{note}\n\n{put_back_mark(head)}")
    elif step == "drop":
        gh("pr", "comment", str(pr), "--body", failure_comment(failed, url, ahead_of(run, branch, pr), pr=pr))
        label_add(pr, "queue-failed")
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
    head = "a" * 40
    strong = read_levels("# a comment\n\nstrong ^secure/\n")

    def say(body: str, at: str = "10:05", who: str = "rev") -> dict:
        return {"event": "commented", "actor": who, "at": f"2026-12-10T{at}:00Z", "body": body}

    def pass_at(level: str, at: str = "10:05", who: str = "rev") -> dict:
        return say(f"Code review at {head[:9]}, level {level}: pass", at, who)

    def refused(events: list[dict], files: tuple[str, ...] = ("app.py",), cap: int = 1) -> bool:
        pr = {"files": list(files), "changed_files": cap}
        who_writes = {"rev": "write", "dev": "write", "stranger": "read"}

        def covers(sha: str) -> tuple[bool, str]:
            return head.startswith(sha), ""

        return bool(verdict_problems(pr, events, lambda who: who_writes.get(who, ""), strong, covers))

    def damaged(text: str) -> bool:
        try:
            read_levels(text)
        except ValueError:
            return True
        return False

    cases = [
        ("a standard pass clears a standard path", refused([pass_at("standard")]), False),
        ("a strong pass clears a standard path", refused([pass_at("strong")]), False),
        ("a strong pass clears a strong path", refused([pass_at("strong")], files=("secure/k.py",)), False),
        ("a standard pass does not clear a strong path", refused([pass_at("standard")], files=("secure/k.py",)), True),
        (
            "a changes line newer than a pass refuses",
            refused([pass_at("strong", "10:05"), say(f"Code review at {head[:9]}, level strong: changes", "10:20")]),
            True,
        ),
        (
            "a pass newer than a changes line clears",
            refused([say(f"Code review at {head[:9]}, level strong: changes", "10:05"), pass_at("standard", "10:20")]),
            False,
        ),
        ("no verdict refuses", refused([say("looks fine to me")]), True),
        ("a line with a typo refuses", refused([say(f"Code review at {head[:9]}, level strong: passs")]), True),
        (
            "a pass in capitals with a full stop clears",
            refused([say(f"CODE REVIEW AT {head[:9].upper()}: PASS.")]),
            False,
        ),
        ("an unknown level refuses", refused([say(f"Code review at {head[:9]}, level medium: pass")]), True),
        (
            "a verdict below the first line is not read",
            refused([say(f"Thanks.\nCode review at {head[:9]}: pass")]),
            True,
        ),
        ("a pass with no level clears a standard path", refused([say(f"Code review at {head[:9]}: pass")]), False),
        (
            "a pass with no level does not clear a strong path",
            refused([say(f"Code review at {head[:9]}: pass")], files=("secure/k.py",)),
            True,
        ),
        (
            "a verdict for another commit does not speak for the head",
            refused([say("Code review at bbbbbbb, level strong: pass")]),
            True,
        ),
        ("a pass from someone without write access does not count", refused([pass_at("strong", who="stranger")]), True),
        (
            "an approving GitHub review of the head is a standard pass",
            refused([{**say("", "10:05"), "event": "reviewed", "state": "approved", "commit": head}]),
            False,
        ),
        (
            "a GitHub review that requests changes, newer than a pass, refuses",
            refused(
                [
                    pass_at("strong", "10:05"),
                    {**say("", "10:20"), "event": "reviewed", "state": "changes_requested", "commit": head},
                ]
            ),
            True,
        ),
        (
            "a delta line reads: the added commits, and the pass they build on",
            [
                VERDICT_LINE.match(f"Code review at {head[:9]}, level standard, since b2b2b2b: pass").group(i)
                for i in (3, 4)
            ],
            ["b2b2b2b", "pass"],
        ),
        (
            "one strong path among others needs strong",
            refused([pass_at("standard")], files=("a.py", "secure/b.py")),
            True,
        ),
        ("a list cut short at the cap needs strong", refused([pass_at("standard")], cap=FILE_LIST_CAP), True),
        ("an empty list of strong paths is refused", damaged("# nothing\n"), True),
        ("a line that is not `strong <regex>` is refused", damaged("weak ^x/\n"), True),
        ("a regex that does not compile is refused", damaged("strong (\n"), True),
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
        ("a cancelled queue run is the queue regrouping, not a failure", queue_step("cancelled", "a1", []), "nothing"),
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
        ("a first queue failure puts the head back", queue_step("failure", "a1", []), "putback"),
        ("a second failure of that head drops it", queue_step("failure", "a1", [put_back_mark("a1")]), "drop"),
        ("a new head is put back again", queue_step("timed_out", "b2", [put_back_mark("a1")]), "putback"),
        ("a red the code carries is handed to a person", queue_step("failure", "a1", [], infra=False), "handoff"),
        ("a paused queue puts nothing back", queue_step("failure", "a1", [], paused=True), "handoff"),
        (
            "a runner shutdown is an infrastructure red",
            infrastructure_failure([("checks", "The runner has received a shutdown signal.")]),
            True,
        ),
        (
            "one red job from the code makes the run no infrastructure red",
            infrastructure_failure(
                [("a", "The runner has received a shutdown signal."), ("b", "FAILED t.py::x - boom")]
            ),
            False,
        ),
        ("a run with no readable failed job is no infrastructure red", infrastructure_failure([]), False),
        (
            "a test that sees a 5xx is no infrastructure red",
            infrastructure_failure([("checks", "FAILED t.py::test_x - AssertionError: expected 201, got status 500")]),
            False,
        ),
        (
            "a job timeout is no infrastructure red",
            infrastructure_failure([("checks", "The job has exceeded the maximum execution time of 60m0s")]),
            False,
        ),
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
            "- `checks`: boom" in failure_comment([("checks", "boom")], "u", []),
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
    commands = ["verify", "failures", "ready", "queue-failure", "queue-paused", "overlap"]
    ap.add_argument("command", nargs="?", choices=commands)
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
    if a.command == "queue-paused":
        return cmd_queue_paused()
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
