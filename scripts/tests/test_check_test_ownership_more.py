"""Test ownership, second round: a look-alike revert subject is not exempt and a real mixed revert is still refused; a
delete-only test commit states why; a rename counts both paths; an unidentified author refuses the ship; a missing push
log refuses the ship and the help text says so; the ship reads the check's config from the base, so a pull request
cannot move its own start commit, and refuses a missing config or a start the base does not contain; every commit after
the start is held to the commit rules."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from test_check_test_ownership import (  # pyright: ignore[reportMissingImports]
    SCRIPT,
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


def test_a_missing_push_log_refuses_the_ship_and_the_help_says_so(tmp_path: Path) -> None:
    repo, _, _ = branch_with_code_and_test(tmp_path)
    script = [sys.executable, str(SCRIPT)]
    absent = tmp_path / "absent.jsonl"
    out = subprocess.run(
        [*script, "ship", "--base", "develop", "--head", "HEAD", "--log", str(absent)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    helped = subprocess.run([*script, "--help"], capture_output=True, text=True, check=True).stdout
    said = re.search(r"[^.]*missing (?:push )?log[^.]*\.", " ".join(helped.split()))
    assert out.returncode == 1 and "no push log" in out.stdout
    assert said and "refus" in said[0] and "skip" not in said[0], said and said[0]


def test_every_commit_after_the_start_commit_in_the_base_config_is_held_to_the_commit_rules(tmp_path: Path) -> None:
    repo = repo_with_first_commit(tmp_path)
    git(repo, "checkout", "-q", "-b", "chore/x")
    stage(repo, {"services/x/tests/test_new.py": "".join(f"def test_{i}():\n    pass\n" for i in range(6))})
    git(repo, "commit", "-q", "-m", "test(x): new")
    after = git(repo, "rev-parse", "HEAD")
    out = ship(repo, [{"verb": "commit", "sha": after, "agent": "me"}], tmp_path, "me")
    lines = out.stdout.splitlines()
    named = {
        "no agent name": any(after[:9] in ln and "set GW_AGENT" in ln for ln in lines),
        "over budget with no reason": any(after[:9] in ln and "budget-reason" in ln for ln in lines),
    }
    assert out.returncode == 1
    assert named == dict.fromkeys(named, True), out.stdout


def test_a_pull_request_cannot_move_the_start_commit_and_the_start_must_be_in_the_base(tmp_path: Path) -> None:
    moved_dir, outside_dir = tmp_path / "moved", tmp_path / "outside"
    moved_dir.mkdir()
    outside_dir.mkdir()
    # The base config starts at the first commit. The branch adds a test commit with no failure mode, then moves the
    # config's start up to that commit.
    repo = repo_with_first_commit(moved_dir)
    git(repo, "checkout", "-q", "-b", "chore/x")
    stage(repo, {"services/x/tests/test_a.py": "def test_a():\n    pass\n"})
    git(repo, "commit", "-q", "-m", "test(x): a")
    bare = git(repo, "rev-parse", "HEAD")
    stage(repo, {"config/test-ownership.json": json.dumps({"start": bare})})
    git(repo, "commit", "-q", "-m", "chore(x): move the start")
    moved = ship(
        repo,
        [
            {"verb": "commit", "sha": bare, "agent": "t1"},
            {"verb": "commit", "sha": git(repo, "rev-parse", "HEAD"), "agent": "b1"},
        ],
        moved_dir,
    )
    # The base config names a commit that is not in the base's history.
    other = repo_with_first_commit(outside_dir, config=False)
    git(other, "checkout", "-q", "-b", "side")
    stage(other, {"side.txt": "x\n"})
    git(other, "commit", "-q", "-m", "chore: side")
    side = git(other, "rev-parse", "HEAD")
    git(other, "checkout", "-q", "develop")
    stage(other, {"config/test-ownership.json": json.dumps({"start": side})})
    git(other, "commit", "-q", "-m", "chore: ownership config")
    git(other, "checkout", "-q", "-b", "chore/y")
    stage(other, {"docs/a.md": "a\n"})
    git(other, "commit", "-q", "-m", "docs(y): a")
    outside = ship(other, [], outside_dir)
    refused = {
        "the commit with no failure mode is named": any(
            bare[:9] in ln and "fails-when" in ln for ln in moved.stdout.splitlines()
        ),
        "a start outside the base refuses": outside.returncode == 1,
    }
    assert refused == dict.fromkeys(refused, True), (moved.stdout, outside.stdout)


def test_a_missing_config_refuses_the_ship_and_names_the_file(tmp_path: Path) -> None:
    repo, code, test = branch_with_code_and_test(tmp_path, config=False)
    out = ship(
        repo, [{"verb": "commit", "sha": code, "agent": "b1"}, {"verb": "commit", "sha": test, "agent": "t1"}], tmp_path
    )
    assert out.returncode == 1 and "config/test-ownership.json" in out.stdout, out.stdout
