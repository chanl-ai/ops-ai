"""CI and the nightly leave out a registry row marked draft (ci_usecases.NOT_RUN), so the use case lint holds which rows
may stay one, by failure mode: a draft row with nothing to run, or with code tabs only for a layer it does not list, is
refused; a row with a script or with code tabs passes unseen; a row stays on the waiting list after its script is gone
or after it is set current; the list grows."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import baseline_history  # pyright: ignore[reportMissingImports]
import check_usecases  # pyright: ignore[reportMissingImports]

SCRIPT = "scripts/test-uc-900-api.py"
PAGE = '| Id | `uc-900` |\n|---|---|\n\n## Steps\n\n### 1. Read\n\n```python tab="Python"\nassert read() == 1\n```\n'
LISTED = "draft uc-900: waits for its first run\n"


def _tree(root: Path, *, status: str = "draft", script: bool = False, page: bool = False, listed: str = "") -> Path:
    cases = root / "docs/usecases"
    (cases / "agents-service/scripts").mkdir(parents=True, exist_ok=True)
    (cases / "README.md").write_text(
        "| Id | Service | Title | Layers | Status |\n|---|---|---|---|---|\n"
        f"| uc-900 | agents-service | Refuse a late payee | api, sdk | {status} |\n"
    )
    if script:
        (cases / "agents-service" / SCRIPT).write_text('check("1 refused", r.status_code == 403, r.text)\n')
    if page:
        (cases / "agents-service/refuse-a-late-payee.md").write_text(PAGE)
    (root / "scripts").mkdir(exist_ok=True)
    (root / check_usecases.BASELINE).write_text(listed)
    return root


STALE = f"stale baseline entry, delete it from {check_usecases.BASELINE}: draft "


def _about_drafts(root: Path) -> list[str]:
    errors, _ = check_usecases.run(root, None)
    return [e for e in errors if e.startswith(("draft ", STALE))]


@pytest.mark.parametrize("tab", [None, "CLI"], ids=["nothing", "a tab for a layer the row does not list"])
def test_a_draft_row_with_nothing_to_run_is_not_refused(tmp_path: Path, tab: str | None) -> None:
    root = _tree(tmp_path, page=tab is not None)
    if tab:
        page = root / "docs/usecases/agents-service/refuse-a-late-payee.md"
        page.write_text(PAGE.replace('python tab="Python"', f'bash tab="{tab}"'))
    assert _about_drafts(root) == []


@pytest.mark.parametrize("has", ["script", "page"])
def test_a_draft_row_that_could_run_is_refused_unless_it_is_listed(tmp_path: Path, has: str) -> None:
    refused = _about_drafts(_tree(tmp_path, script=has == "script", page=has == "page"))
    assert [e.split(":")[0] for e in refused] == ["draft uc-900"], refused
    assert _about_drafts(_tree(tmp_path, script=has == "script", page=has == "page", listed=LISTED)) == []


@pytest.mark.parametrize(
    ("status", "script"), [("draft", False), ("current", True)], ids=["its script is gone", "it is set current"]
)
def test_a_listed_row_that_no_longer_needs_the_list_must_leave_it(tmp_path: Path, status: str, script: bool) -> None:
    root = _tree(tmp_path, status=status, script=script, listed=LISTED)
    assert _about_drafts(root) == [STALE + "uc-900"]


def test_a_row_added_to_the_list_needs_a_maintainers_review_and_one_taken_off_or_reworded_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> str:
        who = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t"}
        env = {**who, "GIT_COMMITTER_EMAIL": "t@t"}
        done = subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True, env=env)
        return done.stdout.strip()

    def commit(listed: str) -> None:
        _tree(tmp_path, listed=listed)
        git("add", ".")
        git("commit", "-qm", "c", "--allow-empty")

    monkeypatch.setenv(baseline_history.REVIEW_ENV, "required")
    monkeypatch.delenv(baseline_history.BASE_ENV, raising=False)
    git("init", "-q")
    commit(LISTED + "draft uc-901: why\ncheck uc-7: why\n")
    began = git("rev-parse", "HEAD")
    commit("draft uc-900: waits for a fixed page\ncheck uc-7: why\ncheck uc-8: another rule's list\n")
    assert check_usecases.commit_problems(tmp_path, began) == []
    commit(LISTED + "draft uc-902: why\ncheck uc-7: why\n")
    found = check_usecases.commit_problems(tmp_path, began)
    assert found and all("uc-902" in f and "awaiting maintainer review" in f for f in found), found
