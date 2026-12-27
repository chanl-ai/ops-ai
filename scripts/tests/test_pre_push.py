"""The pre-push lint reads what is pushed, not the working tree: another builder's unfinished file with a lint error
must not block a push of clean commits, and a lint error in a pushed commit must."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUFF = str(ROOT / ".venv/bin/ruff")
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=GIT_ENV)
    return done.stdout.strip()


def push(repo: Path, since: str, to: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    refs = f"refs/heads/main {to} refs/heads/main {since}\n"
    env = {"PATH": "/usr/bin:/bin", "OPS_RUFF": RUFF, "HOME": str(repo), "OPS_FULL_HOOK": "1", **(extra or {})}
    return subprocess.run(
        ["sh", str(repo / ".githooks/pre-push")],
        cwd=repo,
        input=refs,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / ".githooks").mkdir(parents=True)
    (repo / ".githooks/pre-push").write_text((ROOT / ".githooks/pre-push").read_text())
    (repo / "pyproject.toml").write_text('[tool.ruff]\nline-length = 100\n[tool.ruff.lint]\nselect = ["E", "I"]\n')
    (repo / "ok.py").write_text("x = 1\n")
    # The hook runs origin/develop's walk_log.py, and refuses a push when develop has none, so the base commit carries
    # the script and is origin/develop. The push gate's copy is what the hook falls back to while develop has none.
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts/push_gate.py").write_text((ROOT / "scripts/push_gate.py").read_text())
    (repo / "scripts/walk_log.py").write_text((ROOT / "scripts/walk_log.py").read_text())
    (repo / "scripts/hook-uv-shim.sh").write_text((ROOT / "scripts/hook-uv-shim.sh").read_text())
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    return repo, base


def test_first_party_import_next_to_a_third_party_one_in_order_pushes_cleanly(tmp_path: Path) -> None:
    # Ruff classifies an import as first party from the package folders on disk, so linting only the changed files
    # reported I001 on correctly sorted imports.
    repo, base = make_repo(tmp_path)
    (repo / "mypkg").mkdir()
    (repo / "mypkg/__init__.py").write_text("")
    (repo / "mypkg/core.py").write_text("y = 1\n")
    (repo / "mod.py").write_text("import yaml\n\nimport mypkg\n\nprint(yaml, mypkg)\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first party")
    # Only mod.py changes after this base, so mypkg is absent from the changed files.
    base = git(repo, "rev-parse", "HEAD")
    (repo / "mod.py").write_text("import yaml\n\nimport mypkg\n\nprint(yaml, mypkg, 2)\n")
    git(repo, "commit", "-qam", "touch mod")
    done = push(repo, base, git(repo, "rev-parse", "HEAD"))
    assert done.returncode == 0, done.stdout + done.stderr


def test_an_uncommitted_lint_error_in_the_tree_does_not_block(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    (repo / "ok.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "clean")
    (repo / "ok.py").write_text("import os,sys\n")
    done = push(repo, base, git(repo, "rev-parse", "HEAD"))
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_lint_error_in_a_pushed_commit_blocks_the_push(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    (repo / "bad.py").write_text("import os,sys\n")
    git(repo, "add", "bad.py")
    git(repo, "commit", "-qm", "bad")
    # The working tree is fixed after the commit, which the old hook would have read.
    (repo / "bad.py").write_text("x = 1\n")
    done = push(repo, base, git(repo, "rev-parse", "HEAD"))
    assert done.returncode != 0 and "pushed files" in done.stdout, done.stdout + done.stderr


def test_a_real_push_runs_the_trees_hook_and_skips_an_unfinished_change_to_a_pushed_file(tmp_path: Path) -> None:
    # The installed hook was a copy made when hooks were last installed, so a fix to .githooks/pre-push never ran
    # until someone reinstalled. Installed while the tree's hook is still a stub that refuses every push, then given
    # the real hook: a push of clean commits passes although the same file carries an unfinished lint error.
    repo, _ = make_repo(tmp_path)
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts/install-hooks.sh").write_text((ROOT / "scripts/install-hooks.sh").read_text())
    real = (repo / ".githooks/pre-push").read_text()
    (repo / ".githooks/pre-push").write_text("#!/bin/sh\n# ops-ai hook: an old copy\necho old hook ran; exit 1\n")
    for hook in ("pre-commit", "commit-msg"):
        (repo / f".githooks/{hook}").write_text("#!/bin/sh\nexit 0\n")
    subprocess.run(["sh", "scripts/install-hooks.sh"], cwd=repo, check=True, env={**GIT_ENV, "PATH": "/usr/bin:/bin"})
    (repo / ".githooks/pre-push").write_text(real)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "hooks")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    env = {**GIT_ENV, "PATH": "/usr/bin:/bin", "OPS_RUFF": RUFF, "HOME": str(repo)}

    def real_push() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "push", "-q", "origin", "HEAD:main"], cwd=repo, capture_output=True, text=True, env=env, check=False
        )

    assert real_push().returncode == 0
    (repo / "ok.py").write_text("x = 3\n")
    git(repo, "commit", "-qam", "clean change")
    (repo / "ok.py").write_text("import os,sys\n" + "x = " + "1" * 200 + "\n")
    done = real_push()
    assert done.returncode == 0, done.stdout + done.stderr
    (repo / "ok.py").write_text("x = 4\n")
    (repo / "bad.py").write_text("import os,sys\n")
    git(repo, "add", "bad.py", "ok.py")
    git(repo, "commit", "-qm", "bad")
    done = real_push()
    assert done.returncode != 0 and "pushed files" in done.stdout + done.stderr, done.stdout + done.stderr


# What a real `uv run` does to a workspace checkout, minus the shared environment: it syncs the project's .venv (a lane
# worktree's is a link to the main checkout's), pointing the editable install at the project, then runs the command with
# that .venv's bin first on PATH. Any other uv command does nothing here.
FAKE_UV = """#!/bin/sh
[ "$1" = run ] || exit 0
shift
project=$PWD
while [ $# -gt 0 ]; do
  case $1 in
    --quiet) shift ;;
    --project) project=$2; shift 2 ;;
    *) break ;;
  esac
