"""scripts/pr_flow.py asking for a docs review on a pull request that changes a public page, by failure mode: a docs
change with no docs review passed the queue; a review given before the head moved to another page text still cleared
it; a comment that is not the two-line shape (`Docs review at <sha9>: pass`, then `Reader check: ...`) cleared it; a
comment from someone without write access cleared it; a new guide page went in with no `New page reason:` line in the
pull request body; a pass kept standing after a newer `changes`. A code-only change must still need no docs review.
The gate is `pr_flow.verdict_reasons`, the one function the queue run, `make queue` and `make requeue` all ask."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pr_flow

ROOT = Path(__file__).resolve().parents[2]
LEVELS = "strong ^secure/\n"
PAGES = "# a path that matches a page line needs a docs review\npage ^docs/guide/\npage ^changelog/[^/]+\\.json$\n"
PAGE = "# Install\n\nStatus: current.\n\nRun the installer.\n"
REASON = "New page reason: checked install.md, quickstart.md and support.md; none covers switching teams"
CHECK = "Reader check: a reader can now switch teams from the console without asking an admin"


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)


def git(repo: Path, *args: str) -> str:
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    return subprocess.run(
        ["git", "-C", str(repo), *ident, *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def save(repo: Path, message: str, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def pull_request(tmp_path: Path, change: dict[str, str]) -> tuple[Path, str]:
    """develop holds one guide page, the lists the gate reads and app.py; branch `pr` makes `change` in one commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    base = {"config/review-levels.txt": LEVELS, "config/docs-public-paths.txt": PAGES, "docs/guide/install.md": PAGE}
    save(repo, "develop", {**base, "app.py": "x = 1\n"})
    git(repo, "switch", "-q", "-c", "pr")
    return repo, save(repo, "pr", change)


def comment(body: str, minute: int = 6, actor: str = "rev") -> dict[str, str]:
    return {"event": "commented", "actor": actor, "at": f"2026-12-10T10:{minute:02d}:00Z", "body": body}


def code_pass(head: str) -> dict[str, str]:
    return comment(f"Code review at {head[:9]}, level standard: pass", minute=5)


def docs_pass(head: str, second: str = CHECK) -> dict[str, str]:
    return comment(f"Docs review at {head[:9]}: pass\n{second}")


def refusals(
    repo: Path,
    head: str,
    events: list[dict[str, str]],
    *,
    files: list[str],
    added: list[str] | None = None,
    body: str = "",
    writers: tuple[str, ...] | None = None,
    monkeypatch: pytest.MonkeyPatch,
    seam: str = "verdict",
) -> list[str]:
    """What the gate says about pull request 12 at `head`: its code verdict passes, `events` are the other comments."""
    log = [{"after": head, "timestamp": "2026-12-10T09:00:00Z"}]
    pr = {
        "base": "develop", "labels": ["reviewed"], "head": "feat/x", "author": "dev", "fork": False, "head_sha": head,
        "pushes": log, "files": files, "changed_files": len(files), "added": added or [], "body": body,
    }  # fmt: skip
    label = {"event": "labeled", "label": "reviewed", "actor": "rev", "at": "2026-12-10T10:00:00Z"}
    everything = [label, code_pass(head), *events]
    monkeypatch.setattr(pr_flow, "review_facts", lambda _n: (pr, everything, "2026-12-10T09:00:00Z"))
    monkeypatch.setattr(pr_flow, "permission_of", lambda who: "write" if writers is None or who in writers else "read")
    if seam == "queue":
        monkeypatch.setenv("GROUP_REF", "refs/heads/gh-readonly-queue/develop/pr-12-abc123")
        monkeypatch.setenv("QUEUE_BASE", "develop")
        monkeypatch.chdir(repo)
        return pr_flow.queue_review_reasons()
    return pr_flow.verdict_reasons(pr, everything, "develop", cwd=str(repo))


def says(reasons: list[str], *words: str) -> bool:
    return any(all(w in r for w in words) for r in reasons)


