"""test-impacted picks by failure mode: a one-file change runs the whole suite; a changed file's importer is missed; a
test beside a console file is missed; a build-file change is guessed at; a nothing-to-run pick reads as a failure; the
service Makefile ignores T, which is what made `make test PKG= T=` run everything; a service's many picked files run
on one worker; a merge of develop into the branch, or a pull request's merge checkout, counts what develop brought as
the change and picks nearly every suite; a base the repository does not have is replaced by a guess, so the run picks
what develop brought and skips the branch's own files; a file the pick cannot place runs nothing; one edit on a
branch just cut from the base's merge commit counts everything that merge brought in; a moved file counts only where
it went, so the tests of where it came from never run; a base with no history in common ends in a traceback; a
changed page or docs file that a test reads runs no test; a module one test imports runs that test alone and the
service's other tests, which reach it through the app, are left out without a word; a console test that was moved or
deleted is handed to the runner at the place it left; a page that was deleted or moved away runs none of the tests
that read it; a seed file of a service runs none of that service's tests; a test that names `mylib/x.py` is taken for
a reader of `lib/x.py`; a run that did run tests ends on green and not on what it left out; a script's tests that
reach it through another script, or run it by its path, are left out without a word; a console file with a test
beside it runs that test alone and not the tests that import it; a script with no test and no importer, whose path a
test holds as data, runs that test alone; a docs code file one test names leaves out the test that imports it by its
file name; a seed, a fixture or a docs app module that a test elsewhere reads leaves that test out; a console file
that is not a TypeScript source runs every Python test and no console test; a run that left test files out ends
without saying how many of the tree's test files were not run, or counts only the Python ones and leaves out the
console, deploy/ and the SDKs; a note carries a count of its own, so two lines of one run give two numbers; test
files in a folder git ignores are counted as not run; a script named test_*.py outside a tests folder is counted as a
test file; a changed test file that other test files import runs alone, and still does when they import it by a relative
path; a test file outside a folder named tests (an example's, a script's beside the script) is not counted as a test
file of the tree; a changed test file that others import as a name of its folder (`from . import test_x as y`,
`from tests.api import test_x`) runs alone."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import impacted_tests  # pyright: ignore[reportMissingImports]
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


def test_a_console_file_with_no_test_beside_it_picks_the_consoles_tests_never_nothing() -> None:
    _, node, _ = pick(["apps/console/src/lib/ui-only-file.tsx"])
    assert ("apps/console", "src/**/*.test.ts") in node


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


def tree(root: Path, files: dict[str, str]) -> Path:
    """A throwaway checkout holding only `files` (path: text)."""
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(body)
    return root


READS_THE_ROLES_PAGE = "scripts/tests/test_roles_page.py"
READS_THE_GUARD = "services/kb-service/tests/test_guard.py"
DOCS_TREE = {
    READS_THE_ROLES_PAGE: 'PAGE = ROOT / "docs/architecture/roles-and-permissions.md"\n',
    READS_THE_GUARD: 'GUARD = USECASES / "lib/deployed_guard.py"\n',
    "docs/architecture/roles-and-permissions.md": "# Roles\n",
    "docs/usecases/lib/deployed_guard.py": "x = 1\n",
    "docs/usecases/lib/x.py": "x = 1\n",
    "docs/guide/intro.md": "# Intro\n",
    "README.md": "# Readme\n",
    "services/kb-service/README.md": "# Knowledge\n",
    "services/kb-service/CLAUDE.md": "# Guide\n",
    "services/kb-service/TRAPS.md": "# Known traps\n",
    "services/kb-service/seed/welcome.md": "Welcome\n",
}


@pytest.mark.parametrize(
    ("changed", "reader"),
    [
        ("docs/architecture/roles-and-permissions.md", READS_THE_ROLES_PAGE),
        ("docs/usecases/lib/deployed_guard.py", READS_THE_GUARD),
    ],
    ids=["a page a test names by its repository path", "a docs file a test names by its file name"],
)
def test_a_changed_docs_file_that_a_test_reads_picks_that_test_and_says_which_file(
    tmp_path: Path, changed: str, reader: str
) -> None:
    py, _, _ = pick([changed], tree(tmp_path, DOCS_TREE))
    assert sorted(py) == [reader], "the tests that name the file, and no other"
    assert any(changed in why for why in py[reader]), py[reader]


def test_prose_pages_and_guides_that_no_test_reads_pick_nothing_and_print_no_note(tmp_path: Path) -> None:
    guides = [f"services/kb-service/{name}" for name in ("README.md", "CLAUDE.md", "TRAPS.md")]
    prose = ["docs/guide/intro.md", "README.md", *guides]
    assert pick(prose, tree(tmp_path, DOCS_TREE)) == ({}, [], [])


SERVICE = "services/a-service"
MODULE = f"{SERVICE}/src/ops_a/api/chat_turns.py"
IMPORTER = f"{SERVICE}/tests/test_turns_directly.py"


def service_tree(root: Path, test_files: int) -> Path:
    """A service whose `api/chat_turns.py` one test file imports; its other test files reach it through the app."""
    files = {
        MODULE: "def turn() -> None: ...\n",
        f"{SERVICE}/src/ops_a/main.py": "from ops_a.api import chat_turns\n",
        IMPORTER: "from ops_a.api import chat_turns\n",
    }
    for n in range(test_files - 1):
        files[f"{SERVICE}/tests/test_through_the_app_{n}.py"] = "from ops_a.main import app\n"
    return tree(root, files)


def test_a_console_test_file_that_was_moved_is_picked_where_it_went_and_noted_as_gone_where_it_was(
    tmp_path: Path,
) -> None:
    repo = branched_repo(tmp_path)
    was, now = "apps/console/src/x/old.test.ts", "apps/console/src/y/new.test.ts"
    for path in (was, now):
        (repo / path).parent.mkdir(parents=True)
    commit(repo, was)
    git(repo, "branch", "before-the-move")
    git(repo, "mv", was, now)
    git(repo, "commit", "-q", "-m", "move the test")
    _, node, notes = pick(changed_files("before-the-move", root=repo), repo)
    assert ("apps/console", "src/y/new.test.ts") in node
    assert ("apps/console", "src/x/old.test.ts") not in node, "a file that is not there cannot be run"
    assert [n for n in notes if was in n and "no longer exists" in n], notes


def picker_in(root: Path) -> Any:
    """The picker loaded from a copy inside `root`, so its command line reads that tree and never this one."""
    copy = tree(root, {"scripts/impacted_tests.py": (ROOT / "scripts" / "impacted_tests.py").read_text()})
    spec = importlib.util.spec_from_file_location("impacted_tests_in_a_tree", copy / "scripts" / "impacted_tests.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def printed(picker: Any, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, list[str]]:
    """(exit code, lines printed) of the picker's command line."""
    capsys.readouterr()
    code = picker.main(list(args))
    return code, capsys.readouterr().out.strip().splitlines()


