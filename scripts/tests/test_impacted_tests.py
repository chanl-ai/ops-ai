"""test-impacted picks by failure mode: a one-file change runs the whole suite; a changed file's importer is missed; a
test beside a console file is missed; a build-file change is guessed at; a nothing-to-run pick reads as a failure; the
service Makefile ignores T, which is what made `make test PKG= T=` run everything; a service's many picked files run
on one worker; a merge of develop into the branch, or a pull request's merge checkout, counts what develop brought as
the change and picks nearly every suite; a base the repository does not have is replaced by a guess, so the run picks
what develop brought and skips the branch's own files; a file the pick cannot place runs nothing; one edit on a
branch just cut from the base's merge commit counts everything that merge brought in; a moved file counts only where
it went, so the tests of where it came from never run; a base with no history in common ends in a traceback."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from impacted_tests import changed_files, commands, pick, python_tests  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]


def test_a_one_file_change_picks_its_importers_and_dependants_not_the_suite() -> None:
    py, node, _ = pick(["packages/ops_store/src/ops_store/audit.py"])
    assert py and not node
    assert any(w.startswith("imports ops_store.audit") for why in py.values() for w in why)
    assert len(py) < len(python_tests())


def test_a_changed_script_picks_its_own_test() -> None:
    py, _, _ = pick(["scripts/dependants.py"])
    assert "scripts/tests/test_dependants.py" in py


def test_a_console_file_picks_the_test_beside_it() -> None:
    _, node, _ = pick(["apps/console/src/lib/egress.ts"])
    assert ("apps/console", "src/lib/egress.test.ts") in node


def test_a_console_file_with_no_test_beside_it_picks_the_consoles_tests_never_nothing() -> None:
    _, node, _ = pick(["apps/console/src/lib/ui-only-file.tsx"])
    assert ("apps/console", "src/**/*.test.ts") in node


def test_a_root_build_file_is_reported_and_not_guessed_at() -> None:
    py, node, notes = pick(["uv.lock"])
    assert not py and not node and "full check" in notes[0]


def test_docs_alone_pick_nothing() -> None:
    assert pick(["docs/guide/x.md", "services/kb-service/README.md"]) == ({}, [], [])


def test_python_picks_run_through_make_test_with_t_so_one_file_runs_one_file() -> None:
    cmds = commands({"services/kb-service/tests/test_a.py": ["x"]}, [])
    assert cmds[0][0] == ["make", "-s", "test", "PKG=services/kb-service", "T=tests/test_a.py"]


def test_every_service_test_target_passes_t_through_to_pytest() -> None:
    for makefile in sorted((ROOT / "services").glob("*/Makefile")):
        text = makefile.read_text()
        if "\ntest:" in text:
            recipe = text.split("\ntest:", 1)[1].split("\n\n", 1)[0]
            assert "$(T)" in recipe or "$(or $(T)" in recipe, makefile


def test_the_make_target_prints_the_pick_and_the_reason() -> None:
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "impacted_tests.py"), "--list", "--files", "scripts/dependants.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "pick scripts/tests/test_dependants.py" in out and "tests scripts/dependants.py" in out


def test_several_picked_files_of_a_service_ask_for_that_many_workers_and_a_package_never_does() -> None:
    picked = ["services/kb-service/tests/test_a.py", "services/kb-service/tests/test_b.py"]
    picked += ["packages/ops_store/tests/test_a.py", "packages/ops_store/tests/test_b.py"]
    by_member = {cmd[3]: cmd for cmd, _ in commands({t: ["x"] for t in picked}, [])}
    assert by_member["PKG=services/kb-service"][4:] == ["T=tests/test_a.py tests/test_b.py", "PAR_AUTO=2"]
    assert by_member["PKG=packages/ops_store"][4:] == ["T=tests/test_a.py tests/test_b.py"]


# A throwaway repository: no hooks, no global or system settings, and none of the caller's GIT_ variables (a commit
# hook that runs this file sets GIT_DIR and GIT_INDEX_FILE to the real repository's).
GIT_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}
GIT_OPTIONS = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *GIT_OPTIONS, *args], cwd=repo, env=GIT_ENV, capture_output=True, text=True, check=True)


def commit(repo: Path, *files: str) -> None:
    for f in files:
        (repo / f).write_text(f"{f}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", " ".join(files))


def branched_repo(tmp_path: Path) -> Path:
    """develop with one file, `feature` cut from it with one file of its own, then develop three files further on;
    `develop-then` stays where the branch was cut. Left on `feature`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    commit(repo, "base.py")
    git(repo, "branch", "develop-then")
    git(repo, "checkout", "-q", "-b", "feature")
    commit(repo, "own.py")
    git(repo, "checkout", "-q", "develop")
    commit(repo, "theirs_a.py")
    commit(repo, "theirs_b.py", "theirs_c.py")
    git(repo, "checkout", "-q", "feature")
    return repo


def test_develop_merged_into_a_branch_adds_nothing_to_the_branchs_changed_files(tmp_path: Path) -> None:
    repo = branched_repo(tmp_path)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge develop", "develop")
    assert changed_files("develop", root=repo) == ["own.py"]


