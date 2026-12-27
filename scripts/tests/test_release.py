"""`make release-start`, `hotfix-start`, `release-rc` and the finish step (scripts/release.py) on a scratch repository
with a fake `gh`, and the release doctor (scripts/release_doctor.py) on planted input.

Failure modes: a release starts while another candidate exists, on a tag that exists or a red develop tip; the start
commit leaves out a version field or is cut from the wrong base; a hotfix is cut from develop instead of the tag; a
candidate is tagged on a commit whose version file says another version; the rc pull request points at anything but the
tag; a rerun opens a second pull request; a merged branch is tagged with a version its name disagrees with; the doctor
misses a stale mention, a version that differs, a missing tag or a hotfix develop lacks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "release.py"
sys.path.insert(0, str(SCRIPTS))
import release  # noqa: E402
import release_doctor  # noqa: E402

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state = json.loads(os.environ["FAKE_GH"])
if args[:2] == ["run", "list"]:
    workflow = args[args.index("--workflow") + 1]
    if workflow not in state["runs"]:
        sys.exit(f"HTTP 404: Not Found (https://api.github.com/repos/o/r/actions/workflows/{workflow})")
    print(json.dumps(state["runs"][workflow]))
elif args[:1] == ["api"] and args[1].endswith("/logs"):
    print(state["log"])
elif args[:2] == ["run", "view"]:
    print(json.dumps({"jobs": state["jobs"][args[2]]}))
elif args[:2] == ["pr", "list"]:
    head = args[args.index("--head") + 1]
    prs = json.load(open(os.environ["FAKE_PRS"])) if os.path.exists(os.environ["FAKE_PRS"]) else {}
    print(json.dumps([prs[head]] if head in prs else []))
elif args[:2] in (["pr", "create"], ["workflow", "run"]) or args[:3] == ["api", "-X", "PATCH"]:
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write("gh " + json.dumps(args) + chr(10))
    if args[1] == "create":
        prs = json.load(open(os.environ["FAKE_PRS"])) if os.path.exists(os.environ["FAKE_PRS"]) else {}
        head = args[args.index("--head") + 1]
        prs[head] = {"number": len(prs) + 1, "url": f"https://github.com/o/r/pull/{len(prs) + 1}"}
        json.dump(prs, open(os.environ["FAKE_PRS"], "w"))
        print(prs[head]["url"])
else:
    sys.exit("fake gh: unexpected " + " ".join(args))
"""

FAKE_MAKE = """#!/bin/sh
echo "make $*" >> "$FAKE_LOG"
exit "${FAKE_MAKE_RC:-0}"
"""

IDENT = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, **IDENT}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout


def release_repo(tmp: Path) -> Path:
    """origin with main at 1.0.0 tagged v1.0.0, and develop one commit ahead of it; the checkout is on develop."""
    remote, work = tmp / "remote.git", tmp / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True)
    for path, text in {
        "sdk/python/pyproject.toml": '[project]\nname = "ops-ai"\nversion = "1.0.0"\n',
        "sdk/python/src/ops_ai/__init__.py": '__version__ = "1.0.0"\n',
        "sdk/typescript/package.json": '{\n  "name": "@chanl-ai/ops-ai",\n  "version": "1.0.0"\n}\n',
        "deploy/release/version": "1.0.0\n",
    }.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text)
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "first")
    git(work, "push", "-q", "origin", "HEAD:main", "HEAD:develop")
    git(work, "tag", "v1.0.0")
    git(work, "push", "-q", "origin", "v1.0.0")
    (work / "feature").write_text("x")
    git(work, "add", "feature")
    git(work, "commit", "-q", "-m", "feat: a feature")
    git(work, "push", "-q", "origin", "HEAD:develop")
    git(work, "fetch", "-q", "origin")
    return work


def ci_runs(conclusion: str, **jobs: str) -> dict[str, Any]:
    """One finished ci.yml run of the commit and its jobs, `full_run=` and `ci_ok=`."""
    run = {"databaseId": 1, "conclusion": conclusion, "status": "completed", "event": "push"}
    listed = [{"name": name.replace("_", "-"), "conclusion": end} for name, end in jobs.items()]
    return {"runs": {"ci.yml": [run]}, "jobs": {"1": listed}}


GREEN: dict[str, Any] = ci_runs("success", full_run="success", ci_ok="success")


