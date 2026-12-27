#!/usr/bin/env python3
"""The release commands behind `make release-start`, `hotfix-start`, `release-rc` and the finish workflow
(docs/deploy/release.md). V=X.Y.Z names the version; DRY=1 (the default) prints what would happen and changes nothing.
There is no release branch: a candidate is a tag vX.Y.Z-rc.N on a develop commit, and rc/X.Y.Z points at it.

  start          a pull request into develop from chore/release-X-Y-Z: one commit on origin/develop's tip that sets
                 deploy/release/version and both SDK versions and folds the changelog fragments into
                 changelog/releases/X.Y.Z.json. Refuses while an rc or hotfix branch exists, when vX.Y.Z exists or is
                 not above the newest tag, when develop's tip has no green ci.yml run, or when that pull request is open
  hotfix-start   hotfix/<NAME> from the newest vX.Y.Z tag (NAME=<what the fix changes>) with the version commit and a
                 pull request into main titled `hotfix: X.Y.Z`; the fix merges into develop the same day
  rc             tags AT (default origin/develop's tip; it must be on develop and its version file must say X.Y.Z)
                 vX.Y.Z-rc.N, reusing an rc tag of X.Y.Z already on that commit, starts deploy-staging.yml for the tag,
                 moves rc/X.Y.Z to it (fast-forward only) and opens the pull request rc/X.Y.Z into main, or updates the
                 open one. An rc tag publishes nothing
                 Refuses first, naming each step, while a step of the staging walk (WALK_LIST) in a journey the
                 release touches has no use case whose
                 Deployed cell is `safe`
  rc-head        exits 1 unless SHA, the head of the pull request from BRANCH (rc/X.Y.Z), is the commit of a
                 vX.Y.Z-rc.N tag and on origin/develop (release-gate)
  finish         what release-finish.yml does after the pull request merged: prints the tag to make for BRANCH at SHA
                 (version from deploy/release/version there), refusing when the file and the branch name disagree
  latest         prints the newest vX.Y.Z tag reachable from origin/main (release candidates are not releases): the
                 release the upgrade proof starts from (ci.yml, job release-proof)
  proof          reads the jobs of a push run (the Actions API's jobs list) on stdin and exits 1 unless its
                 `release-proof` job and its staging deploy (`staging / ...`) succeeded; a skipped or
                 missing one fails too (release-gate)
  check-version  exits 1 when BRANCH (default: the checked-out branch) is rc/X.Y.Z and HEAD's
                 deploy/release/version is not X.Y.Z, or a release or hotfix version is not above the newest
                 vX.Y.Z tag (ci.yml, job release-proof)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import check_usecases
from ci_clock import was_full  # pyright: ignore[reportMissingImports]

VERSION_FILE = "deploy/release/version"
SDK_PY = "sdk/python/pyproject.toml"
SDK_PY_INIT = "sdk/python/src/ops_ai/__init__.py"
SDK_TS = "sdk/typescript/package.json"
UV_LOCK = "uv.lock"
SEMVER = re.compile(r"\d+\.\d+\.\d+")
RC_BRANCH = re.compile(r"rc/(\d+\.\d+\.\d+)")


class Refusal(Exception):
    pass


def run(*cmd: str, stdin: str | None = None, env: dict[str, str] | None = None, cwd: str | Path | None = None) -> str:
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, input=stdin, env=env, cwd=cwd)
    if done.returncode != 0:
        raise Refusal(f"{' '.join(cmd[:3])} failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def gh_json(*args: str) -> Any:
    return json.loads(run("gh", *args))


def version() -> str:
    v = os.environ.get("V", "")
    if not SEMVER.fullmatch(v):
        raise Refusal("set V to the version, for example V=1.2.0")
    return v


def key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def release_tags(tags: list[str]) -> list[str]:
    """The released versions among the tag names, lowest first (release candidates are not released versions)."""
    return sorted((t[1:] for t in tags if re.fullmatch(r"v\d+\.\d+\.\d+", t)), key=key)


def next_rc(tags: list[str], v: str) -> str:
    held = [int(m.group(1)) for t in tags if (m := re.fullmatch(rf"v{re.escape(v)}-rc\.(\d+)", t))]
    return f"v{v}-rc.{max(held, default=0) + 1}"


def start_refusals(v: str, branches: list[str], tags: list[str], tip: str) -> list[str]:
    """Why a release of v cannot start; `tip` is the ci.yml state of the commit it starts from ('success' or why)"""
    out = [f"{b} exists; finish or delete it first" for b in branches]
    released = release_tags(tags)
    if f"v{v}" in tags:
        out.append(f"v{v} exists")
    elif released and key(v) <= key(released[-1]):
        out.append(f"{v} is not above the newest release v{released[-1]}")
    if tip != "success":
        out.append(f"the commit it starts from has no green ci.yml run ({tip})")
    return out


def finish_tag(branch: str, have: str, tags: list[str], existing: bool = False) -> str:
    """The tag a merged rc or hotfix branch gets, from the version file on main at its merge commit. With
    `existing` the tag is already on that commit (a rerun): it is checked the same way and kept."""
    if existing:
        tags = [t for t in tags if t != f"v{have}"]
    if not SEMVER.fullmatch(have):
        raise Refusal(f"{VERSION_FILE} on main says '{have}', not X.Y.Z")
    named = RC_BRANCH.fullmatch(branch)
    if named and named.group(1) != have:
        raise Refusal(f"{branch} merged, but {VERSION_FILE} on main says {have}, not {named.group(1)}")
    if not named and not branch.startswith("hotfix/"):
        raise Refusal(f"{branch} is not a release candidate or hotfix branch")
    if f"v{have}" in tags:
        raise Refusal(f"v{have} exists already")
    low = floor_problem(have, tags)
    if low:
        raise Refusal(low)
    return f"v{have}"


def floor_problem(have: str, tags: list[str]) -> str | None:
    """Why a release or hotfix version is no newer than the newest released tag, or None."""
    released = release_tags(tags)
    if released and key(have) <= key(released[-1]):
        return f"{have} is not above the newest release v{released[-1]}"
    return None


def sdk_edits(read: Callable[[str], str | None], v: str) -> dict[str, str]:
    """The files that carry an SDK version, with v put in; `read(path)` gives a file's text at the base commit."""
    subs = {
        SDK_PY: (r'^version = "[^"]*"', f'version = "{v}"'),
        SDK_PY_INIT: (r'^__version__ = "[^"]*"', f'__version__ = "{v}"'),
        SDK_TS: (r'^(\s*)"version": "[^"]*"', rf'\1"version": "{v}"'),
    }
    out: dict[str, str] = {}
    for path, (pattern, repl) in subs.items():
        text = read(path)
        if text is None:
            continue
        new, n = re.subn(pattern, repl, text, count=1, flags=re.M)
        if n:
            out[path] = new
    lock = read(UV_LOCK)
    if lock is not None:
        new = re.sub(r'(\[\[package\]\]\nname = "ops-ai"\nversion = )"[^"]*"', rf'\1"{v}"', lock, count=1)
        if new != lock:
            out[UV_LOCK] = new
    return out


