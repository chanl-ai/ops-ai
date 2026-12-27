"""scripts/check_then_changes.py end to end on a throwaway repository, one test per way an expected line changes."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_then_changes", REPO / "scripts" / "check_then_changes.py")
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

STORY = """Feature: Approving a task
  Scenario: Maya approves
    Given James has started a run that waits for Maya
    When Maya approves the task
    Then the run finishes
    And the task shows approved by Maya
    And the task shows these values
      | field  | value |
      | amount | 4,512 |

  Scenario Outline: Maya reads a total
    When Maya opens the <case>
    Then she sees <total>

    Examples:
      | case    | total |
      | invoice | 120   |
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    story = tmp_path / check.FEATURES / "tasks" / "approve.feature"
    story.parent.mkdir(parents=True)
    story.write_text(STORY)
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, "test: a story")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PR_BODY", raising=False)
    return tmp_path, base


def run(base: str, body: str, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("PR_BODY", body)
    monkeypatch.setattr(sys, "argv", ["check_then_changes.py", "--base", base])
    return check.main()


def change(root: Path, old: str, new: str) -> None:
    story = root / check.FEATURES / "tasks" / "approve.feature"
    story.write_text(story.read_text().replace(old, new))
    commit(root, "test: change the story")


def test_a_rewritten_then_with_no_reason_is_refused(repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    root, base = repo
    change(root, "Then the run finishes", "Then the run stops")
    assert run(base, "Tidies the story.", monkeypatch) == 1


def test_a_rewritten_and_under_a_then_is_refused(repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    root, base = repo
    change(root, "And the task shows approved by Maya", "And the task shows done")
    assert run(base, "Tidies the story.", monkeypatch) == 1


def test_an_empty_reason_followed_by_other_text_is_refused(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, base = repo
    change(root, "Then the run finishes", "Then the run stops")
    assert run(base, "Expected behaviour changed:\nTest plan\n- ran it", monkeypatch) == 1


def test_a_real_reason_passes(repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    root, base = repo
    change(root, "Then the run finishes", "Then the run stops")
    assert run(base, "Expected behaviour changed: an approved run now stops at the payment step.", monkeypatch) == 0


def test_a_new_then_alone_needs_no_reason(repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    root, base = repo
    change(
        root,
        "    And the task shows approved by Maya\n",
        "    And the task shows approved by Maya\n    And Maya sees it\n",
    )
    assert run(base, "Adds a check.", monkeypatch) == 0


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("      | amount | 4,512 |", "      | amount | 4,000 |"),  # a value in a Then's table
        ("      | invoice | 120   |", "      | invoice | 100   |"),  # an Examples row
        ("  Scenario: Maya approves", "  @skip\n  Scenario: Maya approves"),  # a story switched off
        ("  Scenario Outline: Maya reads a total", "  @only\n  Scenario Outline: Maya reads a total"),
    ],
)
def test_a_changed_expected_value_or_a_switched_off_story_is_refused(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    root, base = repo
    change(root, old, new)
    assert run(base, "Tidies the story.", monkeypatch) == 1


def test_a_placeholder_reason_is_refused(repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    root, base = repo
    change(root, "Then the run finishes", "Then the run stops")
    assert run(base, "Expected behaviour changed: <why>", monkeypatch) == 1
    # A body sent from Windows or a web form ends its lines with CRLF.
    assert run(base, "Expected behaviour changed: <why>\r\nTest plan\r\n", monkeypatch) == 1