def release_cmd(
    work: Path, tmp: Path, gh_state: dict[str, Any] | None = None, command: str = "start", **env_changes: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    env = {**os.environ, **IDENT, "PATH": f"{bin_dir}:{os.environ['PATH']}", "V": "1.1.0"}
    env |= {"FAKE_GH": json.dumps(gh_state if gh_state is not None else GREEN), "FAKE_LOG": str(tmp / "calls.log")}
    env["FAKE_PRS"] = str(tmp / "prs.json")
    empty_walk = tmp / "walk-empty.json"
    empty_walk.write_text('{"journeys": []}')
    env["WALK_LIST"] = str(empty_walk)
    env.update(env_changes)
    return subprocess.run(
        [sys.executable, str(SCRIPT), command], cwd=work, capture_output=True, text=True, env=env, check=False
    )


def calls(tmp: Path) -> str:
    log = tmp / "calls.log"
    return log.read_text() if log.exists() else ""


def branches(work: Path) -> str:
    return git(work, "ls-remote", "--heads", "origin")


VERSION_BRANCH = "chore/release-1-1-0"


def test_start_opens_a_pull_request_into_develop_with_one_version_commit_and_cuts_no_release_branch(
    tmp_path: Path,
) -> None:
    work = release_repo(tmp_path)
    preview = release_cmd(work, tmp_path)
    assert preview.returncode == 0 and VERSION_BRANCH not in branches(work), preview.stderr
    done = release_cmd(work, tmp_path, DRY="0")
    assert done.returncode == 0, done.stderr
    git(work, "fetch", "-q", "origin")
    assert git(work, "rev-parse", f"origin/{VERSION_BRANCH}^") == git(work, "rev-parse", "origin/develop")
    for path in ("deploy/release/version", "sdk/python/src/ops_ai/__init__.py"):
        assert "1.1.0" in git(work, "show", f"origin/{VERSION_BRANCH}:{path}")
    assert '"version": "1.1.0"' in git(work, "show", f"origin/{VERSION_BRANCH}:sdk/typescript/package.json")
    assert 'version = "1.1.0"' in git(work, "show", f"origin/{VERSION_BRANCH}:sdk/python/pyproject.toml")
    assert "release/" not in branches(work)
    pr = calls(tmp_path)
    assert '"--base", "develop"' in pr and f'"--head", "{VERSION_BRANCH}"' in pr


@pytest.mark.parametrize(
    ("setup", "state", "named"),
    [
        ("branch", None, "rc/1.0.5 exists"),
        ("tag", None, "v1.1.0 exists"),
        ("older", None, "not above the newest release"),
        ("", ci_runs("failure", full_run="success", ci_ok="failure"), "failure"),
        ("", ci_runs("success", full_run="skipped", ci_ok="skipped"), "no green ci-ok"),
    ],
)
def test_start_refuses_another_branch_a_used_or_lower_version_and_a_red_develop(
    tmp_path: Path, setup: str, state: dict[str, Any] | None, named: str
) -> None:
    work = release_repo(tmp_path)
    if setup == "branch":
        git(work, "push", "-q", "origin", "HEAD:refs/heads/rc/1.0.5")
    if setup == "tag":
        git(work, "tag", "v1.1.0")
        git(work, "push", "-q", "origin", "v1.1.0")
    env = {"V": "0.9.0"} if setup == "older" else {}
    run = release_cmd(work, tmp_path, state, DRY="0", **env)
    assert run.returncode == 1 and named in run.stderr, run.stderr
    assert VERSION_BRANCH not in branches(work) and "pr" not in calls(tmp_path)


def test_a_hotfix_is_cut_from_the_newest_tag_not_develop_and_needs_a_name(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    assert release_cmd(work, tmp_path, command="hotfix-start", V="1.0.1", DRY="0").returncode == 1
    run = release_cmd(work, tmp_path, command="hotfix-start", V="1.0.1", NAME="login-loop", DRY="0")
    assert run.returncode == 0, run.stderr
    git(work, "fetch", "-q", "origin")
    assert git(work, "rev-parse", "origin/hotfix/login-loop^") == git(work, "rev-parse", "v1.0.0^{commit}")
    assert git(work, "show", "origin/hotfix/login-loop:deploy/release/version") == "1.0.1\n"
    assert '"--title", "hotfix: 1.0.1"' in calls(tmp_path)


def merge_version_pull_request(work: Path, tmp: Path) -> str:
    """Start 1.1.0 and land its version commit on develop, as the merge queue would; returns that commit."""
    assert release_cmd(work, tmp, DRY="0").returncode == 0
    git(work, "fetch", "-q", "origin")
    git(work, "push", "-q", "origin", f"origin/{VERSION_BRANCH}:refs/heads/develop")
    git(work, "fetch", "-q", "origin")
    return git(work, "rev-parse", "origin/develop").strip()


def test_a_candidate_is_refused_on_a_commit_whose_version_file_says_another_version(tmp_path: Path) -> None:
    work = release_repo(tmp_path)  # develop's version file still says 1.0.0
    run = release_cmd(work, tmp_path, command="rc", DRY="0")
    assert run.returncode == 1 and "says 1.0.0, not 1.1.0" in run.stderr, run.stderr
    assert "-rc" not in git(work, "ls-remote", "--tags", "origin") and "rc/" not in branches(work)
    assert "workflow" not in calls(tmp_path) and "pr" not in calls(tmp_path)


def test_a_candidate_is_refused_while_a_walk_step_has_no_staging_safe_use_case_and_nothing_is_tagged(
    tmp_path: Path,
) -> None:
    work = release_repo(tmp_path)
    registry = (
        "| Id | Service | Title | Layers | Status | Deployed |\n|---|---|---|---|---|---|\n"
        "| uc-001 | a | Covered | api | current | safe: api |\n"
        "| uc-002 | a | Local only | api | current |\n"
    )
    (work / "docs/usecases").mkdir(parents=True)
    (work / "docs/usecases/README.md").write_text(registry)
    (work / "apps/console/src/app/govern/access").mkdir(parents=True)
    (work / "apps/console/src/app/govern/access/page.tsx").write_text("x")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "docs: registry")
    git(work, "push", "-q", "origin", "HEAD:develop")
    merge_version_pull_request(work, tmp_path)
    walk = tmp_path / "walk.json"

    def journeys(touched_steps: list[dict[str, Any]]) -> str:
        quiet = [{"id": "q1", "step": "untouched", "short": "Untouched", "route": "/tools", "usecases": []}]
        return json.dumps({"journeys": [{"name": "quiet", "steps": quiet}, {"name": "hit", "steps": touched_steps}]})

    steps = [
        {"id": "s1", "step": "covered", "route": "/govern/access", "usecases": ["uc-001"]},
        {"id": "s2", "step": "local only", "short": "Local only", "route": "/x", "usecases": ["uc-002"]},
        {"id": "s3", "step": "no use case", "route": "/y", "usecases": []},
    ]
    walk.write_text(journeys(steps))
    run = release_cmd(work, tmp_path, command="rc", DRY="0", WALK_LIST=str(walk))
    assert run.returncode == 1, run.stderr
    assert "s2 Local only" in run.stderr and "s3 no use case" in run.stderr, run.stderr
    assert "s1" not in run.stderr and "q1" not in run.stderr, run.stderr  # covered, and its journey is untouched
    assert "-rc" not in git(work, "ls-remote", "--tags", "origin") and "rc/" not in branches(work)
    assert '"workflow", "run"' not in calls(tmp_path) and '"--base", "main"' not in calls(tmp_path)
    steps[1]["usecases"] = ["uc-001"]
    steps[2]["usecases"] = ["uc-001"]
    walk.write_text(journeys(steps))  # the untouched journey's empty step never refuses
    assert release_cmd(work, tmp_path, command="rc", DRY="0", WALK_LIST=str(walk)).returncode == 0
    gone = release_cmd(work, tmp_path, command="rc", DRY="0", WALK_LIST="")
    assert gone.returncode == 1 and "OPS_WALK_LIST" in gone.stderr, gone.stderr


def test_the_walk_list_is_found_in_the_planning_checkout_without_an_env_var_and_a_preview_never_needs_it(
    tmp_path: Path,
) -> None:
    work = release_repo(tmp_path)
    merge_version_pull_request(work, tmp_path)
    preview = release_cmd(work, tmp_path, command="rc", DRY="1", WALK_LIST="")
    assert preview.returncode == 0, preview.stderr  # no list anywhere: a preview says so and goes on
    assert "walk list not found" in preview.stdout, preview.stdout
    assert release_cmd(work, tmp_path, command="rc", DRY="0", WALK_LIST="").returncode == 1  # a real run still needs it
    planning = tmp_path / "planning"
    (planning / "docs/plans/ops-ai/journeys").mkdir(parents=True)
    listed = planning / "docs/plans/ops-ai/journeys/journeys.json"
    gap = {"id": "g1", "step": "gap", "short": "Gap", "route": "/", "usecases": []}
    listed.write_text(json.dumps({"journeys": [{"name": "all", "steps": [gap]}]}))
    git(work, "config", "ops.planning", str(planning))
    default = release_cmd(work, tmp_path, command="rc", DRY="0", WALK_LIST="")
    assert default.returncode == 0, default.stderr  # found by default; its journey is untouched
    listed.write_text(json.dumps({"journeys": [{"name": "all", "steps": [{**gap, "route": "/apps"}]}]}))
    other = tmp_path / "other.json"
    other.write_text('{"journeys": []}')
    assert release_cmd(work, tmp_path, command="rc", DRY="0", WALK_LIST=str(other)).returncode == 0  # env overrides


def test_the_rc_branch_points_at_the_tagged_commit_not_develops_tip(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    candidate = merge_version_pull_request(work, tmp_path)
    git(work, "checkout", "-q", candidate)
    (work / "later").write_text("y")
    git(work, "add", "later")
    git(work, "commit", "-q", "-m", "feat: merged after the candidate")
    git(work, "push", "-q", "origin", "HEAD:develop")
    done = release_cmd(work, tmp_path, command="rc", DRY="0", AT=candidate)
    assert done.returncode == 0, done.stderr
    git(work, "fetch", "-q", "--tags", "origin")
    pointer = git(work, "ls-remote", "origin", "refs/heads/rc/1.1.0").split()[0]
    assert pointer == candidate == git(work, "rev-parse", "v1.1.0-rc.1^{commit}").strip()
    assert '"--ref", "v1.1.0-rc.1"' in calls(tmp_path)
    # rc/1.1.0 only fast-forwards: develop's newer tip may follow, the older candidate may not come back.
    newer = release_cmd(work, tmp_path, command="rc", DRY="0")
    assert newer.returncode == 0, newer.stderr
    back = release_cmd(work, tmp_path, command="rc", DRY="0", AT=candidate)
    assert back.returncode == 1 and "does not follow" in back.stderr, back.stderr
    assert calls(tmp_path).count('"workflow", "run"') == 2  # refused before a third deploy or tag


def off_develop_commit(work: Path, base: str) -> str:
    git(work, "checkout", "-q", base)
    (work / "side").write_text("z")
    git(work, "add", "side")
    git(work, "commit", "-q", "-m", "feat: never merged into develop")
    return git(work, "rev-parse", "HEAD").strip()


def test_a_candidate_is_refused_on_a_commit_that_is_not_on_develop(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    side = off_develop_commit(work, merge_version_pull_request(work, tmp_path))
    run = release_cmd(work, tmp_path, command="rc", DRY="0", AT=side)
    assert run.returncode == 1 and "is not on origin/develop" in run.stderr, run.stderr
    assert "-rc" not in git(work, "ls-remote", "--tags", "origin") and "workflow" not in calls(tmp_path)


def test_a_candidate_is_refused_on_a_commit_without_a_green_ci_run(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    merge_version_pull_request(work, tmp_path)
    red = ci_runs("failure", full_run="success", ci_ok="failure")
    run = release_cmd(work, tmp_path, red, command="rc", DRY="0")
    assert run.returncode == 1 and "has no green ci.yml run" in run.stderr, run.stderr
    assert "-rc" not in git(work, "ls-remote", "--tags", "origin") and "workflow" not in calls(tmp_path)


@pytest.mark.parametrize(
    ("state", "tags"),
    [
        (ci_runs("success", full_run="skipped", ci_ok="skipped"), False),  # an empty develop run
        (ci_runs("success", full_run="skipped", ci_ok="success"), False),  # the merge queue's run
        (ci_runs("failure", full_run="success", ci_ok="success"), True),  # full and green; its deploy failed
        (ci_runs("success", ci_ok="success"), True),  # from before the job `full-run`
    ],
)
def test_a_candidate_rests_on_a_full_run_whose_ci_ok_is_green(
    tmp_path: Path, state: dict[str, Any], tags: bool
) -> None:
    work = release_repo(tmp_path)
    merge_version_pull_request(work, tmp_path)
    run = release_cmd(work, tmp_path, state, command="rc", DRY="0")
    assert ("-rc.1" in git(work, "ls-remote", "--tags", "origin")) == tags, run.stderr
    if not tags:
        assert "no full run" in run.stderr and "gh run rerun 1" in run.stderr, run.stderr


def test_a_queue_run_of_the_commit_is_neither_its_full_run_nor_the_one_to_re_run(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    merge_version_pull_request(work, tmp_path)
    state = ci_runs("success", full_run="skipped", ci_ok="skipped")
    queue = {"databaseId": 2, "conclusion": "success", "status": "completed", "event": "merge_group"}
    state["runs"]["ci.yml"].insert(0, queue)
    state["jobs"]["2"] = [{"name": "ci-ok", "conclusion": "success"}]
    run = release_cmd(work, tmp_path, state, command="rc", DRY="0")
    assert run.returncode == 1 and "gh run rerun 1" in run.stderr, run.stderr


def test_release_gate_refuses_an_rc_head_that_is_untagged_or_tagged_by_hand_off_develop(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    candidate = merge_version_pull_request(work, tmp_path)
    assert release_cmd(work, tmp_path, command="rc", DRY="0").returncode == 0
    side = off_develop_commit(work, candidate)
    git(work, "tag", "v1.1.0-rc.9", side)
    git(work, "push", "-q", "origin", "v1.1.0-rc.9", f"{side}:refs/heads/rc/1.1.0")
    git(work, "tag", "-d", "v1.1.0-rc.9")  # the gate reads the tag from origin, as the runner does
    for sha, why in ((candidate, ""), (side, "is not on origin/develop"), ("e" * 40, "no v1.1.0-rc.N tag")):
        gate = release_cmd(work, tmp_path, command="rc-head", BRANCH="rc/1.1.0", SHA=sha)
        assert (gate.returncode == 0) == (not why) and why in gate.stderr, (sha, gate.stderr)


def test_a_rerun_updates_the_one_rc_pull_request_instead_of_opening_a_second(tmp_path: Path) -> None:
    work = release_repo(tmp_path)
    merge_version_pull_request(work, tmp_path)
    for _ in range(2):
        done = release_cmd(work, tmp_path, command="rc", DRY="0")
        assert done.returncode == 0, done.stderr
    log = calls(tmp_path)
    assert log.count('"pr", "create", "--base", "main"') == 1, log
    assert log.count('"api", "-X", "PATCH", "repos/{owner}/{repo}/pulls/2"') == 1, log
    assert '"pr", "edit"' not in log  # gh pr edit reads projectCards over GraphQL, which GitHub retired
    assert "v1.1.0-rc.2" not in git(work, "ls-remote", "--tags", "origin")  # same commit, same candidate


def test_a_merged_branch_is_tagged_only_with_the_version_its_name_says() -> None:
    assert release.finish_tag("rc/1.2.1", "1.2.1", ["v1.2.0"]) == "v1.2.1"
    assert release.finish_tag("hotfix/login-loop", "1.2.2", ["v1.2.1"]) == "v1.2.2"
    assert release.finish_tag("rc/1.2.1", "1.2.1", ["v1.2.0", "v1.2.1"], existing=True) == "v1.2.1"
    with pytest.raises(release.Refusal):
        release.finish_tag("rc/1.2.1", "1.2.0", ["v1.2.0"], existing=True)
    for branch, have, tags in (
        ("release/1.2.1", "1.2.1", []),
        ("rc/1.2.1", "1.2.0", []),
        ("rc/1.2.1", "1.2.1", ["v1.2.1"]),
        ("rc/1.2.1", "1.2.1", ["v1.3.0"]),
        ("hotfix/x", "1.2.0", ["v1.2.1"]),
        ("feature/x", "1.2.1", []),
    ):
        with pytest.raises(release.Refusal):
            release.finish_tag(branch, have, tags)


def test_the_doctor_finds_a_stale_mention_a_differing_version_and_a_page_that_names_a_missing_target() -> None:
    texts = {
        "docs/a.md": "Open release/current and run release-intake.\nPlain line.\nThe merge-back/release-1.2.1 branch.",
        "make/x.mk": "Run `make verify` before every commit.",
        ".github/workflows/y.yml": "# BASE=origin/main",
        ".githooks/pre-push": "rc/[0-9]*.[0-9]*.[0-9]* | release/[0-9]*.[0-9]*.[0-9]*) ;; # X.Y.Z",
    }
    assert [h.split(" says ")[0] for h in release_doctor.banned_hits(texts)] == [
        ".github/workflows/y.yml:1",
        "docs/a.md:1",
        "docs/a.md:3",
        "make/x.mk:1",
    ]
    assert release_doctor.version_problems("1.2.1", "1.0.0", "1.2.1", "1.2.1")
    assert not release_doctor.version_problems("1.2.1", "1.2.1", "1.2.1", None)
    mk = "release-start: x\nrelease-rc: y\nrelease-package: z\n"
    assert release_doctor.doc_problems("make release-start and make release-gone", {"release-start"}, mk) == [
        "docs/deploy/release.md names `make release-gone`, which does not exist. Fix: edit the page or add the target",
        "docs/deploy/release.md does not list `make release-rc`. Fix: add it to the five steps",
    ]


def test_the_live_doctor_names_the_missing_tag_and_a_hotfix_develop_lacks_with_the_command_that_fixes_each() -> None:
    state: dict[str, Any] = {
        "branches": {"rc/1.2.2": "1.2.2", "hotfix/x": "1.2.1"},
        "tags": ["v1.2.0", "v1.2.1-rc.1"],
        "off_main": ["v1.2.2"],
        "main_version": "1.2.1",
        "main_only": ["abcdef0123456789"],
        "proofs": {"rc/1.2.2": ("release-proof of the push run is skipped, not success", "99")},
    }
    out = release_doctor.judge_live(state)
    assert [line.split(" ")[0] for line in out] == ["more", "v1.2.2", "main's", "develop", "rc/1.2.2:"], out
    assert "git push origin :refs/tags/v1.2.2" in out[1]
    assert "gh workflow run release-finish.yml -f branch=rc/1.2.1" in out[2]
    assert "abcdef01" in out[3] and "into develop" in out[3]
    assert "has no green release-proof" in out[4] and "gh run rerun 99 --failed" in out[4]
    clean = {**state, "branches": {}, "tags": ["v1.2.1"], "off_main": [], "main_only": [], "proofs": {}}
    assert release_doctor.judge_live(clean) == []


def test_the_upgrade_starts_at_the_newest_release_on_main_and_only_a_passing_proof_makes_it_mergeable() -> None:
    tags = ["v1.0.0", "v1.1.0", "v1.2.0", "v1.2.1-rc.1", "v1.2.2", "v2026-10-23.1"]
    assert release.latest_release(tags, lambda t: t != "v1.2.2") == "v1.2.0"
    assert release.latest_release(tags, lambda t: False) is None
    ran = {"name": "release-proof", "conclusion": "success"}
    deployed = {"name": "staging / deploy", "conclusion": "success"}
    assert release.proof_problem([ran, deployed]) is None
    for jobs in (
        [],
        [deployed],
        [ran],
        [{**ran, "conclusion": "skipped"}, deployed],
        [ran, {**deployed, "conclusion": "failure"}],
        [ran, {**deployed, "conclusion": None, "status": "in_progress"}],
    ):
        assert release.proof_problem(jobs)


def test_the_required_checks_of_main_are_read_from_its_rulesets_and_a_failed_read_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, ...]] = []

    def answer(*cmd: str) -> str:
        asked.append(cmd)
        if "rules/branches/main" in cmd[2]:
            return json.dumps(["scan", "ci-ok", "release-gate"])
        raise subprocess.CalledProcessError(404, cmd)

    monkeypatch.setattr(release_doctor, "sh", answer)
    assert release_doctor.main_required_checks() == ["scan", "ci-ok", "release-gate"]
    assert "required_status_checks" in asked[0][-1] and "protection" not in " ".join(asked[0])
    monkeypatch.setattr(release_doctor, "sh", lambda *c: (_ for _ in ()).throw(subprocess.CalledProcessError(1, c)))
    assert release_doctor.main_required_checks() is None