def test_a_service_with_exactly_the_most_test_files_run_whole_is_picked_whole_with_no_note(tmp_path: Path) -> None:
    root = service_tree(tmp_path, test_files=impacted_tests.WHOLE_MEMBER_MAX)
    py, _, notes = pick([MODULE], root)
    assert sorted(py) == python_tests(root)
    assert not notes, notes


def test_a_service_with_one_test_file_more_than_is_run_whole_picks_only_the_tests_that_import_the_module(
    tmp_path: Path,
) -> None:
    py, _, notes = pick([MODULE], service_tree(tmp_path, test_files=impacted_tests.WHOLE_MEMBER_MAX + 1))
    assert sorted(py) == [IMPORTER]
    assert not notes, f"what was left out is counted once, on the last line of the run: {notes}"


GONE_PAGE = "docs/architecture/roles-and-permissions.md"
READS_THE_GONE_PAGE = "packages/ops_access/tests/test_grid.py"


def test_a_page_that_is_gone_picks_the_tests_that_name_its_path_but_never_the_pickers_own_tests(
    tmp_path: Path,
) -> None:
    # The picker's own tests hold paths as data: they name pages without reading them.
    root = tree(
        tmp_path,
        {
            READS_THE_GONE_PAGE: f'PAGE = ROOT / "{GONE_PAGE}"\n',
            "scripts/tests/test_impacted_tests.py": f'pick(["{GONE_PAGE}"])\n',
            "scripts/tests/test_ci_local_impacted.py": f'apply_impacted(planned(), ["{GONE_PAGE}"], "develop")\n',
        },
    )
    py, _, _ = pick([GONE_PAGE], root)
    assert sorted(py) == [READS_THE_GONE_PAGE], "the test that reads the page that was deleted or moved, and no other"
    assert any(GONE_PAGE in why for why in py[READS_THE_GONE_PAGE]), py[READS_THE_GONE_PAGE]