@pytest.mark.parametrize("seam", ["verdict", "queue"])
def test_a_public_page_change_with_no_docs_review_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seam: str
) -> None:
    repo, head = pull_request(tmp_path, {"docs/guide/install.md": PAGE + "More.\n"})
    reasons = refusals(repo, head, [], files=["docs/guide/install.md"], monkeypatch=monkeypatch, seam=seam)
    assert says(reasons, "docs review", "Docs review at", "Reader check:"), reasons


def test_a_docs_review_with_its_reader_check_on_the_head_clears_the_pull_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = pull_request(tmp_path, {"changelog/switch-teams.json": "{}\n"})
    assert refusals(repo, head, [docs_pass(head)], files=["changelog/switch-teams.json"], monkeypatch=monkeypatch) == []


def test_a_docs_review_given_before_the_page_text_changed_again_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, reviewed = pull_request(tmp_path, {"docs/guide/install.md": PAGE + "More.\n"})
    head = save(repo, "reword", {"docs/guide/install.md": PAGE + "More, reworded.\n"})
    reasons = refusals(repo, head, [docs_pass(reviewed)], files=["docs/guide/install.md"], monkeypatch=monkeypatch)
    assert says(reasons, "docs review", reviewed[:9]), reasons


@pytest.mark.parametrize(
    "text",
    [
        "Docs review at {sha}: pass",
        "Docs review at {sha}: pass\nReader check:",
        "Docs review at {sha}: pass\nReader check: ok",
        "Docs review at {sha}: pass\n\n" + CHECK,
        "Docs review at {sha}: pass, looks fine\n" + CHECK,
        "docs review at {sha}: pass\n" + CHECK,
        "Docs review at {sha7}: pass\n" + CHECK,
    ],
    ids=[
        "no-second-line",
        "empty-check",
        "one-word-check",
        "blank-line-between",
        "words-after-pass",
        "lowercase",
        "short-sha",
    ],
)
def test_a_docs_review_comment_that_is_not_the_two_line_shape_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    repo, head = pull_request(tmp_path, {"docs/guide/install.md": PAGE + "More.\n"})
    body = text.format(sha=head[:9], sha7=head[:7])
    reasons = refusals(repo, head, [comment(body)], files=["docs/guide/install.md"], monkeypatch=monkeypatch)
    assert says(reasons, "docs review"), reasons


def test_a_docs_review_from_someone_without_write_access_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = pull_request(tmp_path, {"docs/guide/install.md": PAGE + "More.\n"})
    events = [comment(docs_pass(head)["body"], actor="outsider")]
    reasons = refusals(repo, head, events, files=["docs/guide/install.md"], writers=("rev",), monkeypatch=monkeypatch)
    assert says(reasons, "docs review"), reasons


def test_a_changes_line_after_a_docs_pass_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, head = pull_request(tmp_path, {"docs/guide/install.md": PAGE + "More.\n"})
    events = [docs_pass(head), comment(f"Docs review at {head[:9]}: changes\nReader check: the steps skip a login", 8)]
    reasons = refusals(repo, head, events, files=["docs/guide/install.md"], monkeypatch=monkeypatch)
    assert says(reasons, "docs review", "changes"), reasons


def test_a_code_only_change_needs_no_docs_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, head = pull_request(tmp_path, {"app.py": "x = 2\n"})
    assert refusals(repo, head, [], files=["app.py", "docs/architecture/data.md"], monkeypatch=monkeypatch) == []


@pytest.mark.parametrize(
    ("body", "refused"),
    [
        ("", True),
        ("Adds a page.\nNew page reason:\n", True),
        ("New page reason: none fits", True),
        (REASON, False),
    ],
    ids=["no-line", "empty-line", "too-short", "names-pages-and-reason"],
)
def test_a_new_guide_page_needs_a_new_page_reason_line_in_the_pull_request_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, refused: bool
) -> None:
    repo, head = pull_request(tmp_path, {"docs/guide/switch-teams.md": PAGE})
    reasons = refusals(
        repo, head, [docs_pass(head)], files=["docs/guide/switch-teams.md"], added=["docs/guide/switch-teams.md"],
        body=body, monkeypatch=monkeypatch,
    )  # fmt: skip
    assert says(reasons, "docs/guide/switch-teams.md", "New page reason:") is refused, reasons