done
mkdir -p "$project/.venv"
printf '%s\\n' "$project" > "$project/.venv/editable.pth"
PATH="$project/.venv/bin:$PATH" exec "$@"
"""


def lane_worktree(tmp_path: Path) -> tuple[Path, str, Path, Path]:
    """A repo whose .venv links to another checkout's, as a lane worktree's does. Returns the repo, its base, that
    checkout's editable-install file (naming the checkout) and the checkout."""
    repo, base = make_repo(tmp_path)
    other = tmp_path / "other-checkout"
    (other / ".venv/bin").mkdir(parents=True)
    (other / ".venv/bin/ruff").symlink_to(RUFF)
    pth = other / ".venv/editable.pth"
    pth.write_text(f"{other}\n")
    (repo / ".venv").symlink_to(other / ".venv")
    return repo, base, pth, other


def push_with_default_lint(repo: Path, tmp_path: Path, since: str) -> subprocess.CompletedProcess[str]:
    """Pushes HEAD through the hook with no OPS_RUFF, so it picks its own lint command, and a fake uv first on PATH."""
    fake = tmp_path / "fake-bin"
    fake.mkdir(exist_ok=True)
    (fake / "uv").write_text(FAKE_UV)
    (fake / "uv").chmod(0o755)
    refs = f"refs/heads/main {git(repo, 'rev-parse', 'HEAD')} refs/heads/main {since}\n"
    env = {"PATH": f"{fake}:/usr/bin:/bin", "HOME": str(repo)}
    return subprocess.run(
        ["sh", str(repo / ".githooks/pre-push")],
        cwd=repo,
        input=refs,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_a_push_from_a_lane_worktree_never_repoints_the_checkout_it_shares_a_venv_with(tmp_path: Path) -> None:
    # The hook ran `uv run --project <worktree> ruff`: uv synced the shared .venv and pointed every editable install at
    # the worktree, so the main checkout and every other lane imported this lane's sources until someone synced again.
    repo, base, pth, other = lane_worktree(tmp_path)
    (repo / "ok.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "clean")
    done = push_with_default_lint(repo, tmp_path, base)
    assert done.returncode == 0, done.stdout + done.stderr
    assert pth.read_text() == f"{other}\n", f"the push pointed the shared editable install at {pth.read_text().strip()}"


def test_a_lint_error_is_refused_from_a_branch_cut_before_the_uv_stand_in_script_existed(tmp_path: Path) -> None:
    # The hook is origin/develop's copy and reads the stand-in script from there too, as it does the gate scripts, so a
    # branch whose tree lacks the script still lints, through the same stand-in, and still reaches ruff.
    repo, base, pth, other = lane_worktree(tmp_path)
    (repo / "bad.py").write_text("import os,sys\n")
    git(repo, "add", "bad.py")
    git(repo, "rm", "-q", "scripts/hook-uv-shim.sh")
    git(repo, "commit", "-qm", "bad")
    done = push_with_default_lint(repo, tmp_path, base)
    assert done.returncode != 0 and "pushed files" in done.stdout + done.stderr, done.stdout + done.stderr
    assert pth.read_text() == f"{other}\n", f"the push pointed the shared editable install at {pth.read_text().strip()}"


@pytest.mark.parametrize(
    "script",
    ["#!/bin/sh\nexit 1\n", "#!/bin/sh\nexit 0\n"],
    ids=["the script fails", "the script writes no uv"],
)
def test_a_stand_in_that_cannot_be_written_refuses_the_push_and_never_falls_back_to_real_uv(
    tmp_path: Path, script: str
) -> None:
    # With no stand-in first on PATH, `uv run ruff` is the real uv, which syncs the shared .venv to the lane: the very
    # thing the stand-in exists to stop. A push that cannot get one is refused instead.
    repo, _base, pth, other = lane_worktree(tmp_path)
    (repo / "scripts/hook-uv-shim.sh").write_text(script)
    git(repo, "commit", "-qam", "a stand-in script that does not work")
    git(repo, "update-ref", "refs/remotes/origin/develop", git(repo, "rev-parse", "HEAD"))
    since = git(repo, "rev-parse", "HEAD")
    (repo / "ok.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "clean")
    done = push_with_default_lint(repo, tmp_path, since)
    assert done.returncode != 0 and "uv stand-in" in done.stdout + done.stderr, done.stdout + done.stderr
    assert pth.read_text() == f"{other}\n", f"the push pointed the shared editable install at {pth.read_text().strip()}"


ZERO = "0" * 40


def console_push(repo: Path, tmp_path: Path, local: str, _since: str) -> tuple[int, str, bool]:
    """Pushes `local` as a new branch through the hook with a `node` that records that the console suite ran and fails;
    returns the exit status, the output and whether the suite ran."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    ran = tmp_path / "suite-ran"
    # Installed dependencies are present, so the hook gets as far as running the suite.
    (repo / "node_modules").mkdir(exist_ok=True)
    (repo / "apps/console/node_modules").mkdir(parents=True, exist_ok=True)
    (bin_dir / "node").write_text(f"#!/bin/sh\ntouch {ran}\nexit 1\n")
    (bin_dir / "node").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "OPS_RUFF": RUFF, "HOME": str(repo), "OPS_FULL_HOOK": "1"}
    done = subprocess.run(
        ["sh", str(repo / ".githooks/pre-push"), "origin"],
        cwd=repo,
        input=f"refs/heads/rc/1.0.0 {local} refs/heads/rc/1.0.0 {ZERO}\n",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr, ran.exists()


def console_repo(tmp_path: Path, change: str) -> tuple[Path, str, str]:
    """A repo whose origin/develop is the base and whose origin/feat/console holds one console change on top of it."""
    repo, base = make_repo(tmp_path)
    (repo / "apps/console/src").mkdir(parents=True)
    (repo / "apps/console/src/a.ts").write_text("export const a = 1\n")
    (repo / "bad.py").write_text(change)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "console change")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/feat/console", head)
    return repo, base, head


def test_a_new_branch_at_a_commit_the_remote_has_skips_the_console_suite(tmp_path: Path) -> None:
    repo, _, head = console_repo(tmp_path, "x = 1\n")
    status, out, ran = console_push(repo, tmp_path, head, head)
    assert (status, ran) == (0, False) and "already on origin" in out, out


def test_a_commit_the_remote_lacks_runs_the_console_suite(tmp_path: Path) -> None:
    repo, _, head = console_repo(tmp_path, "x = 1\n")
    (repo / "apps/console/src/a.ts").write_text("export const a = 2\n")
    git(repo, "commit", "-qam", "one new commit")
    status, out, ran = console_push(repo, tmp_path, git(repo, "rev-parse", "HEAD"), head)
    assert (status, ran) == (1, True) and "console unit suite failed" in out, out


def test_commits_the_remote_has_are_still_linted(tmp_path: Path) -> None:
    repo, base, head = console_repo(tmp_path, "import os,sys\n")
    status, out, ran = console_push(repo, tmp_path, head, base)
    assert (status, ran) == (1, False) and "pushed files" in out, out


def test_a_console_push_from_a_worktree_without_node_modules_names_the_missing_install(tmp_path: Path) -> None:
    # A bare "test failed" from node --test reads as a real red suite; the hook must name the missing install instead.
    repo, base = make_repo(tmp_path)
    (repo / "apps/console/src").mkdir(parents=True)
    (repo / "apps/console/src/a.ts").write_text("export const a = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "console change")
    done = push(repo, base, git(repo, "rev-parse", "HEAD"))
    out = done.stdout + done.stderr
    assert done.returncode != 0 and "pre-push: this worktree has no node_modules" in out and "pnpm install" in out, out
    assert "console unit suite failed" not in out, out


def push_to(repo: Path, since: str, to: str, branch: str) -> subprocess.CompletedProcess[str]:
    refs = f"refs/heads/x {to} refs/heads/{branch} {since}\n"
    # A card with an approved plan and review, so these cases test the branch name and not the push gate.
    fake_cl = repo.parent / "cl"
    fake_cl.write_text(
        '#!/bin/sh\necho \'{"data": {"plan": {"approvedBy": "a"}, "events": [{"action": "review-approve"}]}}\'\n'
    )
    fake_cl.chmod(0o755)
    git(repo, "config", f"branch.{branch}.card", "c-1")
    env = {"PATH": "/usr/bin:/bin", "OPS_RUFF": RUFF, "HOME": str(repo), "OPS_CL": str(fake_cl), "PUSH_GATE_TEST": "1"}
    return subprocess.run(
        ["sh", str(repo / ".githooks/pre-push")],
        cwd=repo,
        input=refs,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def walked(repo: Path, sha: str) -> None:
    """Logs a clean passing walk of `sha` in the store the hook's walk gate reads (scripts/walk_log.py names the line
    format), so a test of the branch-name and card checks is not stopped earlier by the walk gate."""
    common = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    with (common / "walks.log").open("a") as f:
        f.write(f"walk {sha[:9]} clean pass test\n")


def test_a_remote_branch_named_for_the_process_is_refused_and_a_named_change_pushes(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    refused = [push_to(repo, base, base, b) for b in ("lane/ui", "fix/console-fixes", "feat/Agents-Page", "wip")]
    assert all(r.returncode == 1 and "must be <type>/<scope>" in r.stdout for r in refused), [r.stdout for r in refused]
    # A head equal to origin/develop has an empty diff, which the push gate reads as a stale origin/develop; a document
    # is a change that needs neither a card nor a walk.
    (repo / "docs").mkdir()
    (repo / "docs/note.md").write_text("a note\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "note")
    ok = push_to(repo, base, git(repo, "rev-parse", "HEAD"), "fix/console-slash-skill-chip")
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_an_rc_pointer_and_a_hotfix_branch_push_under_their_own_names(tmp_path: Path) -> None:
    # rc/1.2.1, release/1.2.1 and hotfix/<what> do not follow <type>/<scope>-<what>; a hotfix is named for its fix. A
    # release or rc name is only a version: release/next is refused like any other badly named branch.
    repo, base = make_repo(tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    (repo / "ok.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "fix")  # a hotfix needs a diff from develop to be judged
    head = git(repo, "rev-parse", "HEAD")
    walked(repo, head)  # the walk gate still gates hotfix/* (scripts/walk_log.py); the names are what is tested here
    ok = [push_to(repo, base, head, b) for b in ("rc/1.2.1", "release/1.2.1", "hotfix/login-loop", "hotfix/1.2.2")]
    assert all(r.returncode == 0 for r in ok), [r.stdout + r.stderr for r in ok]
    assert all(push_to(repo, base, head, b).returncode == 1 for b in ("hotfixes/login", "release/next", "rc/next"))


def test_a_hotfix_push_with_no_card_and_no_plan_passes_even_on_a_rule_file(tmp_path: Path) -> None:
    # A rule file keeps the card gate on every other branch; a same-day hotfix is never blocked by it.
    repo, base = make_repo(tmp_path)
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts/push_gate.py").write_text("x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "fix")
    head = git(repo, "rev-parse", "HEAD")
    walked(repo, head)  # the walk gate still gates hotfix/*; this test is about the card gate
    no_cl = repo.parent / "cl-none"
    no_cl.write_text("#!/bin/sh\nexit 1\n")
    no_cl.chmod(0o755)
    env = {"PATH": "/usr/bin:/bin", "OPS_RUFF": RUFF, "HOME": str(repo), "OPS_CL": str(no_cl), "PUSH_GATE_TEST": "1"}
    refs = f"refs/heads/x {head} refs/heads/hotfix/login-loop {base}\n"
    done = subprocess.run(
        ["sh", str(repo / ".githooks/pre-push")],
        cwd=repo,
        input=refs,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


# A stand-in for `make checks-push`: what it runs is proven in test_checks_push.py. This one fails as that does, on a
# pushed file holding PLANTED, and fails when the hook did not put the uv stand-in first on PATH.
CHECKS_MAKEFILE = """checks-push:
\t@if grep -q PLANTED $$(cat $(CHECKS_PUSH_FILES)); then echo "checks-push: failed: known-traps "; exit 1; fi
\t@case "$$(command -v uv)" in */.bin/uv) ;; *) echo "uv is not the stand-in"; exit 1 ;; esac
\t@echo "checks-push: ran known-traps"
"""


def checks_repo(tmp_path: Path, script: str = "reads CHECKS_PUSH_FILES") -> tuple[Path, str]:
    repo, _ = make_repo(tmp_path)
    if (ROOT / "scripts/hook-checks.sh").exists():
        (repo / "scripts/hook-checks.sh").write_text((ROOT / "scripts/hook-checks.sh").read_text())
    (repo / "scripts/checks_push.py").write_text(f"# {script}\n")
    (repo / "make").mkdir()
    (repo / "make/checks.mk").write_text(CHECKS_MAKEFILE)
    (repo / "Makefile").write_text("include make/checks.mk\n")
    (repo / ".venv/bin").mkdir(parents=True)
    for tool in ("ruff", "python"):
        (repo / ".venv/bin" / tool).symlink_to(ROOT / ".venv/bin" / tool)
    git(repo, "add", "scripts", "make", "Makefile")
    git(repo, "commit", "-qm", "the checks")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    return repo, base


def tools(repo: Path) -> dict[str, str]:
    """uv and node as a developer's machine has them; the hook needs only that they are found."""
    bin_dir = repo.parent / "tools"
    bin_dir.mkdir(exist_ok=True)
    for name in ("uv", "node"):
        (bin_dir / name).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / name).chmod(0o755)
    return {"PATH": f"{bin_dir}:/usr/bin:/bin"}