def test_a_markdown_file_of_a_service_that_is_not_a_guide_picks_the_services_own_tests(tmp_path: Path) -> None:
    seed = "services/kb-service/seed/welcome.md"
    py, _, notes = pick([seed], tree(tmp_path, DOCS_TREE))
    assert sorted(py) == [READS_THE_GUARD], "the service's own test files, as for any other file of a service"
    assert notes == [f"unsure: {seed} is not prose and no test names it; services/kb-service's own tests are picked"], (
        "the note says why the tests were picked and counts nothing"
    )


def test_a_file_name_matches_a_reader_on_whole_path_parts_only(tmp_path: Path) -> None:
    beside = "packages/ops_a/tests/test_reads_it_from_beside.py"
    in_words = "packages/ops_a/tests/test_reads_it_in_a_sentence.py"
    root = tree(
        tmp_path,
        {
            "docs/usecases/lib/x.py": "x = 1\n",
            "packages/ops_a/tests/test_reads_another_folder.py": 'OTHER = HERE / "mylib/x.py"\n',
            beside: 'HELPER = HERE / "../lib/x.py"\n',
            in_words: "# runs lib/x.py as a person would\n",
        },
    )
    py, _, _ = pick(["docs/usecases/lib/x.py"], root)
    assert sorted(py) == sorted([beside, in_words]), "`mylib/x.py` is another folder's file, not `lib/x.py`"


NOT_RUN = "test-impacted: {} of {} test files not run: not proof that the change is safe"
ONE_MORE_TEST = {"packages/b/tests/test_b.py": "def test_x(): pass\n"}


@pytest.mark.parametrize(
    ("command", "result"),
    [("pass", "test-impacted: green"), ("raise SystemExit(1)", "test-impacted: FAILED")],
    ids=["the picked tests pass", "a picked test fails"],
)
def test_a_run_that_left_test_files_out_ends_after_its_result_by_saying_how_many_were_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, command: str, result: str
) -> None:
    root = tree(service_tree(tmp_path, test_files=5), ONE_MORE_TEST)
    picker = picker_in(root)

    def one_command(*_: Any, **__: Any) -> list[tuple[list[str], Path]]:
        return [([sys.executable, "-c", command], root)]

    monkeypatch.setattr(picker, "commands", one_command)
    returned, lines = printed(picker, capsys, "--files", MODULE)
    assert returned == int(result.endswith("FAILED")), lines
    assert lines[-2:] == [result, NOT_RUN.format(1, 6)], lines


OUTSIDE_THE_PYTHON_ROOTS = ["deploy/fly/tests/test_x.py", "sdk/python/tests/test_y.py", "apps/console/src/a.test.ts"]
CONSOLE_PACKAGE = "apps/console/package.json"
PROSE = "docs/guide/intro.md"


@pytest.mark.parametrize(
    ("other_tests", "changed", "closing"),
    [
        ([*ONE_MORE_TEST, *OUTSIDE_THE_PYTHON_ROOTS], [MODULE], [NOT_RUN.format(4, 9)]),
        (OUTSIDE_THE_PYTHON_ROOTS[2:], [MODULE, CONSOLE_PACKAGE], []),
        ([*ONE_MORE_TEST, *OUTSIDE_THE_PYTHON_ROOTS], [PROSE], [NOT_RUN.format(9, 9)]),
    ],
    ids=[
        "a change that picks some test files",
        "a change that picks every test file of the tree",
        "prose that picks nothing",
    ],
)
def test_a_list_ends_with_how_many_test_files_of_the_tree_were_not_run_and_has_no_such_line_when_all_were_picked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], other_tests: list[str], changed: list[str], closing: list[str]
) -> None:
    # Five test files of one small service, picked whole for its module, beside test files of another package, of
    # deploy/, of the Python SDK and of the console.
    files = dict.fromkeys([*other_tests, CONSOLE_PACKAGE, PROSE], "{}\n")
    picker = picker_in(tree(service_tree(tmp_path, test_files=5), files))
    _, lines = printed(picker, capsys, "--list", "--files", *changed)
    assert [line for line in lines if "not run" in line] == closing, lines
    assert not closing or lines[-1] == closing[0], f"the count is the last line: {lines}"


