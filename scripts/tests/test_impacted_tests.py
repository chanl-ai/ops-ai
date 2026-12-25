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
deleted is handed to the runner at the place it left; two changed modules of one service count its unpicked test
files twice; a note says test files were not run when another changed file of the service picked them all; a page
that was deleted or moved away runs none of the tests that read it; a seed file of a service runs none of that
service's tests; a test that names `mylib/x.py` is taken for a reader of `lib/x.py`; a run that did run tests ends on
green and not on what it left out; a script's tests that reach it through another script, or run it by its path, are
left out without a word; a shared build file's note is not an unsure one, so the run does not end by saying it is not
proof; a folder guide that a test reads runs no test; a console file with a test beside it runs that test alone and
not the tests that import it; the tests under deploy/ and sdk/python/tests are never run and nothing says so; a
script with no test and no importer, whose path a test holds as data, runs that test alone; a script the build runs
picks its own tests and says nothing of the rest; a docs code file one test names leaves out the test that imports it
by its file name; a seed, a fixture or a docs app module that a test elsewhere reads leaves that test out; a console
file that is not a TypeScript source runs every Python test and no console test; a count of test files not picked
leaves out the tests under deploy/, sdk/python/tests and the console; a seed, a build file or a fixture inside a
member, which a test elsewhere can read by a path it builds, runs the member's own tests and says nothing of the
rest; an unsure note about a gate file, a docs file that is not prose or a Markdown file a test reads carries no
count of the test files not picked, so the run does not end by saying it is not proof of that many."""

from __future__ import annotations

import importlib.util
import os
import re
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
    assert pick(["docs/guide/no-test-names-this-page.md", "services/kb-service/README.md"]) == ({}, [], [])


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


@pytest.mark.parametrize(
    "changed",
    ["docs/usecases/lib/x.py", "services/kb-service/seed/welcome.md"],
    ids=["code under docs", "a Markdown file of a service that is not a guide"],
)
def test_a_changed_docs_or_markdown_file_that_is_not_prose_and_no_test_reads_is_an_unsure_note(
    tmp_path: Path, changed: str
) -> None:
    _, _, notes = pick([changed], tree(tmp_path, DOCS_TREE))
    assert [n for n in notes if n.startswith("unsure:") and changed in n], notes


def test_prose_pages_and_guides_that_no_test_reads_pick_nothing_and_print_no_note(tmp_path: Path) -> None:
    prose = ["docs/guide/intro.md", "README.md", "services/kb-service/README.md", "services/kb-service/CLAUDE.md"]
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


def test_a_module_one_test_imports_in_a_service_with_few_test_files_picks_every_test_file_of_the_service(
    tmp_path: Path,
) -> None:
    root = service_tree(tmp_path, test_files=5)
    py, _, _ = pick([MODULE], root)
    assert sorted(py) == python_tests(root), "the tests that reach the module through the app are picked too"
    assert any(why.startswith("imports ops_a.api.chat_turns") for why in py[IMPORTER]), py[IMPORTER]


def test_a_module_one_test_imports_in_a_service_with_many_test_files_picks_the_importer_and_counts_the_rest(
    tmp_path: Path,
) -> None:
    left_out = impacted_tests.WHOLE_MEMBER_MAX + 1
    py, _, notes = pick([MODULE], service_tree(tmp_path, test_files=left_out + 1))
    assert sorted(py) == [IMPORTER]
    unsure = [n for n in notes if n.startswith("unsure:") and MODULE in n]
    assert len(unsure) == 1, notes
    assert re.search(rf"\b{left_out}\b", unsure[0]), f"the note says {left_out} test files were not picked: {unsure[0]}"
    assert f"make test PKG={SERVICE}" in unsure[0], unsure[0]


def test_the_command_line_ends_an_unsure_pick_by_saying_it_is_not_proof_and_how_many_test_files_were_not_run(
    tmp_path: Path,
) -> None:
    left_out = impacted_tests.WHOLE_MEMBER_MAX + 1
    root = service_tree(tmp_path, test_files=left_out + 1)
    script = tree(root, {"scripts/impacted_tests.py": (ROOT / "scripts" / "impacted_tests.py").read_text()})
    out = subprocess.run(
        [sys.executable, str(script / "scripts" / "impacted_tests.py"), "--list", "--files", MODULE],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    last = out.strip().splitlines()[-1]
    assert f"pick {IMPORTER}" in out and "note unsure:" in out, out
    assert "not proof" in last and re.search(rf"\b{left_out}\b", last), out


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


def unsure_notes(notes: list[str]) -> list[str]:
    return [n for n in notes if n.startswith("unsure:")]


OTHER_MODULE = f"{SERVICE}/src/ops_a/api/chat_files.py"
OTHER_IMPORTER = f"{SERVICE}/tests/test_files_directly.py"
MIGRATION = f"{SERVICE}/migrations/x.sql"


def service_tree_with_two_modules(root: Path, test_files: int) -> Path:
    """`service_tree` with a second module, `api/chat_files.py`, that one more test file imports."""
    service_tree(root, test_files - 1)
    return tree(
        root,
        {OTHER_MODULE: "def files() -> None: ...\n", OTHER_IMPORTER: "from ops_a.api import chat_files\n"},
    )


def test_two_changed_modules_of_one_large_service_count_its_unpicked_test_files_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    total = impacted_tests.WHOLE_MEMBER_MAX + 3
    not_run = total - 2
    picker = picker_in(service_tree_with_two_modules(tmp_path, test_files=total))
    py, _, notes = picker.pick([MODULE, OTHER_MODULE])
    assert sorted(py) == sorted([IMPORTER, OTHER_IMPORTER])
    about_the_service = [n for n in unsure_notes(notes) if SERVICE in n]
    assert len(about_the_service) == 1, f"one note for the service, not one per changed file: {notes}"
    assert MODULE in about_the_service[0] and OTHER_MODULE in about_the_service[0], about_the_service[0]
    assert re.search(rf"\b{not_run}\b", about_the_service[0]), f"{not_run} test files were not picked: {notes}"
    _, lines = printed(picker, capsys, "--list", "--files", MODULE, OTHER_MODULE)
    assert "not proof" in lines[-1] and re.search(rf"\b{not_run}\b", lines[-1]), lines[-1]


@pytest.mark.parametrize(
    "changed",
    [[MODULE, MIGRATION], [MIGRATION, MODULE]],
    ids=["the module first", "the migration first"],
)
def test_a_module_changed_with_a_file_that_picks_the_whole_service_leaves_no_note_that_tests_were_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], changed: list[str]
) -> None:
    root = tree(service_tree(tmp_path, test_files=impacted_tests.WHOLE_MEMBER_MAX + 2), {MIGRATION: "select 1;\n"})
    picker = picker_in(root)
    py, _, notes = picker.pick(changed)
    assert sorted(py) == python_tests(root), "the migration picks every test file of the service"
    assert not unsure_notes(notes), f"every test file is picked, so none was left out: {notes}"
    _, lines = printed(picker, capsys, "--list", "--files", *changed)
    assert not [line for line in lines if "not proof" in line or "unsure:" in line], lines


def test_a_service_with_exactly_the_most_test_files_run_whole_is_picked_whole_with_no_note(tmp_path: Path) -> None:
    root = service_tree(tmp_path, test_files=impacted_tests.WHOLE_MEMBER_MAX)
    py, _, notes = pick([MODULE], root)
    assert sorted(py) == python_tests(root)
    assert not unsure_notes(notes), notes


def test_a_service_with_one_test_file_more_than_is_run_whole_picks_the_importer_and_counts_the_rest(
    tmp_path: Path,
) -> None:
    most = impacted_tests.WHOLE_MEMBER_MAX
    py, _, notes = pick([MODULE], service_tree(tmp_path, test_files=most + 1))
    assert sorted(py) == [IMPORTER]
    unsure = unsure_notes(notes)
    assert len(unsure) == 1 and re.search(rf"\b{most}\b", unsure[0]), notes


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
    py, _, _ = pick(["services/kb-service/seed/welcome.md"], tree(tmp_path, DOCS_TREE))
    assert sorted(py) == [READS_THE_GUARD], "the service's own test files, as for any other file of a service"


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


@pytest.mark.parametrize(
    ("command", "result"),
    [("pass", "test-impacted: green"), ("raise SystemExit(1)", "test-impacted: FAILED")],
    ids=["the picked tests pass", "a picked test fails"],
)
def test_a_run_of_an_unsure_pick_ends_after_its_result_by_saying_it_is_not_proof_and_how_many_were_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, command: str, result: str
) -> None:
    left_out = impacted_tests.WHOLE_MEMBER_MAX + 1
    root = service_tree(tmp_path, test_files=left_out + 1)
    picker = picker_in(root)

    def one_command(*_: Any, **__: Any) -> list[tuple[list[str], Path]]:
        return [([sys.executable, "-c", command], root)]

    monkeypatch.setattr(picker, "commands", one_command)
    returned, lines = printed(picker, capsys, "--files", MODULE)
    assert returned == int(result.endswith("FAILED")) and lines[-2] == result, lines
    assert "not proof" in lines[-1] and re.search(rf"\b{left_out}\b", lines[-1]), lines[-1]


def test_a_run_that_picks_nothing_but_is_unsure_ends_by_saying_it_is_not_proof(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    picker = picker_in(tree(tmp_path, DOCS_TREE))
    returned, lines = printed(picker, capsys, "--files", "docs/usecases/lib/x.py")
    assert returned == 0 and "test-impacted: nothing to run" in lines, lines
    assert "not proof" in lines[-1] and "1 unsure note" in lines[-1], lines[-1]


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
    assert not unsure_notes(notes), f"every test that reaches the script is found: {notes}"


OUTSIDE_THE_SERVICE = [
    "packages/b/tests/test_b.py",
    "services/t-service/tests/test_t.py",
    "scripts/tests/test_tool.py",
]


@pytest.mark.parametrize(
    ("changed", "picked", "not_picked"),
    [(["make/python.mk"], 0, 8), ([MODULE, "uv.lock"], 5, 3)],
    ids=["a make fragment alone", "the lock file with a module of a small service"],
)
def test_a_shared_build_file_is_an_unsure_note_that_counts_the_test_files_not_picked_and_ends_as_not_proof(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], changed: list[str], picked: int, not_picked: int
) -> None:
    build_file = changed[-1]
    root = tree(service_tree(tmp_path, test_files=5), dict.fromkeys(OUTSIDE_THE_SERVICE, "def test_x(): pass\n"))
    picker = picker_in(root)
    py, _, notes = picker.pick(changed)
    assert sorted(py) == [t for t in python_tests(root) if t.startswith(SERVICE + "/")][:picked]
    about_the_file = [n for n in unsure_notes(notes) if build_file in n]
    assert len(about_the_file) == 1, f"one note starting `unsure:` that names {build_file}: {notes}"
    assert re.search(rf"\b{not_picked}\b", about_the_file[0]), f"{not_picked} test files were not picked: {notes}"
    _, lines = printed(picker, capsys, "--list", "--files", *changed)
    assert ("test-impacted: nothing to run" in lines) == (picked == 0), lines
    assert "not proof" in lines[-1] and re.search(rf"\b{not_picked}\b", lines[-1]), lines[-1]


def test_a_changed_folder_guide_picks_the_test_that_names_its_path_and_a_guide_no_test_names_picks_nothing(
    tmp_path: Path,
) -> None:
    guide, reader = "docs/usecases/README.md", "scripts/tests/test_guard.py"
    root = tree(
        tmp_path,
        {
            guide: "# Use cases\n",
            reader: f'REGISTRY = ROOT / "{guide}"\n',
            "README.md": "# Readme\n",
            "services/kb-service/README.md": "# Knowledge\n",
        },
    )
    assert pick(["README.md", "services/kb-service/README.md"], root) == ({}, [], []), "no test names these guides"
    py, _, _ = pick([guide], root)
    assert sorted(py) == [reader], "the test that reads the guide"
    assert any(guide in why for why in py[reader]), py[reader]


CONSOLE_FILE = "apps/console/src/lib/money.ts"
CONSOLE_TREE = {
    CONSOLE_FILE: "export const fmt = (n: number) => String(n);\n",
    "apps/console/src/lib/money.test.ts": "import { fmt } from './money';\n",
    "apps/console/src/pages/pay.test.ts": "import { fmt } from '../lib/money';\n",
    "apps/console/src/pages/alias.test.ts": "import { fmt } from '@/lib/money';\n",
    "apps/console/src/pages/other.test.ts": "import { dates } from '@/lib/dates';\n",
}


def test_a_console_file_picks_the_test_beside_it_and_the_tests_that_import_it_and_counts_the_rest_as_unsure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    picker = picker_in(tree(tmp_path, CONSOLE_TREE))
    _, node, notes = picker.pick([CONSOLE_FILE])
    assert sorted(node) == [
        ("apps/console", "src/lib/money.test.ts"),
        ("apps/console", "src/pages/alias.test.ts"),
        ("apps/console", "src/pages/pay.test.ts"),
    ], "the test beside the file and the tests that import it by a relative path or the `@/` alias, and no other"
    about_the_file = [n for n in unsure_notes(notes) if CONSOLE_FILE in n]
    assert len(about_the_file) == 1, f"a test can still reach the file through another module: {notes}"
    assert re.search(r"\b1\b", about_the_file[0]), f"1 console test file was not picked: {about_the_file[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", CONSOLE_FILE)
    assert "not proof" in lines[-1], lines[-1]


@pytest.mark.parametrize(
    ("changed", "never_run", "named"),
    [
        ("deploy/fly/thing.sh", "deploy/fly/tests/test_thing.py", "deploy/fly/thing.sh"),
        ("sdk/python/src/x.py", "sdk/python/tests/test_x.py", "sdk/python/tests"),
    ],
    ids=["a deploy file with a test under deploy", "an SDK file with a test under sdk/python/tests"],
)
def test_a_change_whose_tests_live_where_the_picker_never_runs_them_is_an_unsure_note_that_counts_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], changed: str, never_run: str, named: str
) -> None:
    files = {changed: "x\n", never_run: "def test_x(): pass\n", "scripts/tests/test_tool.py": "def test_x(): pass\n"}
    picker = picker_in(tree(tmp_path, files))
    _, _, notes = picker.pick([changed])
    about_them = [n for n in unsure_notes(notes) if named in n and re.search(r"\b1\b", n)]
    assert len(about_them) == 1, f"one note starting `unsure:` that names {named} and counts 1 test file: {notes}"
    _, lines = printed(picker, capsys, "--list", "--files", changed)
    assert "not proof" in lines[-1], lines[-1]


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
    assert [n for n in unsure_notes(notes) if script in n], f"one note starting `unsure:` that names {script}: {notes}"


@pytest.mark.parametrize(
    "runs_it",
    ["make/env.mk", ".github/workflows/x.yml"],
    ids=["a make fragment runs the script", "a workflow runs the script"],
)
def test_a_script_the_build_runs_picks_its_tests_and_counts_the_rest_in_an_unsure_note_naming_what_runs_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], runs_it: str
) -> None:
    script, own_test = "scripts/db.py", "scripts/tests/test_db.py"
    files = {
        script: "def url() -> str: ...\n",
        own_test: "import db\n",
        runs_it: "runs python3 scripts/other.py\n",
        **dict.fromkeys(OUTSIDE_THE_SERVICE, "def test_x(): pass\n"),
    }
    picker = picker_in(tree(tmp_path, files))
    py, _, notes = picker.pick([script])
    assert sorted(py) == [own_test]
    assert not unsure_notes(notes), f"no build file names the script, so its tests are all that reach it: {notes}"

    tree(tmp_path, {runs_it: "runs python3 scripts/db.py\n"})
    py, _, notes = picker.pick([script])
    assert sorted(py) == [own_test]
    about_it = [n for n in unsure_notes(notes) if script in n and runs_it in n]
    assert len(about_it) == 1, f"one note starting `unsure:` that names {script} and {runs_it}, which runs it: {notes}"
    assert re.search(r"\b3\b", about_it[0]), f"3 test files were not picked: {about_it[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", script)
    assert "not proof" in lines[-1] and re.search(r"\b3\b", lines[-1]), lines[-1]


def test_a_docs_code_file_picks_the_test_that_names_it_and_the_test_that_imports_it_by_file_name_and_stays_unsure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    helper = "docs/usecases/lib/harness.py"
    names_it, imports_it = "scripts/tests/test_a.py", "scripts/tests/test_b.py"
    files = {
        helper: "def run() -> None: ...\n",
        names_it: f'HARNESS = ROOT / "{helper}"\n',
        imports_it: "import sys\n\nsys.path.insert(0, str(LIB))\nimport harness\n",
        **dict.fromkeys(ELSEWHERE, "def test_x(): pass\n"),
    }
    picker = picker_in(tree(tmp_path, files))
    py, _, notes = picker.pick([helper])
    assert sorted(py) == [names_it, imports_it], "the test that names the path and the test that imports the file"
    assert any("harness" in why for why in py[imports_it]), py[imports_it]
    about_it = [n for n in unsure_notes(notes) if helper in n]
    assert len(about_it) == 1, f"another test may still read the file by a bare name: {notes}"
    assert re.search(r"\b2\b", about_it[0]), f"2 test files were not picked: {about_it[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", helper)
    assert "not proof" in lines[-1] and re.search(r"\b2\b", lines[-1]), lines[-1]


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
    py, node, _ = pick([changed], tree(tmp_path, files))
    assert sorted(py) == sorted([reader, *own_python]), "the test that reads the file by its path, and its own tests"
    assert any(changed in why for why in py[reader]), py[reader]
    assert node == own_node


RUNNER_TEST = "packages/usecase-runner/src/x.test.ts"


@pytest.mark.parametrize(
    ("changed", "own_python", "own_node"),
    [
        ("services/a-service/seed/people.json", ["services/a-service/tests/test_people.py"], []),
        ("services/a-service/Makefile", ["services/a-service/tests/test_people.py"], []),
        (
            "packages/usecase-runner/tests/fixtures/cells.json",
            [],
            [("packages/usecase-runner", "src/*.test.ts")],
        ),
    ],
    ids=["a seed file of a service", "the make file of a service", "a fixture of the use case runner"],
)
def test_a_file_inside_a_member_that_is_not_a_module_picks_its_own_tests_and_counts_the_rest_in_an_unsure_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], changed: str, own_python: list[str], own_node: list[Any]
) -> None:
    builds_the_path = 'FILE = ROOT / "services" / name / "Makefile"\n'
    files = {
        changed: "{}\n",
        **dict.fromkeys(own_python, "def test_x(): pass\n"),
        **({RUNNER_TEST: "test('x', () => {});\n"} if own_node else {}),
        **dict.fromkeys(ELSEWHERE, builds_the_path),
    }
    picker = picker_in(tree(tmp_path, files))
    py, node, notes = picker.pick([changed])
    assert sorted(py) == own_python, "the tests of the file's own folder, and no test that holds no whole path to it"
    assert node == own_node
    about_it = [n for n in unsure_notes(notes) if changed in n]
    assert len(about_it) == 1, f"a test elsewhere can read the file by a path it builds: {notes}"
    assert re.search(r"\b2\b", about_it[0]), f"2 test files were not picked: {about_it[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", changed)
    assert "not proof" in lines[-1] and re.search(r"\b2\b", lines[-1]), lines[-1]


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


IN_THE_ROOTS = ["packages/b/tests/test_b.py", "scripts/tests/test_tool.py"]
OUTSIDE_THE_ROOTS = ["deploy/fly/tests/test_x.py", "sdk/python/tests/test_y.py", "apps/console/src/a.test.ts"]


def tree_with_tests_outside_the_python_roots(root: Path) -> Path:
    """Two Python test files the picker can pick, and three test files it never does: one under deploy/, one of the
    Python SDK and one of the console."""
    return tree(root, dict.fromkeys([*IN_THE_ROOTS, *OUTSIDE_THE_ROOTS], "def test_x(): pass\n"))


def test_a_shared_file_that_picks_every_python_test_counts_the_test_files_outside_them_in_an_unsure_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = ".github/workflows/ci.yml"
    root = tree(tree_with_tests_outside_the_python_roots(tmp_path), {workflow: "jobs: {}\n"})
    picker = picker_in(root)
    py, _, notes = picker.pick([workflow])
    assert sorted(py) == IN_THE_ROOTS
    about_it = [n for n in unsure_notes(notes) if workflow in n]
    assert len(about_it) == 1, f"one note starting `unsure:` that names {workflow}: {notes}"
    assert re.search(r"\b3\b", about_it[0]), f"3 test files outside the picked ones were not picked: {about_it[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", workflow)
    assert "not proof" in lines[-1] and re.search(r"\b3\b", lines[-1]), lines[-1]


def test_a_shared_build_file_counts_the_test_files_under_deploy_the_python_sdk_and_the_console_as_not_picked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    picker = picker_in(tree_with_tests_outside_the_python_roots(tmp_path))
    py, _, notes = picker.pick(["uv.lock"])
    assert not py
    about_it = [n for n in unsure_notes(notes) if "uv.lock" in n]
    assert len(about_it) == 1, notes
    assert re.search(r"\b5\b", about_it[0]), f"5 test files were not picked, 3 of them outside: {about_it[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", "uv.lock")
    assert "not proof" in lines[-1] and re.search(r"\b5\b", lines[-1]), lines[-1]


def test_the_last_line_counts_a_test_file_once_when_two_notes_both_say_it_was_not_picked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    of_the_service = impacted_tests.WHOLE_MEMBER_MAX + 1
    root = tree(
        service_tree(tmp_path, test_files=of_the_service + 1),
        dict.fromkeys(OUTSIDE_THE_SERVICE, "def test_x(): pass\n"),
    )
    picker = picker_in(root)
    py, _, notes = picker.pick([MODULE, "uv.lock"])
    assert sorted(py) == [IMPORTER]
    distinct = len(python_tests(root)) - 1
    assert distinct == of_the_service + len(OUTSIDE_THE_SERVICE)
    about_the_service = [n for n in unsure_notes(notes) if MODULE in n]
    about_the_build = [n for n in unsure_notes(notes) if "uv.lock" in n]
    assert len(about_the_service) == 1 and re.search(rf"\b{of_the_service}\b", about_the_service[0]), notes
    assert len(about_the_build) == 1 and re.search(rf"\b{distinct}\b", about_the_build[0]), notes
    _, lines = printed(picker, capsys, "--list", "--files", MODULE, "uv.lock")
    assert "not proof" in lines[-1] and re.search(rf"\b{distinct}\b", lines[-1]), lines[-1]
    assert not re.search(rf"\b{of_the_service + distinct}\b", lines[-1]), f"each file once: {lines[-1]}"


def test_a_console_file_changed_with_one_that_picks_every_console_test_leaves_no_note_that_tests_were_not_run(
    tmp_path: Path,
) -> None:
    untested = "apps/console/src/lib/ui-only-file.tsx"
    root = tree(tmp_path, {**CONSOLE_TREE, untested: "export const x = 1;\n"})
    _, node, notes = pick([CONSOLE_FILE, untested], root)
    assert ("apps/console", "src/**/*.test.ts") in node
    assert not unsure_notes(notes), f"every console test is picked, so none was left out: {notes}"


@pytest.mark.parametrize(
    ("changed", "picked", "not_picked"),
    [
        ("config/leak.json", {"scripts/tests/test_leak.py": "def test_x(): pass\n"}, 2),
        ("docs/architecture/shapes.json", {}, 3),
        ("docs/usecases/README.md", {"scripts/tests/test_registry.py": 'PAGE = ROOT / "docs/usecases/README.md"\n'}, 2),
    ],
    ids=["a gate file", "a docs file that is not prose and no test names", "a Markdown file a test reads"],
)
def test_every_unsure_note_counts_the_test_files_not_picked_and_the_list_ends_as_not_proof_with_that_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], changed: str, picked: dict[str, str], not_picked: int
) -> None:
    left_out = [*ELSEWHERE, "packages/c/tests/test_c.py"][:not_picked]
    picker = picker_in(tree(tmp_path, {changed: "{}\n", **picked, **dict.fromkeys(left_out, "def test_x(): pass\n")}))
    py, node, notes = picker.pick([changed])
    assert sorted(py) == sorted(picked) and not node
    about_it = [n for n in unsure_notes(notes) if changed in n]
    assert len(about_it) == 1 and len(unsure_notes(notes)) == 1, (
        f"one note starting `unsure:`, naming {changed}: {notes}"
    )
    assert re.search(rf"\b{not_picked}\b", about_it[0]), f"{not_picked} test files were not picked: {about_it[0]}"
    _, lines = printed(picker, capsys, "--list", "--files", changed)
    assert "not proof" in lines[-1] and re.search(rf"\b{not_picked}\b", lines[-1]), lines[-1]