def test_a_pull_requests_merge_checkout_with_its_first_parent_as_base_changes_only_the_branchs_files(
    tmp_path: Path,
) -> None:
    repo = branched_repo(tmp_path)
    git(repo, "checkout", "-q", "--detach", "develop")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    assert changed_files("develop", root=repo) == ["own.py"]
    assert changed_files("HEAD^1", root=repo) == ["own.py"], "the base named as the merge's first parent"


def test_a_merge_commit_the_base_already_holds_changes_what_it_brought_in_against_its_first_parent(
    tmp_path: Path,
) -> None:
    repo = branched_repo(tmp_path)
    git(repo, "checkout", "-q", "develop")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    assert changed_files("develop", root=repo) == ["own.py"]


def list_picks(repo: Path, base: str) -> subprocess.CompletedProcess[str]:
    """`impacted_tests.py --list --base <base>` run from a copy inside `repo`, which git is told to leave out of the
    changed files, so the copy reads that repository and never this one."""
    (repo / "scripts").mkdir(exist_ok=True)
    script = shutil.copy(ROOT / "scripts" / "impacted_tests.py", repo / "scripts" / "impacted_tests.py")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text("scripts/\n")
    return subprocess.run(
        [sys.executable, str(script), "--list", "--base", base],
        cwd=repo,
        env=GIT_ENV,
        capture_output=True,
        text=True,
        check=False,
    )


def assert_stopped_naming_the_base(run: subprocess.CompletedProcess[str], base: str) -> None:
    shown = run.stdout + run.stderr
    assert run.returncode != 0, shown
    assert base in run.stderr and "Traceback" not in run.stderr, shown
    picked = [line for line in run.stdout.splitlines() if line.lstrip().startswith(("pick ", "note ", "$ "))]
    assert not picked and "changed file" not in run.stdout, shown


def test_a_base_the_repository_does_not_have_stops_the_run_on_a_merge_of_develop_and_picks_nothing(
    tmp_path: Path,
) -> None:
    repo = branched_repo(tmp_path)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge develop", "develop")
    assert_stopped_naming_the_base(list_picks(repo, "origin/devlop"), "origin/devlop")


def test_a_base_the_repository_does_not_have_stops_the_run_on_an_ordinary_commit_with_a_message_not_a_traceback(
    tmp_path: Path,
) -> None:
    repo = branched_repo(tmp_path)
    assert_stopped_naming_the_base(list_picks(repo, "origin/devlop"), "origin/devlop")


def test_the_command_line_lists_a_branchs_own_file_against_a_base_the_repository_has(tmp_path: Path) -> None:
    run = list_picks(branched_repo(tmp_path), "develop")
    assert run.returncode == 0 and "1 changed file(s) since develop" in run.stdout, run.stdout + run.stderr
    assert "own.py" in run.stdout and "theirs" not in run.stdout, run.stdout


def test_a_branchs_commit_its_uncommitted_edit_and_its_untracked_file_are_all_changed_files(tmp_path: Path) -> None:
    repo = branched_repo(tmp_path)
    (repo / "base.py").write_text("edited, not committed\n")
    (repo / "untracked.py").write_text("new\n")
    assert changed_files("develop", root=repo) == ["base.py", "own.py", "untracked.py"]


@pytest.mark.parametrize(
    ("path", "text"),
    [("base.py", "edited, not committed\n"), ("untracked.py", "new\n")],
    ids=["an edit to a tracked file", "an untracked new file"],
)
def test_one_uncommitted_file_on_a_branch_just_cut_from_the_bases_merge_commit_is_the_only_changed_file(
    tmp_path: Path, path: str, text: str
) -> None:
    repo = branched_repo(tmp_path)
    git(repo, "checkout", "-q", "develop")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    git(repo, "checkout", "-q", "-b", "just-cut")
    (repo / path).write_text(text)
    assert changed_files("develop", root=repo) == [path], "what the base's merge brought in is not this branch's change"


def test_a_file_moved_on_the_branch_is_a_changed_file_where_it_was_and_where_it_went(tmp_path: Path) -> None:
    repo = branched_repo(tmp_path)
    was, now = "services/a-service/src/x.py", "services/b-service/src/x.py"
    for path in (was, now):
        (repo / path).parent.mkdir(parents=True)
    commit(repo, was)
    git(repo, "branch", "before-the-move")
    git(repo, "mv", was, now)
    git(repo, "commit", "-q", "-m", "move x.py to b-service")
    assert changed_files("before-the-move", root=repo) == [was, now]


def test_a_base_with_no_history_in_common_stops_the_run_with_a_message_not_a_traceback(tmp_path: Path) -> None:
    repo = branched_repo(tmp_path)
    git(repo, "checkout", "-q", "--orphan", "unrelated")
    commit(repo, "elsewhere.py")
    git(repo, "checkout", "-q", "feature")
    assert_stopped_naming_the_base(list_picks(repo, "unrelated"), "unrelated")


def test_a_file_the_pick_cannot_place_picks_every_python_test_and_says_it_is_unsure() -> None:
    py, _, notes = pick(["tools/unknown.bin"])
    assert sorted(py) == python_tests()
    assert [n for n in notes if n.startswith("unsure: tools/unknown.bin ")]