def test_every_test_file_of_the_tree_is_read_from_git_so_an_ignored_folder_and_a_script_named_test_are_not_counted(
    tmp_path: Path,
) -> None:
    tracked, untracked = "packages/a/tests/test_tracked.py", "services/s-service/tests/test_untracked.py"
    a_test = "def test_x(): pass\n"
    repo = tree(
        tmp_path,
        {".gitignore": "scratch/\n", tracked: a_test, "scripts/test_db.py": "def main() -> None: ...\n"},
    )
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "tracked")
    tree(repo, {untracked: a_test, **{f"scratch/copy/packages/a/tests/test_{n}.py": a_test for n in range(3)}})
    assert impacted_tests.every_test(repo) == [tracked, untracked], (
        "tracked and untracked test files; never a file git ignores, never a script outside a tests folder"
    )


@pytest.mark.parametrize(
    ("helper", "user", "line"),
    [
        ("test_helpers_x.py", "test_user.py", "from test_helpers_x import make"),
        ("test_helpers_x.py", "test_user.py", "import test_helpers_x"),
        ("test_helpers_x.py", "test_user.py", "from tests.test_helpers_x import make"),
        ("test_helpers_x.py", "test_user.py", "from .test_helpers_x import make"),
        ("test_helpers_x.py", "deep/test_user.py", "from ..test_helpers_x import make"),
        ("unit/test_helpers_x.py", "api/test_user.py", "from ..unit.test_helpers_x import make"),
        ("test_helpers_x.py", "test_user.py", "from . import test_helpers_x as y"),
        ("api/test_helpers_x.py", "test_user.py", "from tests.api import test_helpers_x"),
    ],
    ids=[
        "from its name",
        "by its name",
        "from the folder",
        "from beside it",
        "from the folder above",
        "from a folder beside its folder",
        "as a name of the folder beside it",
        "as a name of its sub-folder",
    ],
)
def test_a_changed_test_file_picks_the_test_files_that_import_it(
    tmp_path: Path, helper: str, user: str, line: str
) -> None:
    tests = "services/a-service/tests"
    helper = f"{tests}/{helper}"
    # A file whose name only starts the same way is another file, however it is imported.
    another = "from test_helpers_xy import make\nfrom . import test_helpers_xy\nfrom tests.api import test_helpers_xy\n"
    files = {
        helper: "def make() -> None: ...\n",
        f"{tests}/{user}": f"{line}\n",
        f"{tests}/test_imports_another.py": another,
    }
    py, _, _ = pick([helper], tree(tmp_path, files))
    assert sorted(py) == sorted([helper, f"{tests}/{user}"]), f"the changed file and the one with `{line}`, no other"
    assert any("test_helpers_x" in why for why in py[f"{tests}/{user}"]), py


# Scripts whose file name starts with test_ and that hold no test: they make a database, split a suite, time the
# suites and measure a change's tests.
TOOLS_NAMED_TEST = {
    "scripts/test_db.py",
    "scripts/test_shard.py",
    "scripts/test_seconds.py",
    "scripts/agents/test_audit.py",
}


def test_a_test_file_outside_a_folder_named_tests_is_a_test_file_and_a_tool_whose_name_starts_with_test_is_not() -> (
    None
):
    example = "examples/agents/01-answer-from-instructions/test_example.py"
    beside_its_script = "scripts/agents/test_preflight.py"
    assert (ROOT / example).is_file() and (ROOT / beside_its_script).is_file()
    said = {f: impacted_tests.is_test(f) for f in [example, beside_its_script, *sorted(TOOLS_NAMED_TEST)]}
    assert said == {example: True, beside_its_script: True, **dict.fromkeys(TOOLS_NAMED_TEST, False)}


def test_every_test_file_of_this_tree_holds_each_python_test_file_git_lists_wherever_it_is_and_no_tool() -> None:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        env=GIT_ENV,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    named_test = [f for f in listed if Path(f).name.startswith("test_") and f.endswith(".py") and (ROOT / f).is_file()]
    assert set(named_test) >= TOOLS_NAMED_TEST, "the tools are files of this tree"
    counted = [t for t in impacted_tests.every_test() if t.endswith(".py")]
    missing = sorted(set(named_test) - TOOLS_NAMED_TEST - set(counted))
    assert not missing, f"{len(missing)} test files are not counted, among them {missing[:3]}"
    assert sorted(counted) == sorted(set(named_test) - TOOLS_NAMED_TEST), sorted(set(counted) & TOOLS_NAMED_TEST)


