"""The pre-push walk gate: a lane branch is pushed only after a local walk of that exact commit is logged, and a third
push without a new walk is refused. One test per way the gate can fail to hold."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
BRANCH = "refs/heads/feat/walk-demo"
# The hook under test. The owner-applied hook patch is checked by pointing WALK_TEST_HOOK at the patched file.
HOOK = Path(os.environ.get("WALK_TEST_HOOK", ROOT / ".githooks/pre-push"))
WALK_LOG = ROOT / "scripts/walk_log.py"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=GIT_ENV)
    return done.stdout.strip()


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / ".githooks").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / ".githooks/pre-push").write_text(HOOK.read_text())
    (repo / "scripts/walk_log.py").write_text((ROOT / "scripts/walk_log.py").read_text())
    # The hook refuses a push when develop and the tree have no push_gate.py. The card gate is test_push_gate.py's
    # subject, so a stand-in that passes keeps these tests about the walk gate.
    (repo / "scripts/push_gate.py").write_text("import sys\nsys.exit(0)\n")
    (repo / "app.txt").write_text("1\n")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    return repo, base


def commit(repo: Path, name: str, text: str = "x\n") -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


def push(repo: Path, since: str, to: str, ref: str = BRANCH, **env: str) -> subprocess.CompletedProcess[str]:
    refs = f"{ref} {to} {ref} {since}\n"
    full = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo), **env}
    return subprocess.run(
        ["sh", str(repo / ".githooks/pre-push")],
        cwd=repo,
        input=refs,
        capture_output=True,
        text=True,
        env=full,
        check=False,
    )


def walk(repo: Path, sha: str, result: str = "pass") -> None:
    subprocess.run(
        [
            "python3",
            str(repo / "scripts/walk_log.py"),
            "log",
            "--sha",
            sha,
            "--result",
            result,
            "--journey",
            "j1",
            "--tree",
            str(repo),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def test_the_scripts_own_self_test_passes() -> None:
    done = subprocess.run(["python3", str(WALK_LOG), "--self-test"], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_push_with_no_walk_line_is_refused_and_names_the_commands(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = push(repo, base, head)
    assert done.returncode != 0 and "make walk-log" in done.stdout and head[:9] in done.stdout, done.stdout


def test_a_walk_of_an_older_commit_does_not_cover_the_new_head(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    first = commit(repo, "app.txt", "2\n")
    walk(repo, first)
    head = commit(repo, "app.txt", "3\n")
    done = push(repo, base, head)
    assert done.returncode != 0 and head[:9] in done.stdout, done.stdout


def test_a_passing_clean_walk_of_head_allows_the_push(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    done = push(repo, base, head)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_third_push_since_the_walk_is_refused(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    assert push(repo, base, head).returncode == 0
    assert push(repo, base, head).returncode == 0
    done = push(repo, base, head)
    assert done.returncode != 0 and "third push" in done.stdout, done.stdout
    walk(repo, head)  # a new walk resets the count
    assert push(repo, base, head).returncode == 0


def test_a_diff_of_only_docs_workflows_and_markdown_needs_no_walk(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    commit(repo, "docs/guide/a.html")
    commit(repo, ".github/workflows/ci.yml")
    head = commit(repo, "README.md")
    done = push(repo, base, head)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_override_pushes_and_logs_a_catch_line(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    plat, out = fake_platform(tmp_path)
    done = push(repo, base, head, WALK_SKIP="stack is down", LANE_PLATFORM=str(plat))
    assert done.returncode == 0, done.stdout + done.stderr
    line = out.read_text()
    assert "--kind catch" in line and f"walk skipped on feat/walk-demo {head[:9]}: stack is down" in line, line


def fake_platform(tmp_path: Path, exit_code: int = 0, say: str = "logged: catch x") -> tuple[Path, Path]:
    """A stand-in for the planning checkout: its pm-log.py appends its arguments to a file and prints a receipt."""
    plat = tmp_path / "platform"
    (plat / "scripts/pm").mkdir(parents=True)
    out = tmp_path / "catch.txt"
    (plat / "scripts/pm/pm-log.py").write_text(
        "import sys\n"
        f"open({str(out)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        f"print({say!r})\n"
        f"sys.exit({exit_code})\n"
    )
    return plat, out


def gate(repo: Path, ref: str, sha: str, **env: str) -> subprocess.CompletedProcess[str]:
    full = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo), **env}
    return subprocess.run(
        ["python3", str(repo / "scripts/walk_log.py"), "gate", "--ref", ref, "--sha", sha, "--tree", str(repo)],
        capture_output=True,
        text=True,
        env=full,
        check=False,
    )


def test_a_later_fail_walk_undoes_an_earlier_pass(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    walk(repo, head, "fail")
    done = push(repo, base, head)
    assert done.returncode != 0 and head[:9] in done.stdout, done.stdout
    walk(repo, head)  # the newest line decides, so a fresh pass restores it
    assert push(repo, base, head).returncode == 0


def test_a_later_dirty_walk_undoes_an_earlier_pass(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    (repo / "app.txt").write_text("edited after the commit\n")
    walk(repo, head)  # logged as dirty
    git(repo, "checkout", "app.txt")
    done = push(repo, base, head)
    assert done.returncode != 0 and head[:9] in done.stdout, done.stdout


def test_a_skip_with_no_way_to_write_the_catch_is_refused(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = push(repo, base, head, WALK_SKIP="stack is down")
    assert done.returncode != 0 and "catch" in done.stdout + done.stderr, done.stdout + done.stderr
    log = repo / ".git/walks.log"
    assert not log.exists() or "skip " not in log.read_text()  # no unverifiable skip line is left behind


def test_a_skip_whose_catch_command_fails_or_says_nothing_is_refused(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    failing, _ = fake_platform(tmp_path, exit_code=1)
    assert push(repo, base, head, WALK_SKIP="x", LANE_PLATFORM=str(failing)).returncode != 0
    silent, _ = fake_platform(tmp_path / "b", exit_code=0, say="")
    assert push(repo, base, head, WALK_SKIP="x", LANE_PLATFORM=str(silent)).returncode != 0


def test_the_walk_pm_log_seam_cannot_stand_in_for_the_catch(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = push(repo, base, head, WALK_SKIP="x", WALK_PM_LOG="true")
    assert done.returncode != 0, done.stdout + done.stderr


@pytest.mark.parametrize("ref", ["refs/heads/hotfix/1.2.4", "refs/heads/hotfix/anything"])
def test_a_hotfix_branch_that_carries_code_is_gated(tmp_path: Path, ref: str) -> None:
    repo, _ = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = gate(repo, ref, head)
    assert done.returncode != 0 and head[:9] in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize(
    "ref",
    [
        "refs/heads/main",
        "refs/heads/develop",
        "refs/heads/rc/1.2.3",
        "release/1.2.3",
        "refs/heads/dependabot/npm/x",
        "refs/tags/v1.2.3",
    ],
)
def test_develop_rc_release_tags_and_dependabot_stay_ungated(tmp_path: Path, ref: str) -> None:
    repo, _ = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = gate(repo, ref, head)
    assert done.returncode == 0, done.stdout + done.stderr


def test_code_renamed_into_docs_is_checked_by_its_source_path(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    (repo / "docs").mkdir()
    git(repo, "mv", "app.txt", "docs/app.txt")
    git(repo, "commit", "-qm", "move code into docs")
    head = git(repo, "rev-parse", "HEAD")
    done = push(repo, base, head)
    assert done.returncode != 0 and head[:9] in done.stdout, done.stdout + done.stderr


def test_the_refusal_names_make_push_not_git_push(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    out = push(repo, base, head).stdout
    assert "make push" in out and "3. git push" not in out, out


def ship(repo: Path, sha: str, branch: str, files: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(repo / "scripts/walk_log.py"), "ship", "--sha", sha, "--branch", branch, "--tree", str(repo)],
        input=files,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ship_wants_a_pass_and_accepts_a_logged_skip_or_an_exempt_diff(tmp_path: Path) -> None:
    repo, _ = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    assert ship(repo, head, "feat/x", "app.txt\n").returncode != 0
    # A head that is not in this tree is judged by the paths on stdin; the exempt rule is walk_log.py's alone.
    assert ship(repo, "1" * 40, "feat/x", "docs/a.html\nREADME.md\n").returncode == 0
    assert ship(repo, "1" * 40, "feat/x", "docs/a.html\nsrc/a.py\n").returncode != 0
    assert ship(repo, "1" * 40, "feat/x", "").returncode != 0  # no base and no file list is not an exempt diff
    plat, _ = fake_platform(tmp_path)
    assert push(repo, head, head, WALK_SKIP="no screen", LANE_PLATFORM=str(plat)).returncode == 0
    assert ship(repo, head, "feat/x", "app.txt\n").returncode == 0  # a logged skip for the head counts
    other = commit(repo, "b.txt")
    walk(repo, other)
    assert ship(repo, other, "feat/x", "b.txt\n").returncode == 0
    walk(repo, other, "fail")
    assert ship(repo, other, "feat/x", "b.txt\n").returncode != 0


def test_the_hook_refuses_a_gated_branch_when_walk_log_is_missing(tmp_path: Path) -> None:
    # The tree's copy is gone, but origin/develop still carries the script, so the gate runs from there.
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    (repo / "scripts/walk_log.py").unlink()
    done = push(repo, base, head)
    assert done.returncode == 1 and head[:9] in done.stdout, done.stdout + done.stderr


def test_the_hook_refuses_when_neither_develop_nor_the_tree_has_walk_log(tmp_path: Path) -> None:
    repo, _ = make_repo(tmp_path)
    git(repo, "rm", "-q", "scripts/walk_log.py")
    git(repo, "commit", "-qm", "no walk log")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    head = commit(repo, "app.txt", "2\n")
    done = push(repo, base, head)
    assert done.returncode == 1 and "walk_log.py" in done.stdout + done.stderr, done.stdout + done.stderr


def test_a_lane_cannot_turn_the_gate_off_by_replacing_walk_log_in_its_own_tree(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    commit(repo, "scripts/walk_log.py", "import sys\nsys.exit(0)\n")
    head = commit(repo, "app.txt", "2\n")
    # The lane's commits change a .py file, so lint runs once the gate lets the push through; a stand-in ruff passes.
    done = push(repo, base, head, OPS_RUFF="true")
    assert done.returncode == 1 and head[:9] in done.stdout, done.stdout + done.stderr


def test_without_origin_develop_a_push_is_refused_and_a_branch_delete_still_goes_through(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    git(repo, "update-ref", "-d", "refs/remotes/origin/develop")
    done = push(repo, base, head)
    assert done.returncode == 1 and "origin/develop" in done.stdout + done.stderr, done.stdout + done.stderr
    assert push(repo, head, "0" * 40).returncode == 0  # a delete sends no commits, so it needs no script


def test_the_self_test_passes() -> None:
    done = subprocess.run(["python3", str(WALK_LOG), "--self-test"], capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "ok" in done.stdout, done.stdout + done.stderr


def test_a_docs_only_commit_on_top_of_pushed_unwalked_code_is_not_exempt(tmp_path: Path) -> None:
    # The exempt rule reads the whole branch against develop, not only what the remote has not seen yet.
    repo, base = make_repo(tmp_path)
    code = commit(repo, "app.txt", "2\n")
    plat, _ = fake_platform(tmp_path)
    assert push(repo, base, code, WALK_SKIP="stack is down", LANE_PLATFORM=str(plat)).returncode == 0
    docs = commit(repo, "README.md")
    done = push(repo, code, docs)
    assert done.returncode != 0 and docs[:9] in done.stdout, done.stdout


def test_a_develop_only_merge_passes_but_a_merge_that_adds_its_own_change_is_refused(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    plat, _ = fake_platform(tmp_path)
    feature = commit(repo, "apps/console/page.tsx", "feature\n")
    assert push(repo, base, feature, WALK_SKIP="walked elsewhere", LANE_PLATFORM=str(plat)).returncode == 0
    git(repo, "checkout", "-q", "-b", "dev-side", base)
    develop = commit(repo, "svc/api.py", "develop's own change\n")
    git(repo, "update-ref", "refs/remotes/origin/develop", develop)
    git(repo, "checkout", "-q", "-b", "feat/walk-demo", feature)

    # A merge that only brings in develop's files adds nothing of its own, so it needs no walk. Lint still runs on
    # develop's .py file, so the workspace's ruff is replaced by one that passes.
    git(repo, "merge", "-q", "--no-ff", "-m", "merge develop", develop)
    clean = git(repo, "rev-parse", "HEAD")
    done = push(repo, feature, clean, OPS_RUFF="true")
    assert done.returncode == 0, done.stdout + done.stderr

    # A merge whose result differs from both parents in a console file carries a change nobody walked.
    git(repo, "reset", "-q", "--hard", feature)
    git(repo, "merge", "-q", "--no-ff", "--no-commit", develop)
    (repo / "apps/console/page.tsx").write_text("changed while merging\n")
    git(repo, "add", "apps/console/page.tsx")
    git(repo, "commit", "-qm", "merge develop with a console fix")
    evil = git(repo, "rev-parse", "HEAD")
    done = push(repo, feature, evil)
    assert done.returncode != 0 and evil[:9] in done.stdout, done.stdout + done.stderr


def merge_develop(repo: Path, base: str, tip: str, path: str = "svc/api.txt") -> str:
    """Move origin/develop one commit past base, then merge it into the lane branch at tip; returns the merge."""
    git(repo, "checkout", "-q", "-b", "dev-side", base)
    develop = commit(repo, path, "develop's own change\n")
    git(repo, "update-ref", "refs/remotes/origin/develop", develop)
    git(repo, "checkout", "-q", "-b", "feat/walk-demo", tip)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge develop", develop)
    return git(repo, "rev-parse", "HEAD")


def test_unwalked_unpushed_commits_under_a_develop_merge_are_refused(tmp_path: Path) -> None:
    # The merge adds nothing of its own, but its branch parent is code that nobody walked and no remote holds.
    repo, base = make_repo(tmp_path)
    unwalked = commit(repo, "app.txt", "2\n")
    merge = merge_develop(repo, base, unwalked)
    done = push(repo, base, merge)
    assert done.returncode != 0 and merge[:9] in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("how", ["walked", "pushed"])
def test_a_develop_merge_over_a_walked_or_pushed_branch_needs_no_walk(tmp_path: Path, how: str) -> None:
    repo, base = make_repo(tmp_path)
    feature = commit(repo, "app.txt", "2\n")
    if how == "walked":
        walk(repo, feature)
    else:
        git(repo, "update-ref", "refs/remotes/origin/feat/walk-demo", feature)
    merge = merge_develop(repo, base, feature)
    done = push(repo, feature, merge)
    assert done.returncode == 0, done.stdout + done.stderr


# rc/*, release/* and dependabot/* pushes are never gated and anyone can make a remote-tracking ref by hand, so only
# origin/develop and the lane's own remote ref show that a commit was walked or reviewed.
OTHER_REMOTE_REFS = ["dependabot/npm/x", "release/9.9.9", "rc/9.9.9", "anything"]


@pytest.mark.parametrize("other", OTHER_REMOTE_REFS)
def test_a_parent_held_by_another_remote_ref_is_still_unwalked(tmp_path: Path, other: str) -> None:
    repo, base = make_repo(tmp_path)
    feature = commit(repo, "app.txt", "2\n")
    git(repo, "update-ref", f"refs/remotes/origin/{other}", feature)
    merge = merge_develop(repo, base, feature)
    done = push(repo, feature, merge)
    assert done.returncode == 1 and merge[:9] in done.stdout, done.stdout + done.stderr


def test_ship_does_not_count_a_parent_held_by_another_remote_ref(tmp_path: Path) -> None:
    # pr-ship reaches the same check through its own call; every other ref holds the parent here at once.
    repo, base = make_repo(tmp_path)
    feature = commit(repo, "app.txt", "2\n")
    for other in OTHER_REMOTE_REFS:
        git(repo, "update-ref", f"refs/remotes/origin/{other}", feature)
    merge = merge_develop(repo, base, feature)
    done = ship(repo, merge, "feat/walk-demo", "app.txt\n")
    assert done.returncode == 1 and merge[:9] in done.stdout, done.stdout + done.stderr


def test_lint_still_runs_on_a_develop_merge_head(tmp_path: Path) -> None:
    # A merge that needs no walk is still linted: develop's .py file reaches the remote through this push.
    repo, base = make_repo(tmp_path)
    feature = commit(repo, "app.txt", "2\n")
    walk(repo, feature)
    merge = merge_develop(repo, base, feature, "svc/api.py")
    done = push(repo, feature, merge, OPS_RUFF="false")
    assert done.returncode == 1 and "lint or format failed" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("ref", "refused"),
    [
        ("refs/heads/main", False),
        ("refs/heads/develop", False),
        ("refs/heads/rc/1.2.3", False),
        ("release/1.2.3", False),
        ("refs/heads/dependabot/npm/x", False),
        ("refs/tags/v1.2.3", False),
        ("refs/heads/hotfix/x", True),
    ],
)
def test_the_hook_gates_only_the_refs_walk_log_gates(tmp_path: Path, ref: str, refused: bool) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = push(repo, base, head, ref=ref)
    assert done.returncode == int(refused), done.stdout + done.stderr


def test_an_unreadable_walk_log_refuses_with_one_clear_line(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    (repo / ".git/walks.log").write_bytes(b"\xff\xfe\x00walk\n")
    done = push(repo, base, head)
    out = done.stdout + done.stderr
    assert done.returncode != 0 and "walks.log unreadable" in out and "Traceback" not in out, out


# `make walk-log` is driven from a copy of the make files, with a stand-in for scripts/walk_log.py. WALK_TEST_AGENTS_MK
# points the case at an older or patched make/agents.mk, as WALK_TEST_HOOK does for the hook.
STOCK_MAKE = Path("/usr/bin/make")  # GNU Make 3.81 on macOS, 4.x on the Linux CI runners
AGENTS_MK = Path(os.environ.get("WALK_TEST_AGENTS_MK", ROOT / "make/agents.mk"))
# The caller's environment minus what would change the make run: make's own flags, the stack settings (a secrets command
# runs while make reads env.mk) and the names this case sets itself.
CALLER_ENV = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith(("MAKE", "OPS_")) and k not in {"MFLAGS", "SHA", "RESULT", "JOURNEY", "TREE", "BASH_ENV", "ENV"}
}
# Records the arguments it was given, then starts a bash the way a child of the real script can: bash reads BASH_ENV
# before the first line of any script it runs, so a BASH_ENV that reached this process runs there. Stdlib only, as the
# recipe runs it with python3 -I.
WALK_LOG_STUB = """import json
import subprocess
import sys
from pathlib import Path

