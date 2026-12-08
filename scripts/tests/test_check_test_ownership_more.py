"""Test ownership, second round: a look-alike revert subject is not exempt and a real mixed revert is still refused; a
delete-only test commit states why; a rename counts both paths; an unidentified author refuses the ship."""

from __future__ import annotations

from pathlib import Path

from test_check_test_ownership import (  # pyright: ignore[reportMissingImports]
    branch_with_code_and_test,
    commit_check,
    git,
    repo_with_first_commit,
    ship,
    stage,
)


def test_only_a_real_revert_or_fixup_subject_is_exempt_and_a_mixed_revert_is_still_refused(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    stage(repo, {"services/x/tests/test_a.py": "def test_a():\n    pass\n"})
    lookalike = commit_check(repo, "revert(x): a\n\nWhy.\n")
    fixup = commit_check(repo, "fixup! test(x): a\n")
    stage(repo, {"services/x/src/a.py": "A = 1\n"})
    mixed = commit_check(repo, 'Revert "feat(x): a"\n')
    assert lookalike.returncode == 1 and fixup.returncode == 0 and mixed.returncode == 1


def test_a_commit_that_only_deletes_tests_states_why_instead_of_failure_modes(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    stage(repo, {"services/x/tests/test_a.py": "def test_a():\n    pass\n"})
    git(repo, "commit", "-q", "-m", "test(x): a")
    git(repo, "rm", "-q", "services/x/tests/test_a.py")
    refused = commit_check(repo, "test(x): drop a\n\nWhy.\n")
    allowed = commit_check(repo, "test(x): drop a\n\ndelete-reason: the module is gone\n")
    assert refused.returncode == 1 and "delete-reason" in refused.stderr
    assert allowed.returncode == 0, allowed.stderr


def test_a_rename_from_a_product_path_into_a_test_path_is_a_mixed_commit(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    stage(repo, {"services/x/src/a.py": "A = 1\nB = 2\nC = 3\n"})
    git(repo, "commit", "-q", "-m", "feat(x): a")
    (repo / "services/x/tests").mkdir(parents=True)
    git(repo, "mv", "services/x/src/a.py", "services/x/tests/test_a.py")
    out = commit_check(repo, "test(x): a\n\nfails-when: a\n")
    assert out.returncode == 1 and "mixes test paths and product paths" in out.stderr


def test_an_unidentified_product_author_or_the_human_name_refuses_the_ship(tmp_path: Path) -> None:
    repo, code, test = branch_with_code_and_test(tmp_path)
    no_product_author = ship(repo, [{"verb": "commit", "sha": test, "agent": "t1"}], tmp_path)
    human = ship(
        repo,
        [{"verb": "commit", "sha": code, "agent": "b1"}, {"verb": "commit", "sha": test, "agent": "me"}],
        tmp_path,
        "me",
    )
    assert no_product_author.returncode == 1 and "product" in no_product_author.stdout
    assert human.returncode == 1 and "unidentified" in human.stdout
