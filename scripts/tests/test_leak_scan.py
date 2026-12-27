"""scripts/leak_scan.py end to end on a throwaway repository, one test per way a leak gets in."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("leak_scan", REPO / "scripts" / "leak_scan.py")
assert spec and spec.loader
leak_scan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leak_scan)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    (tmp_path / "config").mkdir()
    # Patterns written here, so a test never spells out a real word the scan hunts.
    (tmp_path / leak_scan.PATTERNS).write_text(
        "tracker-id \\bc-\\d{2,4}\\b\ntask-id \\bc-\\d{2,4} T\\d{3}\\b\nprobe-word zzprobeword\n"
    )
    (tmp_path / "app.py").write_text("# Retries twice (c\x2d101).\n")
    (tmp_path / leak_scan.BASELINE).write_text("tracker-id 1\n")
    git(tmp_path, "init", "-q")
    base = commit(tmp_path, "chore: start")
    monkeypatch.setattr(leak_scan, "ROOT", tmp_path)
    monkeypatch.delenv("PR_TITLE", raising=False)
    monkeypatch.delenv("PR_BODY", raising=False)
    return tmp_path, base


def test_a_clean_change_passes(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "other.py").write_text("# Retries twice, then gives up.\n")
    commit(root, "fix: give up after two retries")
    assert leak_scan.main(["--base", base]) == 0


def test_a_new_tracker_id_in_a_comment_is_refused(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "other.py").write_text("# Gives up after two retries (c\x2d999).\n")
    commit(root, "fix: give up after two retries")
    assert leak_scan.main(["--base", base]) == 1


def test_raising_the_baseline_to_fit_is_refused(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "other.py").write_text("# Gives up after two retries (c\x2d999).\n")
    (root / leak_scan.BASELINE).write_text("tracker-id 2\n")
    commit(root, "fix: give up after two retries")
    assert leak_scan.main([]) == 0
    assert leak_scan.main(["--base", base]) == 1


def test_a_commit_message_allows_no_match(repo: tuple[Path, str]) -> None:
    root, base = repo
    (root / "other.py").write_text("# Gives up after two retries.\n")
    commit(root, "fix: give up after two retries\n\nFor c\x2d999.")
    assert leak_scan.main(["--base", base]) == 1


def test_the_pull_request_text_allows_no_match(repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    _, base = repo
    monkeypatch.setenv("PR_BODY", "Built with zzprobeword.")
    assert leak_scan.main(["--base", base]) == 1


def test_only_lockfiles_and_generated_documents_are_skipped(repo: tuple[Path, str]) -> None:
    root, _ = repo
    (root / "uv.lock").write_text('hash = "c\x2d999"\n')
    (root / "openapi.json").write_text('{"description": "c\x2d998"}\n')
    commit(root, "chore: lock")
    assert leak_scan.main([]) == 0
    (root / "openapi.py").write_text('"""Generated from (c\x2d997)."""\n')
    commit(root, "chore: generate")
    assert leak_scan.main([]) == 1


# Ids are written with an escaped hyphen so the public-view scan does not read the fixtures as real ids.
GOOD_TITLE = "feat(documents), c\x2d1135: Read every upload as Markdown"


def test_a_card_id_is_allowed_in_the_pull_request_title(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, base = repo
    monkeypatch.setenv("PR_TITLE", GOOD_TITLE)
    assert leak_scan.main(["--base", base]) == 0


@pytest.mark.parametrize(
    "title",
    [
        "feat(documents), c\x2d1135: Read uploads",  # three words
        "feat(documents), c\x2d1135: Read every single upload as clean Markdown text now",  # eight words
        "feat(documents): c\x2d1135 Read every upload as Markdown",  # card id outside the pattern
        "feat(documents), c\x2d1135 T001: Read every upload as Markdown",  # task id
    ],
)
def test_a_card_title_that_breaks_the_pattern_is_refused(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    _, base = repo
    monkeypatch.setenv("PR_TITLE", title)
    assert leak_scan.main(["--base", base]) == 1


def test_an_old_title_without_a_card_warns_and_passes(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, base = repo
    monkeypatch.setenv("PR_TITLE", "fix(scripts): lane.sh default tree limit 12 to 25")
    assert leak_scan.main(["--base", base]) == 0
    assert "warning: pull request title" in capsys.readouterr().out


def test_a_card_id_is_still_refused_in_the_body_and_in_a_commit(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, base = repo
    monkeypatch.setenv("PR_TITLE", GOOD_TITLE)
    monkeypatch.setenv("PR_BODY", "Card c\x2d1135 asked for this.")
    assert leak_scan.main(["--base", base]) == 1
    monkeypatch.delenv("PR_BODY")
    (root / "other.py").write_text("x = 1\n")
    commit(root, "fix: x\n\nFor c\x2d1135.")
    assert leak_scan.main(["--base", base]) == 1


def test_a_gherkin_feature_line_passes_but_a_card_line_in_a_feature_file_is_caught(repo: tuple[Path, str]) -> None:
    root, _ = repo
    (root / leak_scan.PATTERNS).write_text("card-trailer ^\\s*(Card|Feature):\\s\n")
    (root / leak_scan.BASELINE).write_text("card-trailer 0\n")
    (root / "sign-in.feature").write_text("@sanity\nFeature: Signing in\n  Scenario: James signs in\n")
    commit(root, "test: a story")
    assert leak_scan.main([]) == 0
    (root / "approve.feature").write_text("Card: 12\nFeature: Approving a task\n")
    commit(root, "test: a story with a card line")
    assert leak_scan.main([]) == 1


def test_the_feature_line_exception_covers_only_feature_files_and_only_the_card_trailer(repo: tuple[Path, str]) -> None:
    root, _ = repo
    (root / leak_scan.PATTERNS).write_text("card-trailer ^\\s*(Card|Feature):\\s\ntracker-id \\bc-\\d{2,4}\\b\n")
    (root / leak_scan.BASELINE).write_text("card-trailer 0\ntracker-id 1\n")
    (root / "notes.md").write_text("Feature: Signing in\n")
    commit(root, "docs: a note")
    assert leak_scan.main([]) == 1
    (root / "notes.md").unlink()
    (root / "sign-in.feature").write_text("Feature: Signing in (c\x2d321)\n")
    commit(root, "test: a story naming a card")
    assert leak_scan.main([]) == 1
