"""The ci-local line in walks.log (scripts/walk_log.py, make ci-local): a record of a full local CI run of one exact
commit, read by `walk_log.py ci-has`. No gate reads it. One test per way the record can fail to hold."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# No GIT_*: a hook that runs these tests exports GIT_DIR, which would send every git call below to the real repository.
# No MAKEFLAGS: under `make verify` it carries the parent's flags and jobserver into the make runs.
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "MAKE", "MFLAGS"))},
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=ENV)
    return done.stdout.strip()


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repository whose origin/develop is its first commit, as a lane's is after `git fetch`."""
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", str(repo))
    (repo / "app.txt").write_text("1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/develop", sha)
    return repo, sha


def commit_ahead(repo: Path) -> str:
    """A change the pull request makes that develop does not have."""
    (repo / "b.txt").write_text("2\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "two")
    return git(repo, "rev-parse", "HEAD")


def walk_log(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(ROOT / "scripts/walk_log.py"), *args, "--tree", str(repo)],
        capture_output=True,
        text=True,
        check=False,
        env=ENV,
    )


def lines(repo: Path) -> list[str]:
    log = repo / ".git/walks.log"
    return log.read_text().splitlines() if log.exists() else []


def test_a_head_with_no_ci_local_pass_is_refused_and_a_pass_of_another_commit_does_not_help(tmp_path: Path) -> None:
    repo, sha = make_repo(tmp_path)
    out = walk_log(repo, "ci-has", "--sha", sha)
    assert out.returncode == 1 and sha[:9] in out.stdout and "make ci-local" in out.stdout, out.stdout
    commit_ahead(repo)
    assert walk_log(repo, "ci-log", "--sha", "HEAD", "--rc", "0").returncode == 0
    assert walk_log(repo, "ci-has", "--sha", "HEAD").returncode == 0
    assert walk_log(repo, "ci-has", "--sha", sha).returncode == 1


def test_a_red_run_writes_fail_and_the_latest_line_of_a_commit_decides(tmp_path: Path) -> None:
    repo, sha = make_repo(tmp_path)
    walk_log(repo, "ci-log", "--sha", sha, "--rc", "0")
    walk_log(repo, "ci-log", "--sha", sha, "--rc", "1")
    assert lines(repo) == [f"ci-local {sha[:9]} pass", f"ci-local {sha[:9]} fail"]
    assert walk_log(repo, "ci-has", "--sha", sha).returncode == 1


def test_a_partial_run_writes_nothing(tmp_path: Path) -> None:
    repo, sha = make_repo(tmp_path)
    out = walk_log(repo, "ci-log", "--sha", sha, "--rc", "0", "--partial")
    assert out.returncode == 0 and "not logged" in out.stdout and lines(repo) == []


@pytest.mark.parametrize("dirt", ["a change to a tracked file", "a new file git does not track"])
def test_a_tree_with_a_change_or_an_untracked_file_writes_nothing(tmp_path: Path, dirt: str) -> None:
    repo, sha = make_repo(tmp_path)
    if dirt.startswith("a change"):
        (repo / "app.txt").write_text("changed\n")
    else:
        (repo / "scratch.txt").write_text("seen by the run, not in the commit\n")
    out = walk_log(repo, "ci-log", "--sha", sha, "--rc", "0")
    assert out.returncode == 0 and "not clean" in out.stdout and lines(repo) == [], out.stdout