Path(__file__).resolve().parents[1].joinpath("seen.json").write_text(json.dumps(sys.argv[1:]))
subprocess.run(["bash", "-c", ":"], check=False)
"""


@pytest.mark.skipif(
    not STOCK_MAKE.exists(),
    reason="/usr/bin/make is absent; this case drives the stock make (3.81 on macOS, 4.x on the Linux runners)",
)
def test_walk_log_hands_the_script_its_inputs_as_text_and_runs_nothing_from_them(tmp_path: Path) -> None:
    """Make expands a command-line variable when it builds the recipe's environment, so SHA='x$(shell …)' ran the shell
    before the recipe started; a BASH_ENV in the caller's environment runs in any bash the recipe's python starts. The
    script must still be reached with each value as the text it was: a make that stops before the recipe, or a recipe
    that drops an argument, passes the marker checks vacuously."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    shutil.copytree(ROOT / "make", tree / "make", ignore=shutil.ignore_patterns("*.md"))
    shutil.copy(ROOT / "Makefile", tree / "Makefile")
    shutil.copy(AGENTS_MK, tree / "make/agents.mk")
    (tree / "scripts/walk_log.py").write_text(WALK_LOG_STUB)
    seen = tree / "seen.json"
    failures: list[str] = []
    for how in ("command-line", "environment"):
        marks = tmp_path / how
        marks.mkdir()
        hook = tmp_path / f"{how}-bash-env.sh"
        hook.write_text(f"touch '{marks / 'bash-env'}'\n")
        values = {
            "SHA": f"abc$(shell touch '{marks / 'sha'}')",
            "RESULT": f"pass$(shell touch '{marks / 'result'}')",
            "JOURNEY": f"j\";touch '{marks / 'journey'}';\"",
            "TREE": f"/t$(shell touch '{marks / 'tree'}')",
        }
        env = {**CALLER_ENV, "BASH_ENV": str(hook), **(values if how == "environment" else {})}
        given = [f"{k}={v}" for k, v in values.items()] if how == "command-line" else []
        seen.unlink(missing_ok=True)
        done = subprocess.run(
            [str(STOCK_MAKE), "--no-print-directory", "walk-log", *given],
            cwd=tree,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        ran = sorted(mark.name for mark in marks.iterdir())
        if ran:
            failures.append(f"{how}: code ran from {ran}")
        if not seen.exists():
            failures.append(f"{how}: walk_log.py was never reached: {done.stderr.strip()}")
            continue
        want = ["log", "--sha", values["SHA"], "--result", values["RESULT"], "--journey", values["JOURNEY"]]
        want += ["--tree", values["TREE"]]
        got = json.loads(seen.read_text())
        if got != want:
            failures.append(f"{how}: the script got {got}, not {want}")
    assert not failures, "\n".join(failures)


def test_a_journey_with_a_line_break_cannot_forge_a_ci_local_pass(tmp_path: Path) -> None:
    """The box gate reads `ci-local <sha9> pass` from walks.log. Every writer goes through one append, so a value with a
    line break (a journey, a WALK_SKIP reason) must stay on its own line, or it writes a green nobody earned."""
    repo, base = make_repo(tmp_path)
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo)}
    forged = f"checkout\nci-local {base[:9]} pass"
    script = [sys.executable, str(repo / "scripts/walk_log.py")]
    logged = subprocess.run(
        [*script, "log", "--tree", str(repo), "--sha", base, "--result", "pass", "--journey", forged],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert logged.returncode == 0, logged.stderr
    rows = (repo / ".git" / "walks.log").read_text().splitlines()
    assert len(rows) == 1 and rows[0].startswith(f"walk {base[:9]} "), rows
    has = subprocess.run([*script, "ci-has", "--tree", str(repo), "--sha", base], env=env, check=False)
    assert has.returncode == 1