def push_note(
    repo: Path, base: str, text: str, message: str, extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    (repo / "note.md").write_text(text)
    git(repo, "add", "note.md")
    git(repo, "commit", "-qm", message)
    return push(repo, base, git(repo, "rev-parse", "HEAD"), {**tools(repo), **(extra or {})})


def test_a_push_that_fails_a_quick_check_is_refused_and_a_clean_one_goes_through(tmp_path: Path) -> None:
    repo, base = checks_repo(tmp_path)
    done = push_note(repo, base, "PLANTED\n", "a note")
    assert done.returncode != 0, done.stdout + done.stderr
    assert "checks-push: failed: known-traps" in done.stdout, done.stdout
    assert push_note(repo, git(repo, "rev-parse", "HEAD"), "fine\n", "another note").returncode == 0


def test_a_checkpoint_push_reports_a_red_quick_check_and_goes_on(tmp_path: Path) -> None:
    repo, base = checks_repo(tmp_path)
    done = push_note(repo, base, "PLANTED\n", "wip [skip ci]")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "checkpoint push, so it goes on" in done.stdout, done.stdout


def test_make_flags_handed_down_by_make_push_do_not_turn_a_red_check_green(tmp_path: Path) -> None:
    """`make push` runs git, and so this hook, inside a make recipe, which hands its own MAKEFLAGS down: with `i`
    (ignore errors) the inner make exits 0 whatever failed."""
    repo, base = checks_repo(tmp_path)
    done = push_note(repo, base, "PLANTED\n", "a note", extra={"MAKEFLAGS": "i"})
    assert done.returncode != 0 and "known-traps" in done.stdout, done.stdout + done.stderr


def test_a_tree_with_no_environment_pushes_and_says_what_it_skipped(tmp_path: Path) -> None:
    repo, base = checks_repo(tmp_path)
    (repo / ".venv/bin/ruff").unlink()
    done = push_note(repo, base, "PLANTED\n", "a note", extra={"OPS_RUFF": ""})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "SKIPPED lint, format and the quick checks" in done.stdout and ".venv" in done.stdout, done.stdout


def test_a_reader_page_push_from_a_tree_without_the_docs_app_says_the_page_check_was_skipped(tmp_path: Path) -> None:
    repo, _ = checks_repo(tmp_path)
    base = committed(repo, "config/docs-public-paths.txt", "page ^docs/guide/\n", "the page list")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    head = committed(repo, "docs/guide/start.md", "fine\n", "a page")
    done = push(repo, base, head, tools(repo))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "SKIPPED the reader-page check" in done.stdout and "apps/docs" in done.stdout, done.stdout


def test_the_type_checker_in_the_export_resolves_first_party_code_to_the_export(tmp_path: Path) -> None:
    """The shared venv's installs read the working tree, so without this a type check of the pushed commit reads other
    code and reports names as not exported."""
    seen = """checks-push:
\t@grep -q 'root = "services/s", extraPaths = \\["packages/p/src", ' pyproject.toml
\t@grep -q 'root = ".", extraPaths = \\["packages/p/src", ' pyproject.toml
\t@echo "checks-push: ran nothing"
"""
    repo, _ = checks_repo(tmp_path)
    (repo / "make/checks.mk").write_text(seen)
    (repo / "packages/p/src").mkdir(parents=True)
    (repo / "packages/p/src/p.py").write_text("x = 1\n")
    (repo / "pyproject.toml").write_text(
        '[tool.pyright]\nexecutionEnvironments = [\n    { root = "services/s", extraPaths = ["services/s"] },\n'
        '    { root = "." },\n]\n'
    )
    git(repo, "add", "make", "packages", "pyproject.toml")
    git(repo, "commit", "-qm", "a package")
    base = git(repo, "rev-parse", "HEAD")
    done = push_note(repo, base, "fine\n", "a note")
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_branch_cut_before_the_quick_checks_still_pushes(tmp_path: Path) -> None:
    repo, base = checks_repo(tmp_path, "an older one")
    done = push_note(repo, base, "PLANTED\n", "a note")
    assert done.returncode == 0 and "no make checks-push that reads" in done.stdout, done.stdout + done.stderr


def committed(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def with_checks(tmp_path: Path, recipe: str) -> tuple[Path, str]:
    """checks_repo with another stand-in target, on origin/develop."""
    repo, _ = checks_repo(tmp_path)
    base = committed(repo, "make/checks.mk", f"checks-push:\n\t{recipe}\n", "other checks")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    return repo, base


def test_an_interrupted_push_leaves_no_copy_of_the_commit_behind(tmp_path: Path) -> None:
    repo, base = with_checks(tmp_path, "@touch $(HOME)/running; sleep 30")
    head = committed(repo, "note.md", "fine\n", "a note")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = {**tools(repo), "OPS_RUFF": RUFF, "HOME": str(repo), "TMPDIR": str(scratch)}
    # A test run started in the background ignores SIGINT, and a shell cannot trap an ignored signal. A signal this
    # process handles is back at its default in the child.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        hook = subprocess.Popen(
            ["sh", str(repo / ".githooks/pre-push")],
            cwd=repo,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
    finally:
        signal.signal(signal.SIGINT, before)
    assert hook.stdin
    hook.stdin.write(f"refs/heads/main {head} refs/heads/main {base}\n")
    hook.stdin.close()
    deadline = time.monotonic() + 60
    while not (repo / "running").exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert (repo / "running").exists(), "the checks never started"
    os.killpg(hook.pid, signal.SIGINT)
    assert hook.wait(timeout=60) != 0
    assert list(scratch.glob("ops-pre-push.*")) == []


def test_history_checks_read_the_pushed_commit_not_the_one_checked_out(tmp_path: Path) -> None:
    repo, base = with_checks(tmp_path, '@echo "checks-push: ran head=$$(git rev-parse HEAD)"')
    git(repo, "switch", "-qc", "other")
    pushed = committed(repo, "note.md", "fine\n", "a note")
    git(repo, "switch", "-q", "-")
    committed(repo, "elsewhere.md", "x\n", "not pushed")
    done = push(repo, base, pushed, tools(repo))
    assert done.returncode == 0 and f"ran head={pushed}" in done.stdout, done.stdout + done.stderr


def test_a_red_that_a_checkpoint_push_let_through_is_reported_by_the_next_push(tmp_path: Path) -> None:
    """The checks cover what the branch changed since it left develop, not only what this push adds."""
    repo, base = checks_repo(tmp_path)
    assert push_note(repo, base, "PLANTED\n", "wip [skip ci]").returncode == 0
    there = git(repo, "rev-parse", "HEAD")
    head = committed(repo, "more.md", "fine\n", "more work")
    done = push(repo, there, head, tools(repo))
    assert done.returncode != 0 and "known-traps" in done.stdout, done.stdout + done.stderr


def test_a_check_that_did_not_run_says_so_and_a_failed_copy_refuses(tmp_path: Path) -> None:
    repo, base = checks_repo(tmp_path)
    head = committed(repo, "note.md", "fine\n", "a note")
    env = tools(repo)
    shim = repo.parent / "tools/git"
    shim.write_text('#!/bin/sh\n[ "$1" = archive ] && exit 1\nexec /usr/bin/git "$@"\n')
    shim.chmod(0o755)
    done = push(repo, base, head, env)
    assert done.returncode != 0 and "could not copy the pushed commit" in done.stdout, done.stdout + done.stderr
    shim.unlink()
    git(repo, "rm", "-q", "make/checks.mk")
    git(repo, "commit", "-qm", "no list")
    done = push(repo, base, git(repo, "rev-parse", "HEAD"), env)
    assert done.returncode == 0 and "SKIPPED the quick checks" in done.stdout, done.stdout + done.stderr