def latest_release(tags: list[str], on_main: Callable[[str], bool]) -> str | None:
    """The newest vX.Y.Z among the tags `on_main` accepts; a tag made off main (a develop commit) does not count."""
    for v in reversed(release_tags(tags)):
        if on_main(f"v{v}"):
            return f"v{v}"
    return None


def proof_problem(jobs: list[dict[str, Any]]) -> str | None:
    """Why the push run of an rc or hotfix branch is no proof, or None when its `release-proof` job and its staging
    deploy (jobs named `staging / ...`: the called workflow's, or release-gate's relabelled dispatch) all succeeded."""
    for label, found in (
        ("release-proof", [j for j in jobs if j.get("name") == "release-proof"]),
        ("the staging deploy", [j for j in jobs if str(j.get("name", "")).startswith("staging /")]),
    ):
        if not found:
            return f"the push run has no {label} job"
        bad = [
            j.get("conclusion") or j.get("status")
            for j in found
            if (j.get("conclusion") or j.get("status")) != "success"
        ]
        if bad:
            return f"{label} of the push run is {bad[0]}, not success"
    return None


def rc_head_problem(branch: str, sha: str, tag_commits: dict[str, str], on_develop: bool) -> str | None:
    """Why the pull request from rc/X.Y.Z, whose head is sha, does not carry a release candidate: its head must be the
    commit of a vX.Y.Z-rc.N tag (tag_commits maps tag names to commits) and on develop (on_develop), since nothing
    merges main back. None for a hotfix branch, which has no tag."""
    named = RC_BRANCH.fullmatch(branch)
    if not named:
        return None if branch.startswith("hotfix/") else f"{branch} is not an rc/X.Y.Z or hotfix branch"
    v = named.group(1)
    held = sorted(t for t, c in tag_commits.items() if c == sha and re.fullmatch(rf"v{re.escape(v)}-rc\.\d+", t))
    if not held:
        return f"{branch} is at {sha[:8]}, which no v{v}-rc.N tag names; run make release-rc V={v} to move it"
    if not on_develop:
        return f"{branch} is at {sha[:8]}, which is not on origin/develop; a candidate is a develop commit"
    return None