def test_the_facts_carry_the_body_and_the_added_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """review_facts with GitHub faked: the body text and the paths GitHub marks `added` reach the gate."""
    sha = "a" * 40
    repo_of = {"full_name": "o/r"}
    info = {
        "base": {"ref": "develop", "repo": repo_of}, "labels": [], "user": {"login": "dev"}, "changed_files": 2,
        "head": {"ref": "feat/x", "sha": sha, "repo": repo_of}, "body": REASON,
    }  # fmt: skip

    def gh(*args: str, **_kw: object) -> str:
        endpoint = next(a for a in args if a.startswith("repos/"))
        if "/timeline" in endpoint:
            return "[]\n"
        if endpoint.endswith("/files?per_page=100"):
            jq = args[args.index("--jq") + 1]
            return "docs/guide/new.md\n" if "added" in jq else "docs/guide/new.md\napp.py\n"
        return json.dumps(info)

    monkeypatch.setattr(pr_flow, "gh", gh)
    monkeypatch.setattr(pr_flow, "repo", lambda: "o/r")
    monkeypatch.setattr(pr_flow, "pushes", lambda _branch: [{"after": sha, "timestamp": "2026-12-10T09:00:00Z"}])
    pr, _events, _pushed = pr_flow.review_facts(12)
    assert pr["body"] == REASON
    assert pr["added"] == ["docs/guide/new.md"]


def test_the_real_list_of_public_pages_holds_the_guide_the_nav_and_the_changelog_fragments() -> None:
    read: Callable[[str], Any] = pr_flow.read_page_paths
    pages = read((ROOT / "config/docs-public-paths.txt").read_text())
    match = lambda path: any(p.search(path) for p in pages)  # noqa: E731
    assert all(match(p) for p in ("docs/guide/quickstart.md", "apps/docs/src/lib/nav.mjs", "changelog/x.json"))
    assert not any(match(p) for p in ("docs/architecture/data.md", "changelog/releases/2.0.0.json", "app.py"))
    assert all(isinstance(p, re.Pattern) for p in pages)


@pytest.mark.parametrize(
    "path",
    ["docs/deploy/upgrade.md", "docs/security/model-calls.md", "docs/reference/cli.md", "docs/welcome.md"],
)
def test_a_page_of_any_reader_tab_needs_a_docs_review_not_only_the_guide(path: str) -> None:
    pages = pr_flow.read_page_paths((ROOT / "config/docs-public-paths.txt").read_text())
    pr = {"files": [path], "changed_files": 1, "added": [], "body": ""}
    problems = pr_flow.docs_review_problems(pr, [], lambda _a: "write", pages, lambda _s: (True, ""))
    assert any("docs review" in p for p in problems), (path, problems)


def test_a_new_page_in_a_folder_of_any_reader_tab_needs_a_docs_review_and_a_new_page_reason() -> None:
    pages, new_pages = pr_flow.read_page_lists((ROOT / "config/docs-public-paths.txt").read_text())

    def problems(added: list[str], files: list[str] | None = None, body: str = "") -> list[str]:
        pr = {"files": files or added, "changed_files": 1, "added": added, "body": body}
        return pr_flow.docs_review_problems(
            pr, [], lambda _a: "write", pages, lambda _s: (True, ""), new_pages=new_pages
        )

    for path in ("docs/deploy/new-page.md", "docs/security/new-page.md", "docs/guide/use-cases/new-page.md"):
        assert any("New page reason" in p for p in problems([path])), path
        assert any("docs review" in p for p in problems([path])), path
    assert not any(
        "New page reason" in p
        for p in problems(["docs/deploy/a.md"], body="New page reason: install and upgrade checked, neither fits")
    )
    # An existing page of a reader folder that is not a reader page (Contributing) and is only edited needs neither.
    assert problems([], files=["docs/guide/demo-videos.md"]) == []
