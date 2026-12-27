#!/usr/bin/env python3
"""Pull request and merge queue status for release, QA and builder sessions (make/pr.mk).

Read-only except `queue`, `relabel` and `review-gate` (which may give the `reviewed` label again); each call checks once
and never waits. Every
subcommand shares one GraphQL query shape (PR_FIELDS), so one call reads the PRs it needs in one round trip.
Needs `gh` signed in with read access to the repository; `PR_REPO` overrides the default repository.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from urllib.parse import quote

REPO = os.environ.get("PR_REPO", "chanl-ai/ops-ai")
OWNER, NAME = REPO.split("/")
ROOT = Path(__file__).resolve().parent.parent
PR_FIELDS = (
    "number state isDraft id headRefOid headRefName changedFiles mergedAt updatedAt "
    "mergeCommit{oid} labels(first:30){nodes{name}} mergeQueueEntry{position state}"
)
RED = ("failure", "timed_out", "cancelled", "action_required")
ERROR_LINE = re.compile(r"sqlalchemy\.exc\.|Error: |AssertionError|error TS| FAILED |FAIL|Traceback|##\[error\]")


def number(text: str) -> int:
    if not re.fullmatch(r"#?\d+", text):
        sys.exit(f"pr_status: {text!r} is not a PR number")
    return int(text.lstrip("#"))


def hexsha(text: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", text):
        sys.exit(f"pr_status: {text!r} is not a commit sha (7 to 40 hex digits)")
    return text.lower()


def run(*cmd: str, check: bool = True) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, check=False)
    if check and p.returncode:
        sys.exit(f"pr_status: {' '.join(cmd[:4])} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p.stdout


def api(path: str) -> dict:
    return json.loads(run("gh", "api", path))


def graphql(body: str) -> dict:
    query = f'{{repository(owner:"{OWNER}",name:"{NAME}"){{{body}}}}}'
    return json.loads(run("gh", "api", "graphql", "-f", f"query={query}"))["data"]["repository"]


def prs(numbers: list[int]) -> dict[int, dict]:
    data = graphql(" ".join(f"p{n}:pullRequest(number:{n}){{{PR_FIELDS}}}" for n in numbers))
    return {n: data[f"p{n}"] for n in numbers}


def labels(pr: dict) -> list[str]:
    return [x["name"] for x in pr["labels"]["nodes"]]


def check_runs(sha: str) -> list[dict]:
    return api(f"repos/{REPO}/commits/{sha}/check-runs?filter=all&per_page=100")["check_runs"]


def ci_ok(sha: str) -> str:
    """The ci-ok state of a head (pr_flow.ci_ok, the reader the box gate shares); `unreadable` when gh cannot say."""
    with merge_queue_gate() as gate:
        return gate.ci_ok(sha, REPO) or "unreadable"


def behind(sha: str) -> int:
    return api(f"repos/{REPO}/compare/develop...{sha}")["behind_by"]


def state_line(n: int, pr: dict) -> str:
    sha = pr["headRefOid"]
    kind = "merged" if pr["mergedAt"] else pr["state"].lower()
    q = pr["mergeQueueEntry"]
    qtext = f"pos {q['position']} {q['state']}" if q else "-"
    return (
        f"#{n} {kind} {'draft' if pr['isDraft'] else 'ready'} head {sha[:9]} ci-ok={ci_ok(sha)} "
        f"labels={','.join(labels(pr)) or '-'} queue={qtext} "
        f"behind={behind(sha)} files={pr['changedFiles']}"
    )


def age(iso: str) -> str:
    secs = (dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds()
    return f"{int(secs // 3600)}h{int(secs % 3600 // 60):02d}m ago"


def first_error(job_url: str) -> str:
    m = re.search(r"/job/(\d+)", job_url or "")
    if not m:
        return ""
    log = run("gh", "api", f"repos/{REPO}/actions/jobs/{m.group(1)}/logs", check=False)
    for line in log.splitlines():
        text = re.sub(r"^\S+Z ", "", line)
        if ERROR_LINE.search(text) and "grep " not in text and "echo " not in text:
            return text.strip()[:200]
    return ""


def cmd_state(args: list[str]) -> None:
    nums = [number(x) for a in args for x in a.split()]
    if not nums:
        sys.exit('pr-state: set N to one or more PR numbers, e.g. N="324 325"')
    for n, pr in prs(nums).items():
        print(state_line(n, pr))


def usecase_failures(run_id: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        run("gh", "run", "download", run_id, "-R", REPO, "-p", "usecase-logs-*", "-D", tmp, check=False)
        files = sorted(Path(tmp).rglob("usecases.json"))  # one per shard of the job
        if not files:
            print("  no usecase-logs artifact (expired or no use case ran)")
            return
        rows = []
        for f in files:
            data = json.loads(f.read_text())
            rows += data if isinstance(data, list) else data.get("results", data.get("rows", []))
        failed = [r for r in rows if r.get("status") not in ("passed", "skipped", "quarantined")]
        for r in failed:
            logs = list(Path(tmp).rglob(Path(r.get("log") or "x").name)) if r.get("log") else []
            text = logs[0].read_text(errors="replace").splitlines() if logs else []
            line = next((ln.strip() for ln in text if "FAIL" in ln), "")
            print(f"  FAIL {r['id']}: {line[:200] or 'no FAIL line in log'}")
        if not failed:
            print("  no failing use case in the artifact")


def cmd_gate(args: list[str]) -> None:
    if len(args) != 1:
        sys.exit("pr-gate: set PR=<number>")
    n = number(args[0])
    pr = prs([n])[n]
    print(state_line(n, pr))
    commits = api(f"repos/{REPO}/pulls/{n}/commits?per_page=100")
    merges = [c for c in commits if len(c["parents"]) > 1 and "develop" in c["commit"]["message"].splitlines()[0]]
    if merges:
        print(f"last develop merge: {merges[-1]['sha'][:9]} {age(merges[-1]['commit']['committer']['date'])}")
    else:
        print("last develop merge: none on the branch")
    for c in check_runs(pr["headRefOid"]):
        if c["name"] == "ci-ok" or c["name"].startswith("usecases"):
            rid = (re.search(r"/runs/(\d+)", c["details_url"] or "") or [None, "?"])[1]
            print(f"{c['name']}: {c['conclusion'] or c['status']} run {rid}")
            if c["name"].startswith("usecases") and c["conclusion"] == "failure":
                usecase_failures(rid)


def cmd_queue_why(args: list[str]) -> None:
    if len(args) != 1:
        sys.exit("queue-why: set PR=<number>")
    n = number(args[0])
    nodes = graphql(
        f"pullRequest(number:{n}){{mergeQueueEntry{{position state}} "
        "timelineItems(last:5,itemTypes:[REMOVED_FROM_MERGE_QUEUE_EVENT])"
        "{nodes{... on RemovedFromMergeQueueEvent{reason createdAt beforeCommit{oid}}}}}"
    )["pullRequest"]
    if nodes["mergeQueueEntry"]:
        e = nodes["mergeQueueEntry"]
        print(f"#{n} is in the queue now: pos {e['position']} {e['state']}")
    ev = nodes["timelineItems"]["nodes"]
    if not ev:
        print(f"#{n}: never removed from the merge queue")
        return
    for e in ev:
        sha = (e.get("beforeCommit") or {}).get("oid", "")
        print(f"#{n} removed {e['createdAt']} reason: {e['reason']} queue commit: {sha[:9] or 'unknown'}")
        if not sha or e["reason"] == "MERGED":
            continue
        bad = [c for c in check_runs(sha) if c["conclusion"] in RED]
        for c in bad:
            print(f"  {c['conclusion']} {c['name']}: {first_error(c['details_url']) or 'no error line found'}")
        if not bad:
            print("  no failed check run on the queue commit")


def cmd_queue(args: list[str]) -> None:
    if len(args) != 2 or not args[1]:
        sys.exit("queue: set PR=<number> SHA=<head sha you reviewed>")
    n, sha = number(args[0]), hexsha(args[1])
    pr = prs([n])[n]
    why, stale = None, False
    if pr["state"] != "OPEN":
        why = f"PR is {'merged' if pr['mergedAt'] else pr['state'].lower()}"
    elif pr["isDraft"]:
        why = "PR is a draft"
    elif len(sha) < 7 or not pr["headRefOid"].startswith(sha):
        why = f"head is {pr['headRefOid'][:9]}, not {sha}"
    elif "hold" in labels(pr):
        why = "hold label is set"
    elif (ok := ci_ok(pr["headRefOid"])) != "success":
        why = f"ci-ok on {sha[:9]} is {ok}"
    else:
        # The label's age is judged before the verdict, so a refusal for both says what the queue's ready job would say.
        stale, why = stale_label(n, pr)
        why = why or review_verdict(n)
    if why:
        sys.exit(f"queue: refused #{n}: {why}")
    full = pr["headRefOid"]
    if stale:
        lifted = remove_label(n, "reviewed")
        give_label(n)
        print(f"queue: #{n} reviewed was older than the head; {lifted}, then given again")
    # expectedHeadOid makes GitHub refuse the enqueue if the head moved after the guards.
    mutation = (
        f'mutation{{enqueuePullRequest(input:{{pullRequestId:"{pr["id"]}",expectedHeadOid:"{full}"}})'
        "{mergeQueueEntry{position state}}}"
    )
    out = json.loads(run("gh", "api", "graphql", "-f", f"query={mutation}"))
    give_label(n)
    entry = out["data"]["enqueuePullRequest"]["mergeQueueEntry"]
    print(f"queue: #{n} enqueued at {full[:9]} and labelled reviewed: pos {entry['position']} {entry['state']}")


def cmd_review_gate(args: list[str]) -> None:
    """The review checks `make queue` makes, for a caller that enqueues another way (`make requeue` enables auto-merge,
    which asks no review question): exits with the refusal when the head's review verdict or `reviewed` label does not
    hold, and gives a label older than the head again when a verdict names the head. Enqueues nothing."""
    if len(args) != 1:
        sys.exit("review-gate: set PR=<number>")
    n = number(args[0])
    pr = prs([n])[n]
    why = None
    if pr["state"] != "OPEN":
        why = f"PR is {'merged' if pr['mergedAt'] else pr['state'].lower()}"
    elif "hold" in labels(pr):
        why = "hold label is set"
    elif verdict := review_verdict(n):
        why = verdict
    if why:
        sys.exit(f"review-gate: refused #{n}: {why}")
    stale, why = stale_label(n, pr)
    if why:
        sys.exit(f"review-gate: refused #{n}: {why}")
    if stale:
        lifted = remove_label(n, "reviewed")
        give_label(n)
        print(f"review-gate: #{n} reviewed was older than the head; {lifted}, then given again")
    print(f"review-gate: #{n} review holds at {pr['headRefOid'][:9]}")


def give_label(n: int) -> None:
    """Add `reviewed`. A label that is already on makes no new `labeled` event, so this cannot refresh a stale one."""
    run("gh", "api", "-X", "POST", f"repos/{REPO}/issues/{n}/labels", "-f", "labels[]=reviewed")


def remove_label(n: int, name: str) -> str:
    """Remove a label through the REST issues API; only gh's `(HTTP 404)` means it was already gone."""
    r = subprocess.run(
        ["gh", "api", "-X", "DELETE", f"repos/{REPO}/issues/{n}/labels/{quote(name)}"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    if r.returncode == 0:
        return f"removed {name}"
    if "(HTTP 404)" in r.stderr:
        return f"{name} was already gone (404)"
    sys.exit(f"relabel: could not remove {name} from #{n}: {(r.stderr or r.stdout).strip()[:200]}")


@contextlib.contextmanager
def merge_queue_gate() -> Iterator[ModuleType]:
    """The gate the merge queue applies (pr_flow), which reads the repository from GITHUB_REPOSITORY; PR_REPO is this
    script's own override of it. `make queue` and `make relabel` judge with it, so they agree with the queue."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import pr_flow  # noqa: PLC0415 - beside this file; imported here so the script loads without it on the path

    prior = os.environ.get("GITHUB_REPOSITORY")
    os.environ["GITHUB_REPOSITORY"] = REPO
    try:
        yield pr_flow
    finally:
        if prior is None:
            del os.environ["GITHUB_REPOSITORY"]
        else:
            os.environ["GITHUB_REPOSITORY"] = prior


def review_carried(pr: dict, label_at: str) -> tuple[bool, str]:
    """Whether the review given at `label_at` still covers the pull request's head, decided by the gate the merge queue
    applies (pr_flow.kept_over: develop merged in, or the same diff in the reviewed paths). Anything unreadable says
    no."""
    try:
        with merge_queue_gate() as gate:
            reviewed = gate.reviewed_head(gate.pushes(pr["headRefName"]), label_at)
            if reviewed is None:
                return False, "no push of the branch is known from before the label"
            subprocess.run(["git", "fetch", "--quiet", "origin", "develop"], capture_output=True, cwd=ROOT, check=False)
            strong = gate.strong_paths("origin/develop", cwd=str(ROOT))
            return gate.kept_over(reviewed, pr["headRefOid"], "origin/develop", strong, cwd=str(ROOT))
    except (SystemExit, ValueError, KeyError, OSError) as err:
        return False, f"the review could not be compared ({err})"


def review_verdict(n: int) -> str:
    """Why the review verdicts on pull request `n` would not clear it for the merge queue, from the gate the queue
    applies (pr_flow.verdict_reasons); empty when they clear it. Anything unreadable says no."""
    try:
        with merge_queue_gate() as gate:
            pr, events, _pushed = gate.review_facts(n)
            subprocess.run(["git", "fetch", "--quiet", "origin", "develop"], capture_output=True, cwd=ROOT, check=False)
            return "; ".join(gate.verdict_reasons(pr, events, "origin/develop", cwd=str(ROOT)))
    except (SystemExit, ValueError, KeyError, TypeError, OSError) as err:
        return f"the review verdict could not be read ({err})"


STALE_LABEL_FIX = (
    "a person re-adds `reviewed` after the last push, once a review passes at the head "
    "(make queue does this itself when a pass names the head)"
)


def stale_label(n: int, pr: dict) -> tuple[bool, str]:
    """(whether the queue would drop pull request `n` for a `reviewed` label older than its head, why the label may not
    be given again). The age rule is the queue's own (pr_flow.review_problems, which lets a label stand across a push
    that only merged develop in), and a refusal repeats its words. A label is given again only on a verdict line that
    names the head itself: the queue's verdict rule also stretches an earlier commit's pass over a develop merge, but
    the label, given before that commit was reviewed, is not stretched with it. Anything unreadable refuses."""
    try:
        with merge_queue_gate() as gate:
            facts, events, pushed = gate.review_facts(n)
            who = functools.cache(gate.permission_of)

            def carried(label_at: str) -> tuple[bool, str]:
                return review_carried(pr, label_at)

            # With the head's push time blanked no label is too old, so the reasons left are all the others.
            others = gate.review_problems(facts, events, "", who, carried)
            aged = [why for why in gate.review_problems(facts, events, pushed, who, carried) if why not in others]
            if not aged:
                return False, ""

            def names_head(sha: str) -> tuple[bool, str]:
                return facts["head_sha"].startswith(sha), f"{sha} is not the head"

            problems = gate.verdict_reasons(facts, events, "origin/develop", cwd=str(ROOT), covers=names_head)
            if problems:
                said = "; ".join([*aged, f"no review verdict names the head {facts['head_sha'][:9]}", *problems])
                return True, f"{said}. Fix: {STALE_LABEL_FIX}"
            return True, ""
    except (SystemExit, ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as err:
        return True, f"the reviewed label could not be checked against the head ({err})"


def cmd_relabel(args: list[str]) -> None:
    if len(args) != 1:
        sys.exit("relabel: set PR=<number>")
    n = number(args[0])
    d = graphql(
        f"pullRequest(number:{n}){{{PR_FIELDS} commits(last:1){{nodes{{commit{{committedDate}}}}}} "
        "timelineItems(last:50,itemTypes:[LABELED_EVENT]){nodes{... on LabeledEvent{createdAt label{name}}}}}"
    )["pullRequest"]
    if d["state"] != "OPEN":
        kind = "merged" if d["mergedAt"] else d["state"].lower()
        sys.exit(f"relabel: refused #{n}: PR is {kind}; head {d['headRefOid'][:9]}")
    head = d["headRefOid"][:9]
    if "reviewed" not in labels(d):
        print(f"relabel: #{n} has no reviewed label; head {head}")
        return
    labelled = [e["createdAt"] for e in d["timelineItems"]["nodes"] if e["label"]["name"] == "reviewed"]
    pushed = d["commits"]["nodes"][0]["commit"]["committedDate"]
    if labelled and pushed > labelled[-1]:
        kept, why = review_carried(d, labelled[-1])
        if kept:
            print(f"relabel: #{n} head moved after the label but only develop was merged in; label kept; head {head}")
            return
        did = remove_label(n, "reviewed")
        print(f"relabel: #{n} head moved after the label ({pushed} > {labelled[-1]}); {why}; {did}; head {head}")
    else:
        print(f"relabel: #{n} reviewed label is current; head {head}")


def cmd_same_patch(args: list[str]) -> None:
    if len(args) != 2 or not all(args):
        sys.exit("same-patch: set A=<commit> B=<commit>")
    ids = []
    for ref in args:
        if ref.startswith("-"):
            sys.exit(f"same-patch: {ref!r} is not a commit")
        show = subprocess.run(["git", "show", ref], capture_output=True, text=True, cwd=ROOT, check=False)
        pid = subprocess.run(
            ["git", "patch-id", "--stable"], input=show.stdout, capture_output=True, text=True, cwd=ROOT, check=False
        ).stdout.split()
        if show.returncode or not pid:
            sys.exit(f"same-patch: cannot read a patch from {ref}")
        ids.append(pid[0])
    print(f"{'same' if ids[0] == ids[1] else 'different'} ({ids[0][:12]} {ids[1][:12]})")


def cmd_prs_since(args: list[str]) -> None:
    if len(args) != 1 or not args[0]:
        sys.exit("prs-since: set TIME=2026-11-28T12:00 (UTC)")
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z?", args[0]):
        sys.exit("prs-since: TIME must look like 2026-11-28T12:00")
    t = args[0] if args[0].endswith("Z") else (args[0] + ":00Z" if len(args[0]) == 16 else args[0] + "Z")
    rows = json.loads(
        run(
            "gh",
            "pr",
            "list",
            "-R",
            REPO,
            "--state",
            "all",
            "--search",
            f"updated:>={t}",
            "-L",
            "100",
            "--json",
            "number,state,mergedAt,isDraft,labels,headRefOid,title",
        )
    )
    for r in sorted(rows, key=lambda r: r["number"]):
        kind = "merged" if r["mergedAt"] else r["state"].lower()
        tags = ",".join(x["name"] for x in r["labels"]) or "-"
        print(f"#{r['number']} {kind} labels={tags} ci-ok={ci_ok(r['headRefOid'])} {r['title'][:60]}")
    if not rows:
        print(f"no PR updated since {t}")


def staging_sha(cmd: str) -> str:
    """The commit staging runs: the tag of the image fly reports for STG_APP."""
    img = run("bash", "-c", f'. {ROOT}/deploy/fly/stg_env.sh && fly image show -a "$STG_APP" --json')
    info = json.loads(img)
    info = info[0] if isinstance(info, list) else info
    stg = info.get("Tag") or info.get("tag") or ""
    if not re.fullmatch(r"[0-9a-f]{7,40}", stg):
        sys.exit(f"{cmd}: staging image tag {stg!r} is not a commit sha")
    return stg


def cmd_stg_sha(args: list[str]) -> None:
    """Staging's deployed commit on one line; the pm hub reads it from here and keeps no copy of the read."""
    if args:
        sys.exit("stg-sha: takes no arguments")
    print(staging_sha("stg-sha"))


def cmd_stg_has(args: list[str]) -> None:
    if len(args) != 1:
        sys.exit("stg-has: set PR=<number>")
    n = number(args[0])
    pr = prs([n])[n]
    merge = (pr["mergeCommit"] or {}).get("oid")
    if not merge:
        sys.exit(f"stg-has: #{n} is not merged ({pr['state'].lower()}); no merge commit")
    stg = staging_sha("stg-has")
    run("git", "fetch", "-q", "origin", "develop", check=False)
    inc = subprocess.run(["git", "merge-base", "--is-ancestor", merge, stg], cwd=ROOT, check=False)
    if inc.returncode not in (0, 1):
        sys.exit(f"stg-has: staging sha {stg[:9]} or merge {merge[:9]} is not in this clone")
    print(f"#{n} merge {merge[:9]} {'IS' if inc.returncode == 0 else 'is NOT'} on staging (staging {stg[:9]})")


COMMANDS = {
    "state": cmd_state,
    "gate": cmd_gate,
    "queue-why": cmd_queue_why,
    "queue": cmd_queue,
    "review-gate": cmd_review_gate,
    "relabel": cmd_relabel,
    "same-patch": cmd_same_patch,
    "prs-since": cmd_prs_since,
    "stg-has": cmd_stg_has,
    "stg-sha": cmd_stg_sha,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(f"usage: pr_status.py {{{'|'.join(COMMANDS)}}} args")
    COMMANDS[sys.argv[1]](sys.argv[2:])