def test_a_base_that_does_not_reach_back_to_develop_writes_nothing(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit_ahead(repo)
    # BASE=HEAD plans from the commit itself: an empty diff, no job, a pass that proves nothing.
    out = walk_log(repo, "ci-log", "--sha", head, "--rc", "0", "--base", "HEAD")
    assert out.returncode == 0 and "does not reach back" in out.stdout and lines(repo) == [], out.stdout
    # develop's own merge base, and anything older, plan every change of the pull request.
    assert walk_log(repo, "ci-log", "--sha", head, "--rc", "0", "--base", "origin/develop").returncode == 0
    assert walk_log(repo, "ci-log", "--sha", head, "--rc", "0", "--base", base).returncode == 0
    assert lines(repo) == [f"ci-local {head[:9]} pass"] * 2


def test_a_head_that_moved_since_the_run_started_writes_nothing(tmp_path: Path) -> None:
    repo, started = make_repo(tmp_path)
    commit_ahead(repo)
    out = walk_log(repo, "ci-log", "--sha", started, "--rc", "0")
    assert out.returncode == 0 and "HEAD is" in out.stdout and lines(repo) == [], out.stdout


# Stands in for scripts/ci_local.py: records that it ran, may commit while it runs, exits with STUB_RC.
STUB_RUNNER = """\
import os
import subprocess
import sys
from pathlib import Path

Path(os.environ["STUB_MARK"]).write_text(" ".join(sys.argv[1:]))
if os.environ.get("STUB_COMMIT"):
    subprocess.run(["git", "commit", "--allow-empty", "-qm", "made while the run was going"], check=True)
sys.exit(int(os.environ.get("STUB_RC", "0")))
"""


def make_ci_local(
    tmp_path: Path, args: list[str], env: dict[str, str]
) -> tuple[Path, str, subprocess.CompletedProcess[str], Path]:
    """Runs `make ci-local` through the recipe in make/checks.mk. ROOT is a throwaway repository that holds the pull
    request's own walk_log.py and a stub in place of scripts/ci_local.py; a uv shim on PATH runs `uv run python X` as
    X. The stub reads STUB_RC and STUB_COMMIT from env. Returns the repository, the commit the run started at, make's
    result, and the file the stub writes when it runs."""
    repo, _ = make_repo(tmp_path)
    (repo / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/walk_log.py", repo / "scripts/walk_log.py")
    (repo / "scripts/ci_local.py").write_text(STUB_RUNNER)
    (repo / "Makefile").write_text(f"ROOT := $(CURDIR)\ndb-up: ;\ninclude {ROOT}/make/checks.mk\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "the pull request: its own walk_log.py, a stub runner and a Makefile")
    started = git(repo, "rev-parse", "HEAD")
    shim = tmp_path / "bin/uv"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\nshift 2\nexec {sys.executable} "$@"\n')
    shim.chmod(0o755)
    mark = tmp_path / "ran"
    run_env = {
        **ENV,
        "PATH": f"{shim.parent}{os.pathsep}{ENV['PATH']}",
        "STUB_MARK": str(mark),
        **env,
    }
    done = subprocess.run(
        ["make", "ci-local", *args], cwd=repo, capture_output=True, text=True, check=False, env=run_env
    )
    return repo, started, done, mark


@pytest.mark.parametrize(
    ("args", "env", "logged"),
    [
        ([], {"STUB_RC": "1"}, "fail"),
        ([], {"STUB_RC": "0"}, "pass"),
        (["BASE=HEAD"], {"STUB_RC": "0"}, ""),
        ([], {"STUB_RC": "0", "STUB_COMMIT": "1"}, ""),
        ([], {"STUB_RC": "1", "CI_LOCAL": "true"}, "fail"),
        (["CI_LOCAL=true"], {"STUB_RC": "1"}, "fail"),
    ],
    ids=[
        "a red run",
        "a green run",
        "a green run planned from HEAD",
        "a commit made while the run was going",
        "CI_LOCAL in the environment cannot replace the runner",
        "CI_LOCAL on the command line cannot replace the runner",
    ],
)
def test_make_ci_local_runs_the_runner_and_logs_what_it_found(
    tmp_path: Path, args: list[str], env: dict[str, str], logged: str
) -> None:
    repo, started, done, mark = make_ci_local(tmp_path, args, env)
    out = done.stdout + done.stderr
    assert mark.exists(), f"the runner did not run: {out}"
    assert (done.returncode != 0) == (env["STUB_RC"] != "0"), out
    assert lines(repo) == ([f"ci-local {started[:9]} {logged}"] if logged else []), out
