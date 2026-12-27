"""scripts/check_merge_dropped_checks.py warns when a merge commit loses a named use case check. By failure mode: a
check one side added is gone from the merge and nothing says so; a check one side deleted on purpose is reported as
lost; a check put back by a later commit is still reported. It never fails the run."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check_merge_dropped_checks.py"
API = "docs/usecases/area/scripts/test-uc-1-api.py"
UI = "docs/usecases/area/scripts/test-uc-1-ui.mjs"


WHO = ["-c", "user.name=t", "-c", "user.email=t@example.test"]


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *WHO, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def start_merge(repo: Path, other: str) -> None:
    """Leaves HEAD in a merge with `other` that is not committed yet; a conflict is what the caller resolves. git
    refuses to start one without a name, which a CI runner has not set."""
    merge = ["git", "-C", str(repo), *WHO, "merge", "-q", "--no-commit", "--no-ff", other]
    subprocess.run(merge, capture_output=True, check=False)
    assert (repo / ".git" / "MERGE_HEAD").exists(), "the merge did not start"


def commit(repo: Path, api: list[str], ui: list[str]) -> None:
    for path, lines in ((API, [f'check("{n}", ok)' for n in api]), (UI, [f"S.check('{n}', ok);" for n in ui])):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("\n".join(lines) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")


def merged(repo: Path, ours: tuple[list[str], list[str]], theirs: tuple[list[str], list[str]]) -> str:
    """A repo whose `base` holds checks 1 and 2 in each script, with `ours` and `theirs` committed on two sides of it
    and HEAD left in a merge of them that is not committed yet."""
    git(repo, "init", "-q", "-b", "main")
    commit(repo, ["1 opens", "2 saves"], ["1 shows", "2 closes"])
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, *theirs)
    git(repo, "checkout", "-q", "main")
    commit(repo, *ours)
    start_merge(repo, "side")
    return base


def said(repo: Path, base: str | None, **env: str) -> str:
    run = [sys.executable, str(SCRIPT), "--root", str(repo), *(["--base", base] if base else [])]
    # On a CI runner GITHUB_EVENT_NAME alone moves the base the script finds.
    plain = {k: v for k, v in os.environ.items() if k != "BASE_SHA" and not k.startswith("GITHUB_")}
    done = subprocess.run(run, capture_output=True, text=True, check=False, env={**plain, **env})
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_a_check_one_side_added_and_the_merge_lacks_is_named(tmp_path: Path) -> None:
    base = merged(
        tmp_path,
        (["1 opens", "2 saves", "3 ours"], ["1 shows", "2 closes"]),
        (["1 opens", "2 saves"], ["1 shows", "2 closes", "3 reads at 390"]),
    )
    commit(tmp_path, ["1 opens", "2 saves"], ["1 shows", "2 closes"])  # the resolution keeps the base's lines

    out = said(tmp_path, base)

    assert 'drops from test-uc-1-api.py: "3 ours"' in out, out
    assert 'drops from test-uc-1-ui.mjs: "3 reads at 390"' in out, out


def test_a_check_one_side_removed_is_not_reported(tmp_path: Path) -> None:
    base = merged(tmp_path, (["1 opens", "2 saves"], ["1 shows", "2 closes"]), (["1 opens"], ["2 closes"]))
    commit(tmp_path, ["1 opens"], ["2 closes"])

    assert " drops " not in said(tmp_path, base)


def test_a_check_put_back_after_the_merge_is_not_reported(tmp_path: Path) -> None:
    base = merged(tmp_path, (["1 opens", "2 saves"], ["1 shows", "2 closes"]), (["1 opens", "2 saves", "3 kept"], []))
    commit(tmp_path, ["1 opens", "2 saves"], [])
    commit(tmp_path, ["1 opens", "2 saves", "3 kept"], [])

    assert " drops " not in said(tmp_path, base)


def test_a_renumbered_check_is_not_reported(tmp_path: Path) -> None:
    base = merged(tmp_path, (["1 opens", "3 saves"], []), (["1 opens", "2 saves", "4 more"], []))
    commit(tmp_path, ["1 opens", "2 saves", "4 more"], [])

    assert " drops " not in said(tmp_path, base)


def test_a_base_git_cannot_read_is_said_and_does_not_fail(tmp_path: Path) -> None:
    merged(tmp_path, (["1 opens", "2 saves"], []), (["1 opens"], []))

    out = said(tmp_path, "0" * 40, GITHUB_ACTIONS="true")

    assert out.startswith("::warning::"), out
    assert "the merges since 000000000 cannot be read, so none is checked: " in out, out


def test_a_check_each_side_removed_in_a_crossed_history_is_not_reported(tmp_path: Path) -> None:
    merged(tmp_path, (["1 opens", "3 from main"], []), (["1 opens", "4 from side"], []))
    git(tmp_path, "merge", "--abort")
    ours, theirs = git(tmp_path, "rev-parse", "main"), git(tmp_path, "rev-parse", "side")
    for branch, other in (("main", theirs), ("side", ours)):  # each side takes the other, keeping both checks
        git(tmp_path, "checkout", "-q", branch)
        start_merge(tmp_path, other)
        commit(tmp_path, ["1 opens", "3 from main", "4 from side"], [])
    base = git(tmp_path, "rev-parse", "main")
    commit(tmp_path, ["1 opens", "3 from main"], [])  # side removes one
    git(tmp_path, "checkout", "-q", "main")
    commit(tmp_path, ["1 opens", "4 from side"], [])  # main removes the other
    start_merge(tmp_path, "side")
    commit(tmp_path, ["1 opens"], [])

    assert " drops " not in said(tmp_path, base)


def test_one_line_names_every_check_a_script_lost(tmp_path: Path) -> None:
    base = merged(tmp_path, (["1 opens", "3 at 100% width", "4 also"], []), (["1 opens"], []))
    commit(tmp_path, ["1 opens"], [])

    lines = [line for line in said(tmp_path, base, GITHUB_ACTIONS="true").splitlines() if " drops " in line]

    assert len(lines) == 1, lines
    assert '"3 at 100%25 width", "4 also"' in lines[0], lines


def test_in_ci_the_base_is_found_and_the_warning_is_an_annotation(tmp_path: Path) -> None:
    base = merged(tmp_path, (["1 opens", "2 saves", "3 ours"], []), (["1 opens", "2 saves"], []))
    commit(tmp_path, ["1 opens", "2 saves"], [])

    out = said(tmp_path, None, BASE_SHA=base, GITHUB_ACTIONS="true")

    assert "::warning::merge " in out, out
    assert f"read 1 merge(s) since {base[:9]}" in out, out