SCRIPTS_TREE = {
    "scripts/gate.py": "def card_for() -> None: ...\n",
    "scripts/box.py": "from gate import card_for\n",
    "scripts/outer.py": "import box\n",
    "scripts/other.py": "X = 1\n",
    "scripts/tests/test_gate.py": "import gate\n",
    "scripts/tests/test_box.py": "import box\n",
    "scripts/tests/test_outer.py": "import outer\n",
    "scripts/tests/test_runs_gate.py": 'RAN = ["python3", "scripts/gate.py"]\n',
    "scripts/tests/test_other.py": "import other\n",
    "make/env.mk": "gate:\n\tpython3 scripts/gate.py\n",
}


def test_a_changed_script_picks_the_tests_that_reach_it_through_other_scripts_or_run_it_by_path(
    tmp_path: Path,
) -> None:
    py, _, notes = pick(["scripts/gate.py"], tree(tmp_path, SCRIPTS_TREE))
    assert sorted(py) == [
        "scripts/tests/test_box.py",
        "scripts/tests/test_gate.py",
        "scripts/tests/test_outer.py",
        "scripts/tests/test_runs_gate.py",
    ], "its own test, the tests of the scripts that import it one and two imports away, and the test that runs it"
    assert any("box" in why for why in py["scripts/tests/test_box.py"]), py["scripts/tests/test_box.py"]
    assert not notes, f"a script whose tests are found prints no note, also when a make file runs it: {notes}"


OUTSIDE_THE_SERVICE = [
    "packages/b/tests/test_b.py",
    "services/t-service/tests/test_t.py",
    "scripts/tests/test_tool.py",
]


def test_a_root_build_file_and_a_make_file_are_left_to_the_full_check_in_one_note_and_the_other_picks_still_run(
    tmp_path: Path,
) -> None:
    root = tree(service_tree(tmp_path, test_files=5), dict.fromkeys(OUTSIDE_THE_SERVICE, "def test_x(): pass\n"))
    py, node, notes = pick([MODULE, "uv.lock", "make/python.mk"], root)
    assert sorted(py) == [t for t in python_tests(root) if t.startswith(SERVICE + "/")] and not node
    assert notes == [
        "unsure: uv.lock, make/python.mk: shared build file, can affect everything: `make test` for the full check"
    ], "one note naming the build files, with no count of test files in it"


CONSOLE_FILE = "apps/console/src/lib/money.ts"
CONSOLE_TREE = {
    CONSOLE_FILE: "export const fmt = (n: number) => String(n);\n",
    "apps/console/src/lib/money.test.ts": "import { fmt } from './money';\n",
    "apps/console/src/pages/pay.test.ts": "import { fmt } from '../lib/money';\n",
    "apps/console/src/pages/alias.test.ts": "import { fmt } from '@/lib/money';\n",
    "apps/console/src/pages/other.test.ts": "import { dates } from '@/lib/dates';\n",
}


def test_a_console_file_picks_the_test_beside_it_and_the_tests_that_import_it_and_no_other(tmp_path: Path) -> None:
    _, node, notes = pick([CONSOLE_FILE], tree(tmp_path, CONSOLE_TREE))
    assert sorted(node) == [
        ("apps/console", "src/lib/money.test.ts"),
        ("apps/console", "src/pages/alias.test.ts"),
        ("apps/console", "src/pages/pay.test.ts"),
    ], "the test beside the file and the tests that import it by a relative path or the `@/` alias, and no other"
    assert not notes, f"the console test left out is counted on the last line of the run, not in a note: {notes}"


ELSEWHERE = ["packages/b/tests/test_b.py", "services/t-service/tests/test_t.py"]