def remote_branches() -> list[str]:
    out = run("git", "ls-remote", "--heads", "origin", "refs/heads/rc/[0-9]*", "refs/heads/hotfix/*")
    return [ln.split("refs/heads/", 1)[1] for ln in out.splitlines() if "refs/heads/" in ln]


def tag_names() -> list[str]:
    run("git", "fetch", "--quiet", "--tags", "origin")
    return run("git", "tag", "--list", "v[0-9]*").split()


def show(sha: str, path: str) -> str | None:
    done = subprocess.run(["git", "show", f"{sha}:{path}"], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else None


def file_version(ref: str) -> str:
    text = show(ref, VERSION_FILE)
    return text.strip() if text is not None else "missing"


def version_problem(branch: str, ref: str, tags: list[str]) -> str | None:
    """An rc branch's version file names its branch; a release or hotfix version is above the newest tag."""
    have = file_version(ref)
    named = RC_BRANCH.fullmatch(branch)
    if named and have != named.group(1):
        return f"{VERSION_FILE} on {branch} says {have}, not {named.group(1)}"
    if named or branch.startswith("hotfix/"):
        if not SEMVER.fullmatch(have):
            return f"{VERSION_FILE} on {branch} says '{have}', not X.Y.Z"
        low = floor_problem(have, tags)
        return f"{branch}: {low}" if low else None
    return None


def changelog_fold(sha: str, v: str) -> dict[str, Any]:
    """The plan folding the changelog fragments at sha into changelog/releases/<v>.json (changelog-fold.mjs)."""
    out = run("node", str(Path(__file__).with_name("changelog-fold.mjs")), "--release", v, "--ref", sha)
    return json.loads(out)


def with_version(sha: str, v: str) -> str:
    """A new commit on sha that sets the version file and both SDK versions to v and folds the changelog fragments into
    the release's changelog file, made without a checkout."""
    fold = changelog_fold(sha, v)
    if subprocess.run(["git", "var", "GIT_COMMITTER_IDENT"], capture_output=True, check=False).returncode != 0:
        raise Refusal("no git identity; set git user.name and user.email")
    files = {VERSION_FILE: f"{v}\n", **sdk_edits(lambda p: show(sha, p), v), **fold["files"]}
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        run("git", "read-tree", sha, env=env)
        for path, text in files.items():
            blob = run("git", "hash-object", "-w", "--stdin", stdin=text).strip()
            run("git", "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
        for path in fold["remove"]:
            run("git", "update-index", "--force-remove", path, env=env)
        tree = run("git", "write-tree", env=env).strip()
    return run("git", "commit-tree", tree, "-p", sha, "-m", f"chore(release): set the version to {v}").strip()


def runs_for(workflow: str, sha: str) -> list[dict[str, Any]]:
    fields = "databaseId,conclusion,status,event"
    try:
        return gh_json("run", "list", "--workflow", workflow, "--commit", sha, "--json", fields, "--limit", "10")
    except Refusal as e:
        if "HTTP 404" in str(e):  # a workflow file GitHub has never run
            return []
        raise


def ci_status(sha: str, full: bool = False) -> str:
    """ "success" when a ci.yml run of `sha` has a green `ci-ok`, and with `full`, is a full run (a release tag rests on
    one). A run's own conclusion says neither: an empty develop run ends green, and a full one whose staging deploy
    failed ends red."""
    runs = runs_for("ci.yml", sha)
    if full:  # the queue's run of the same commit is never the full one
        runs = [r for r in runs if r.get("event", "push") == "push"]
    if not runs:
        return "no ci.yml run"
    for run_ in runs:
        listed = gh_json("run", "view", str(run_["databaseId"]), "--json", "jobs")["jobs"]
        jobs = {j["name"]: j.get("conclusion") or "" for j in listed}
        if jobs.get("ci-ok") == "success" and (not full or was_full(jobs, run_["status"] == "completed")):
            return "success"
    newest = runs[0].get("conclusion") or runs[0].get("status") or "unknown"
    if newest != "success":
        return newest
    if not full:
        return "no green ci-ok"
    return f"no full run with a green ci-ok; re-run its develop push run, gh run rerun {runs[0]['databaseId']}"


def tag_commits() -> dict[str, str]:
    """Every v* tag on origin and the commit it names (peeled), from the fetched tags."""
    out = run("git", "for-each-ref", "--format=%(refname:short) %(objectname) %(*objectname)", "refs/tags/v[0-9]*")
    found: dict[str, str] = {}
    for line in out.splitlines():
        name, obj, *peeled = line.split()
        found[name] = peeled[0] if peeled else obj
    return found


def release_body(v: str, kind: str, base: str, commit: str, tag: str = "") -> str:
    """The pull request text: the changelog entries of the release, or the commits a hotfix holds."""
    lines = [f"{kind.capitalize()} {v} from {base[:8]}{f' (tag {tag})' if tag else ''}.", ""]
    folded = show(commit, f"changelog/releases/{v}.json")
    entries = json.loads(folded)["entries"] if folded else []
    if entries:
        lines += ["What's new:"] + [f"- {e['tag']}: {e['title']}" for e in entries]
    else:
        lines += ["No changelog entries; the version commit is the only change."]
    lines += [
        "",
        {
            "version": "Merging sets the version on develop; make release-rc tags the candidate after it.",
            "release": "Merging tags the merge commit and publishes the SDKs and images. There is no merge-back.",
            "hotfix": "Merging tags the merge commit and publishes; merge the fix into develop the same day.",
        }[kind],
    ]
    return "\n".join(lines)


def open_pr(head: str, base: str) -> dict[str, Any] | None:
    found = gh_json("pr", "list", "--head", head, "--base", base, "--state", "open", "--json", "number,url")
    return found[0] if found else None


def start(dry: bool, hotfix: bool) -> int:
    v = version()
    tags = tag_names()
    if hotfix:
        name = os.environ.get("NAME", "")
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
            raise Refusal("set NAME to what the hotfix changes, lowercase words joined by '-', e.g. NAME=login-loop")
        released = release_tags(tags)
        if not released:
            raise Refusal("no vX.Y.Z tag to cut the hotfix from")
        branch, kind, into = f"hotfix/{name}", "hotfix", "main"
        base = run("git", "rev-list", "-n", "1", f"refs/tags/v{released[-1]}").strip()
        tip = "success"  # a tag was released from a green main
    else:
        run("git", "fetch", "--quiet", "--no-tags", "origin", "develop")
        branch, kind, into = f"chore/release-{v.replace('.', '-')}", "version", "develop"
        base = run("git", "rev-parse", "origin/develop").strip()
        tip = ci_status(base)
    problems = start_refusals(v, remote_branches(), tags, tip)
    if not hotfix and (pr := open_pr(branch, into)):
        problems.append(f"the version pull request is open already: {pr['url']}")
    if problems:
        raise Refusal("; ".join(problems))
    commit = with_version(base, v)
    title = f"hotfix: {v}" if hotfix else f"chore(release): set the version to {v}"
    text = release_body(v, kind, base, commit)
    print(f"release: {branch} from {base[:8]} with one commit that sets {VERSION_FILE} and both SDK versions to {v}")
    if dry:
        print(f"\n{title}\n\n{text}\n\nrelease: dry run, nothing pushed or opened (DRY=0 does it)")
        return 0
    run("git", "push", "origin", f"{commit}:refs/heads/{branch}")
    print(run("gh", "pr", "create", "--base", into, "--head", branch, "--title", title, "--body", text).strip())
    nxt = "its push runs every job and deploys staging" if hotfix else "once it merges, run make release-rc V=" + v
    print(f"release: pushed {branch}; {nxt}")
    return 0


def touched(step: dict[str, Any], changed: list[str]) -> bool:
    """A step is touched when its route (a path segment run such as /govern/access, never the root) is a directory of a
    changed file, or one of its use case ids appears in a changed file's path (docs/usecases/**/test-uc-NNN-*)."""
    route = str(step.get("route") or "").split("?")[0].strip("/")
    ids = [u for u in step.get("usecases") or [] if u]
    return any((route and f"/{route}/" in f"/{f}/") or any(u in f for u in ids) for f in changed)


WALK_LIST_HELP = (
    "WALK_LIST (make: OPS_WALK_LIST) names it, else docs/plans/ops-ai/journeys/journeys.json in the checkout that "
    "`git config ops.planning` names"
)


def walk_list_path() -> str:
    """The journeys record: WALK_LIST when set, else the planning checkout's committed file (the checkout `git config
    ops.planning` names, which scripts/lane.sh already needs). Empty when neither is a file."""
    named = os.environ.get("WALK_LIST", "").strip()
    if named:
        return named if Path(named).is_file() else ""
    planning = subprocess.run(["git", "config", "--get", "ops.planning"], capture_output=True, text=True, check=False)
    default = Path(planning.stdout.strip()) / "docs/plans/ops-ai/journeys/journeys.json"
    return str(default) if planning.stdout.strip() and default.is_file() else ""


def walk_gaps(sha: str, tags: list[str], dry: bool = False) -> list[str]:
    """The steps of the staging walk, in journeys the release touches, that no staging-safe use case proves. WALK_LIST
    (OPS_WALK_LIST in make) names the journeys record: journeys[].steps[] with id, step, route, usecases. A journey is
    touched when one step is `touched` by a file changed from the newest vX.Y.Z tag on main to `sha`. A use case is
    staging-safe when its Deployed cell in docs/usecases/README.md at `sha` marks a layer `safe`."""
    path = walk_list_path()
    if not path:
        if dry:
            print(f"release: walk list not found ({WALK_LIST_HELP}); the staging walk is not checked in this preview")
            return []
        raise Refusal(f"walk list not found ({WALK_LIST_HELP}); a candidate is not tagged without it")
    journeys = json.loads(Path(path).read_text())["journeys"]
    if not journeys:
        return []

    def on_main(t: str) -> bool:
        return subprocess.run(["git", "merge-base", "--is-ancestor", t, "origin/main"], check=False).returncode == 0

    base = latest_release(tags, on_main) or "4b825dc642cb6eb9a060e54bf8d69288fbd53727"  # no release yet: all of it
    changed = run("git", "diff", "--name-only", base, sha).split()
    steps = [s for j in journeys if any(touched(s, changed) for s in j["steps"]) for s in j["steps"]]
    if not steps:
        return []
    rows = check_usecases.registry_rows(run("git", "show", f"{sha}:docs/usecases/README.md"))
    safe = {uc for uc, row in rows.items() if check_usecases.marked_layers(row)}
    return [f"{s['id']} {s.get('short') or s['step']}" for s in steps if not safe & set(s.get("usecases") or [])]


def rc(dry: bool) -> int:
    v = version()
    run("git", "fetch", "--quiet", "--no-tags", "origin", "develop")
    at = os.environ.get("AT", "").strip() or "origin/develop"
    sha = run("git", "rev-parse", "--verify", f"{at}^{{commit}}").strip()
    if subprocess.run(["git", "merge-base", "--is-ancestor", sha, "origin/develop"], check=False).returncode != 0:
        raise Refusal(f"{at} ({sha[:8]}) is not on origin/develop")
    have = file_version(sha)
    if have != v:
        raise Refusal(f"{VERSION_FILE} at {sha[:8]} says {have}, not {v}; merge the version pull request first")
    tags = tag_names()
    if f"v{v}" in tags:
        raise Refusal(f"v{v} is released already")
    low = floor_problem(v, tags)
    if low:
        raise Refusal(low)
    # Before any tag, push or dispatch: a step walked on staging needs a use case that may run there.
    gaps = walk_gaps(sha, tags, dry)
    if gaps:
        raise Refusal("staging walk steps with no staging-safe use case (Deployed: safe):\n  " + "\n  ".join(gaps))
    state = ci_status(sha, full=True)
    if state != "success":
        raise Refusal(f"{sha[:8]} has no green ci.yml run ({state})")
    branch = f"rc/{v}"
    # rc/X.Y.Z only fast-forwards, so an older commit is refused here, before anything is tagged or deployed.
    pointed = run("git", "ls-remote", "origin", f"refs/heads/{branch}").split()
    if pointed and pointed[0] != sha:
        run("git", "fetch", "--quiet", "--no-tags", "origin", branch)
        if subprocess.run(["git", "merge-base", "--is-ancestor", pointed[0], sha], check=False).returncode != 0:
            raise Refusal(f"{branch} is at {pointed[0][:8]}, which {sha[:8]} does not follow; name a newer commit")
    # A rerun on the same commit reuses its candidate tag, so rc.N counts commits tried, not attempts.
    held = [t for t, c in tag_commits().items() if c == sha and re.fullmatch(rf"v{re.escape(v)}-rc\.\d+", t)]
    name = max(held, key=lambda t: int(t.rsplit(".", 1)[1])) if held else next_rc(tags, v)
    print(f"release: {name} on {sha[:8]}; staging deploys it and {branch} points at it")
    if dry:
        print("release: dry run, nothing tagged, deployed or opened (DRY=0 does it)")
        return 0
    if not held:
        run("git", "tag", name, sha)
        run("git", "push", "origin", f"refs/tags/{name}")
    # A plain push only fast-forwards: rc/X.Y.Z never moves back to an older candidate.
    run("git", "push", "origin", f"{sha}:refs/heads/{branch}")
    pointed = run("git", "ls-remote", "origin", f"refs/heads/{branch}").split()
    if not pointed or pointed[0] != sha:
        raise Refusal(f"{branch} on origin is not at {name} ({sha[:8]}) after the push")
    run("gh", "workflow", "run", "deploy-staging.yml", "--ref", name, "-f", f"ref={name}", "-f", f"reason={name}")
    title, text = f"release: {v}", release_body(v, "release", sha, sha, name)
    pr = open_pr(branch, "main")
    if pr:
        # REST, not `gh pr edit`: that reads projectCards over GraphQL, which GitHub has retired,
        # and fails after the tag and the deploy have gone out. `{owner}/{repo}` is filled in by gh from the checkout.
        run("gh", "api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/pulls/{pr['number']}", "-f", f"body={text}")
        print(f"release: updated {pr['url']} to {name}")
    else:
        print(run("gh", "pr", "create", "--base", "main", "--head", branch, "--title", title, "--body", text).strip())
    app = os.environ.get("STG_APP")
    print(
        f"release: pushed {name}; it publishes nothing. Staging deploys it: "
        f"{f'https://{app}.fly.dev' if app else 'gh run list --workflow deploy-staging.yml'}"
    )
    return 0


def main() -> int:
    dry = os.environ.get("DRY", "1") != "0"
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if command == "check-version":
            branch = os.environ.get("BRANCH") or run("git", "rev-parse", "--abbrev-ref", "HEAD").strip()
            wrong = version_problem(branch, "HEAD", tag_names())
            if wrong:
                raise Refusal(wrong)
            print(f"release: {branch}: {VERSION_FILE} says {file_version('HEAD')}")
            return 0
        if command == "latest":
            run("git", "fetch", "--quiet", "--tags", "origin", "main")
            tags = run("git", "tag", "--list", "v[0-9]*").split()

            def ok(t: str) -> bool:
                return (
                    subprocess.run(["git", "merge-base", "--is-ancestor", t, "origin/main"], check=False).returncode
                    == 0
                )

            found = latest_release(tags, ok)
            if not found:
                raise Refusal("no vX.Y.Z tag is reachable from origin/main")
            print(found)
            return 0
        if command == "proof":
            data = json.load(sys.stdin)
            problem = proof_problem(data["jobs"] if isinstance(data, dict) else data)
            if problem:
                raise Refusal(problem)
            print("release: release-proof of the push run succeeded")
            return 0
        if command == "finish":
            print(
                finish_tag(
                    os.environ.get("BRANCH", ""),
                    file_version(os.environ.get("SHA", "HEAD")),
                    tag_names(),
                    existing=os.environ.get("EXISTING") == "1",
                )
            )
            return 0
        if command in ("start", "hotfix-start"):
            return start(dry, hotfix=command == "hotfix-start")
        if command == "rc":
            return rc(dry)
        if command == "rc-head":
            run("git", "fetch", "--quiet", "--tags", "origin", "+refs/heads/develop:refs/remotes/origin/develop")
            sha = os.environ.get("SHA", "")
            ancestor = ["git", "merge-base", "--is-ancestor", sha, "origin/develop"]
            on_develop = subprocess.run(ancestor, check=False, capture_output=True).returncode == 0
            why = rc_head_problem(os.environ.get("BRANCH", ""), sha, tag_commits(), on_develop)
            if why:
                raise Refusal(why)
            print("release: the pull request carries the candidate's tagged commit")
            return 0
        raise Refusal("usage: release.py start | hotfix-start | rc | rc-head | finish | latest | proof | check-version")
    except Refusal as why:
        print(f"release: refused: {why}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