def test_a_script_with_no_test_and_no_importer_whose_path_a_test_only_holds_as_data_picks_every_python_test(
    tmp_path: Path,
) -> None:
    script = "scripts/rules.py"
    files = {
        script: "RULES = 1\n",
        "scripts/tests/test_gate.py": f'GATE_FILES = ["scripts/gate.py", "{script}"]\n',
        **dict.fromkeys(ELSEWHERE, "def test_x(): pass\n"),
    }
    root = tree(tmp_path, files)
    py, _, notes = pick([script], root)
    assert sorted(py) == python_tests(root), "a path held as data does not show the test runs the script"
    assert [n for n in notes if n.startswith(f"unsure: {script} has no test")], notes


def test_a_docs_code_file_picks_the_test_that_names_it_and_the_test_that_imports_it_by_its_file_name(
    tmp_path: Path,
) -> None:
    helper = "docs/usecases/lib/harness.py"
    names_it, imports_it = "scripts/tests/test_a.py", "scripts/tests/test_b.py"
    files = {
        helper: "def run() -> None: ...\n",
        names_it: f'HARNESS = ROOT / "{helper}"\n',
        imports_it: "import sys\n\nsys.path.insert(0, str(LIB))\nimport harness\n",
        **dict.fromkeys(ELSEWHERE, "def test_x(): pass\n"),
    }
    py, _, notes = pick([helper], tree(tmp_path, files))
    assert sorted(py) == [names_it, imports_it], "the test that names the path and the test that imports the file"
    assert any("harness" in why for why in py[imports_it]), py[imports_it]
    assert not notes, f"a docs file whose readers are found prints no note: {notes}"


@pytest.mark.parametrize(
    ("changed", "reader", "own_python", "own_node"),
    [
        (
            "services/a-service/seed/people.json",
            "scripts/tests/test_roster.py",
            ["services/a-service/tests/test_people.py"],
            [],
        ),
        (
            "packages/usecase-runner/tests/fixtures/cells.json",
            "scripts/tests/test_guard.py",
            [],
            [("packages/usecase-runner", "src/*.test.ts")],
        ),
    ],
    ids=["a seed file of a service", "a fixture of the use case runner"],
)
def test_a_file_that_is_not_a_module_picks_the_script_test_that_names_its_path_as_well_as_its_own_tests(
    tmp_path: Path, changed: str, reader: str, own_python: list[str], own_node: list[tuple[str, str]]
) -> None:
    files = {
        changed: "{}\n",
        reader: f'DATA = ROOT / "{changed}"\n',
        "scripts/tests/test_tool.py": "def test_x(): pass\n",
        **dict.fromkeys(own_python, "def test_x(): pass\n"),
    }
    py, node, notes = pick([changed], tree(tmp_path, files))
    assert sorted(py) == sorted([reader, *own_python]), "the test that reads the file by its path, and its own tests"
    assert any(changed in why for why in py[reader]), py[reader]
    assert node == own_node
    assert not notes, f"a data file whose own tests and readers are picked prints no note: {notes}"


def test_a_docs_app_module_with_a_test_beside_it_picks_the_apps_test_script_as_well_as_its_build(
    tmp_path: Path,
) -> None:
    files = {
        "apps/docs/package.json": '{"scripts": {"build": "next build", "test": "node --test src/lib/*.test.mjs"}}\n',
        "apps/docs/src/lib/nav.mjs": "export const nav = [];\n",
        "apps/docs/src/lib/nav.test.mjs": "import { nav } from './nav.mjs';\n",
    }
    py, node, _ = pick(["apps/docs/src/lib/nav.mjs"], tree(tmp_path, files))
    assert not py
    assert ("apps/docs", "test") in node, f"the build runs no test of the app: {node}"
    assert ("apps/docs", "build") in node, node


@pytest.mark.parametrize(
    "changed",
    ["apps/console/next.config.ts", "apps/console/package.json", "apps/console/src/app/globals.css"],
    ids=["the console's build settings", "the console's package file", "a console style sheet"],
)
def test_a_console_file_that_is_not_a_typescript_source_picks_every_console_test_and_no_python_test(
    tmp_path: Path, changed: str
) -> None:
    files = {**CONSOLE_TREE, changed: "{}\n", **dict.fromkeys(OUTSIDE_THE_SERVICE, "def test_x(): pass\n")}
    py, node, notes = pick([changed], tree(tmp_path, files))
    assert ("apps/console", "src/**/*.test.ts") in node, f"the console's own tests are the ones that reach it: {node}"
    assert not py, f"no Python test reads a console file: {sorted(py)}"
    assert not [n for n in notes if "every Python test is picked" in n], notes
