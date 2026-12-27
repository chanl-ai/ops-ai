"""scripts/pr_flow.py judging a `reviewed` label after develop was merged into the pull request, by failure mode: a
clean merge of develop made the review start over; a change to the pull request's own diff kept a review it should
have lost; a conflict fix in a file of the diff kept it; a changed line moved to another place in the file kept it; a
checkout holding the commits but not their history could not compare them (gh faked, git real). Also the review
verdict the queue reads: a newest `changes`, a pass of a weaker level than the paths need, a missing or malformed line
and a line from someone without write access refuse; a stronger pass and a verdict carried over develop do not. And
the warning for two open pull requests that edit the same shared CI file. And the queue token that puts a red head back
in the queue: which call carries it, what a missing, empty or refused one leaves on the pull request, and which
workflow step is given it."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pr_flow
import pr_status

# Read before `_no_git_env` drops them: the push hook's export is no checkout, and they alone lead to its file list.
HOOK_GIT = {k: v for k, v in os.environ.items() if k.startswith("GIT_")}
APP = "".join(f"line{n} = {n}\n" for n in range(1, 9))
# The path list the gate reads from develop's tip; the tests plant their own so they do not depend on the real one.
LEVELS = "# a path that matches a strong line needs a strong review\nstrong ^secure/\n"
# The list of public pages the docs review reads from develop's tip; no test here changes a page.
PAGES = "page ^docs/guide/\n"


def installed_git() -> tuple[int, ...]:
    """The version of the git the gate runs: the newest on the machine, which may not be the first on PATH."""
    return tuple(int(n) for n in re.findall(r"\d+", pr_flow.git("version"))[:2])


def need_merge_tree() -> None:
    """The carry-over is one `git merge-tree --write-tree` (git 2.38); a person's older git refuses it, by design."""
    if installed_git() < (2, 38):
        pytest.skip("the carry-over needs git 2.38 or newer")


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit hook exports GIT_DIR and GIT_INDEX_FILE; the temporary repositories must not inherit them."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)


def git(repo: Path, *args: str, check: bool = True) -> str:
    ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(repo), *ident, *args], capture_output=True, text=True, check=check)
    return done.stdout.strip()


def save(repo: Path, message: str, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@dataclass
class Pr:
    repo: Path
    reviewed: str


def reviewed_pr(tmp_path: Path, *, merge_tree: bool = True) -> Pr:
    """develop holds app.py and other.py; branch `pr` (checked out) has one commit that changes line 6 of app.py."""
    if merge_tree:
        need_merge_tree()
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    save(
        repo,
        "develop",
        {
            "app.py": APP,
            "other.py": "x = 1\n",
            "config/review-levels.txt": LEVELS,
            "config/docs-public-paths.txt": PAGES,
        },
    )
    git(repo, "switch", "-q", "-c", "pr")
    return Pr(repo, save(repo, "pr", {"app.py": APP.replace("line6 = 6", "line6 = 66")}))


def advance_develop(pr: Pr, files: dict[str, str]) -> str:
    git(pr.repo, "switch", "-q", "develop")
    tip = save(pr.repo, "develop moves", files)
    git(pr.repo, "switch", "-q", "pr")
    return tip


def pushed(pr: Pr, head: str) -> list[dict[str, str]]:
    """The branch's pushes, newest first: the reviewed sha at 09:00 and, once it moved, the head at 11:00."""
    reviewed = {"after": pr.reviewed, "timestamp": "2026-12-10T09:00:00Z"}
    return [reviewed] if head == pr.reviewed else [{"after": head, "timestamp": "2026-12-10T11:00:00Z"}, reviewed]


def say(sha: str, level: str = "standard", result: str = "pass", actor: str = "rev", minute: int = 5) -> dict[str, str]:
    """A `commented` event of the timeline holding a review verdict line, at 10:<minute>."""
    body = f"Code review at {sha[:9]}, level {level}: {result}"
    return {"event": "commented", "actor": actor, "at": f"2026-12-10T10:{minute:02d}:00Z", "body": body}


def plant(
    monkeypatch: pytest.MonkeyPatch,
    pr: Pr,
    head: str,
    *,
    comments: list[dict[str, str]] | None = None,
    files: tuple[str, ...] = ("app.py",),
    writers: tuple[str, ...] | None = None,
    log: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """GitHub's answers for pull request 12, reviewed (label at 10:00) while its head was `pr.reviewed` (pushed at
    09:00), now at `head` (pushed at 11:00 when it moved, or as `log` says). The timeline also holds `comments` (a
    standard pass at the head when none are given) and the pull request changes `files`; only `writers` (everyone when
    None) have write access. Returns the pushes."""
    log = pushed(pr, head) if log is None else log
    info = {
        "base": "develop",
        "labels": ["reviewed"],
        "head": "feat/x",
        "author": "dev",
        "fork": False,
        "head_sha": head,
        "pushes": log,
        "files": list(files),
        "changed_files": len(files),
    }
    label = {"event": "labeled", "label": "reviewed", "actor": "rev", "at": "2026-12-10T10:00:00Z"}
    facts = (info, [label, *([say(head)] if comments is None else comments)], log[0]["timestamp"])
    monkeypatch.setattr(pr_flow, "review_facts", lambda _number: facts)
    monkeypatch.setattr(pr_flow, "permission_of", lambda who: "write" if writers is None or who in writers else "read")
    return log


def judge(monkeypatch: pytest.MonkeyPatch, pr: Pr, head: str, base: str, **given: Any) -> list[str]:
    """What the queue's `ready` job says about pull request 12 (see `plant` for `given`), with develop at `base`."""
    plant(monkeypatch, pr, head, **given)
    monkeypatch.setenv("GROUP_REF", "refs/heads/gh-readonly-queue/develop/pr-12-abc123")
    monkeypatch.setenv("QUEUE_BASE", base)
    monkeypatch.chdir(pr.repo)
    return pr_flow.queue_review_reasons()


def test_a_clean_develop_merge_keeps_the_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"app.py": APP.replace("line1 = 1", "# header\nline1 = 1"), "other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    assert judge(monkeypatch, pr, head, base) == []


def test_a_change_to_the_pull_requests_own_diff_after_the_review_drops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    reasons = judge(monkeypatch, pr, head, base)
    assert len(reasons) == 1
    assert "own diff changed" in reasons[0], reasons


def test_a_conflict_fix_in_a_file_of_the_diff_drops_the_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"app.py": APP.replace("line6 = 6", "line6 = 60")})
    # Develop and the pull request changed line 6 differently: the merge stops, and the fix keeps the pull request's.
    git(pr.repo, "merge", "-q", "--no-edit", "develop", check=False)
    head = save(pr.repo, "fix the conflict", {"app.py": APP.replace("line6 = 6", "line6 = 66")})
    reasons = judge(monkeypatch, pr, head, base)
    assert len(reasons) == 1
    assert "own diff changed" in reasons[0], reasons


def develop_tip(pr: Pr) -> str:
    return git(pr.repo, "rev-parse", "develop")


def test_a_newest_changes_verdict_after_a_pass_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    comments = [say(pr.reviewed, minute=5), say(pr.reviewed, result="changes", minute=20)]
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=comments)
    assert len(reasons) == 1
    assert "says changes" in reasons[0], reasons


def test_a_standard_pass_on_a_strong_path_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), files=("app.py", "secure/keys.py"))
    assert len(reasons) == 1
    assert "need a strong review" in reasons[0], reasons
    assert "secure/keys.py" in reasons[0], reasons


def test_a_strong_pass_clears_a_standard_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    assert judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[say(pr.reviewed, level="strong")]) == []


def before_levels(sha: str, result: str = "pass", minute: int = 5) -> dict[str, str]:
    """The verdict line a reviewer wrote before there were levels: no level in it."""
    return {**say(sha, minute=minute), "body": f"Code review at {sha[:9]}: {result}"}


def test_a_verdict_line_without_a_level_counts_as_a_standard_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    assert judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[before_levels(pr.reviewed)]) == []


def test_a_verdict_line_without_a_level_does_not_clear_a_strong_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    reasons = judge(
        monkeypatch, pr, pr.reviewed, develop_tip(pr), files=("secure/keys.py",), comments=[before_levels(pr.reviewed)]
    )
    assert len(reasons) == 1
    assert "need a strong review" in reasons[0], reasons
    assert "standard" in reasons[0], reasons


def test_a_changes_line_without_a_level_still_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    comments = [say(pr.reviewed, minute=5), before_levels(pr.reviewed, result="changes", minute=20)]
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=comments)
    assert len(reasons) == 1
    assert "says changes" in reasons[0], reasons


MALFORMED = {
    "a pass with a typo": "Code review at {sha}, level standard: passs",
    "a level that does not exist": "Code review at {sha}, level medium: pass",
    "a level that does not exist, in capitals": "CODE REVIEW AT {sha}, LEVEL MEDIUM: PASS",
    "a sha too short to name a commit": "Code review at abc, level standard: pass",
    "a result that is neither word": "Code review at {sha}, level standard: approved",
}
# Forms a person writes by hand that still read as a verdict: any case, a full stop or words after the result, and a
# capital sha; text on later lines is not part of the verdict.
READABLE = {
    "any case": "CODE REVIEW AT {sha}, LEVEL STANDARD: PASS",
    "a full stop": "Code review at {sha}, level standard: pass.",
    "words after the result": "Code review at {sha}, level standard: pass, looks fine",
    "a dash and words": "Code review at {sha}, level standard: pass - nothing blocking",
    "a capital sha": "Code review at {SHA}, level standard: pass",
    "lines after the first": "Code review at {sha}, level standard: pass\nOne nit on the docs, not blocking.",
}


def test_a_missing_verdict_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[])
    assert len(reasons) == 1
    assert "no review verdict" in reasons[0], reasons


@pytest.mark.parametrize("line", [pytest.param(line, id=name) for name, line in MALFORMED.items()])
def test_a_malformed_verdict_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str) -> None:
    pr = reviewed_pr(tmp_path)
    comment = {**say(pr.reviewed), "body": line.format(sha=pr.reviewed[:9])}
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[comment])
    assert len(reasons) == 1, reasons
    assert "no review verdict" in reasons[0] or "malformed" in reasons[0], reasons


def worded(pr: Pr, line: str, **given: Any) -> dict[str, str]:
    """A comment holding `line`, where {sha} is the first 9 of the reviewed commit and {SHA} the same in capitals."""
    sha = pr.reviewed[:9]
    return {**say(pr.reviewed, **given), "body": line.format(sha=sha, SHA=sha.upper())}


@pytest.mark.parametrize("line", [pytest.param(line, id=name) for name, line in READABLE.items()])
def test_a_verdict_line_may_be_in_any_case_and_end_in_other_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    pr = reviewed_pr(tmp_path)
    assert judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[worded(pr, line)]) == []


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("CODE REVIEW AT {sha}, LEVEL STANDARD: CHANGES", id="in capitals"),
        pytest.param("Code review at {sha}, level standard: changes, pass after the fix", id="a pass after it"),
        pytest.param("Code review at {sha}: changes.", id="with no level"),
    ],
)
def test_a_changes_line_refuses_however_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    pr = reviewed_pr(tmp_path)
    comments = [say(pr.reviewed, minute=5), worded(pr, line, minute=20)]
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=comments)
    assert len(reasons) == 1
    assert "says changes" in reasons[0], reasons


def test_a_verdict_below_the_first_line_of_a_comment_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    quoted = worded(pr, "Thanks for the change.\nCode review at {sha}, level standard: pass")
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[quoted])
    assert len(reasons) == 1
    assert "no review verdict" in reasons[0], reasons


def test_a_changes_line_below_a_pass_in_one_comment_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    both = worded(pr, "Code review at {sha}, level standard: pass\nCode review at {sha}, level standard: changes")
    assert judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[both]) == []


def test_a_newer_malformed_line_beats_an_older_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    garbled = {**say(pr.reviewed, minute=20), "body": f"Code review at {pr.reviewed[:9]}, level standard: pas"}
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[say(pr.reviewed, minute=5), garbled])
    assert len(reasons) == 1
    assert "malformed" in reasons[0], reasons


def test_a_verdict_from_someone_without_write_access_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    reasons = judge(
        monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[say(pr.reviewed, actor="stranger")], writers=("rev",)
    )
    assert len(reasons) == 1
    assert "no review verdict" in reasons[0], reasons


def test_a_verdict_on_the_reviewed_commit_still_covers_a_head_that_only_merged_develop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    assert judge(monkeypatch, pr, head, base, comments=[say(pr.reviewed)]) == []


def test_a_verdict_on_the_reviewed_commit_does_not_cover_a_head_with_another_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), comments=[say(pr.reviewed)])
    assert any("no review verdict" in r for r in reasons), reasons


def test_a_file_list_cut_short_by_github_needs_a_strong_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    monkeypatch.setattr(pr_flow, "FILE_LIST_CAP", 1)
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr))
    strong = [r for r in reasons if "need a strong review" in r]
    assert len(strong) == 1, reasons


def test_a_list_of_strong_paths_that_cannot_be_read_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    git(pr.repo, "switch", "-q", "develop")
    git(pr.repo, "rm", "-q", "config/review-levels.txt")
    git(pr.repo, "commit", "-q", "-m", "no list")
    base = develop_tip(pr)
    git(pr.repo, "switch", "-q", "pr")
    reasons = judge(monkeypatch, pr, pr.reviewed, base)
    assert len(reasons) == 1
    assert "review-levels.txt" in reasons[0], reasons
    assert "fails closed" in reasons[0], reasons


def test_a_pull_request_cannot_loosen_the_list_it_is_judged_by(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "loosen the list", {"config/review-levels.txt": "strong ^nothing/\n"})
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), files=("secure/keys.py",), comments=[say(head)])
    assert any("need a strong review" in r for r in reasons), reasons


def test_the_facts_hold_each_comment_and_every_changed_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """review_facts with GitHub faked: a verdict comment arrives with its text and author, and a path with a space in
    it stays one path."""
    sha = "a" * 40
    repo_of = {"full_name": "o/r"}
    info = {
        "base": {"ref": "develop", "repo": repo_of},
        "labels": [{"name": "reviewed"}],
        "head": {"ref": "feat/x", "sha": sha, "repo": repo_of},
        "user": {"login": "dev"},
        "changed_files": 2,
    }
    comment = {"event": "commented", "label": "", "actor": "rev", "at": "2026-12-10T10:05:00Z", "body": "verdict"}

    def gh(*args: str, **_kw: object) -> str:
        endpoint = next(a for a in args if a.startswith("repos/"))
        if "/timeline" in endpoint:
            return json.dumps([comment]) + "\n"
        return "app.py\nsecure/old name.py\n" if endpoint.endswith("/files?per_page=100") else json.dumps(info)

    monkeypatch.setattr(pr_flow, "gh", gh)
    monkeypatch.setattr(pr_flow, "repo", lambda: "o/r")
    monkeypatch.setattr(pr_flow, "pushes", lambda _branch: [{"after": sha, "timestamp": "2026-12-10T09:00:00Z"}])
    pr, events, _pushed = pr_flow.review_facts(12)
    assert events == [comment]
    assert pr["files"] == ["app.py", "secure/old name.py"]
    assert pr["changed_files"] == 2


@pytest.mark.skipif(shutil.which("jq") is None, reason="the filter is run by jq")
def test_the_timeline_filter_keeps_label_changes_and_comments_with_their_text() -> None:
    page = [
        {"event": "labeled", "label": {"name": "reviewed"}, "actor": {"login": "rev"}, "created_at": "t1"},
        {"event": "commented", "user": {"login": "rev2"}, "created_at": "t2", "body": "Code review at x"},
        {"event": "committed", "sha": "abc"},
    ]
    done = subprocess.run(
        ["jq", "-c", pr_flow.TIMELINE_JQ], input=json.dumps(page), capture_output=True, text=True, check=True
    )
    kept = json.loads(done.stdout)
    assert [(e["event"], e["actor"], e["body"]) for e in kept] == [
        ("labeled", "rev", ""),
        ("commented", "rev2", "Code review at x"),
    ]


def fake_git(folder: Path, version: str) -> Path:
    """A `git` in `folder` that appends its arguments to `git.log` beside it and answers any call with its version."""
    folder.mkdir()
    script = folder / "git"
    script.write_text(f'#!/bin/sh\necho "$@" >> "{folder}/git.log"\necho "git version {version}"\n')
    script.chmod(0o755)
    return script


def test_the_newest_git_on_the_machine_does_the_gates_git_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Mac's PATH leads to an old git while a newer one is installed; `make relabel` and the queue must compare
    with the same git, so every git call of the gate goes to the newest one. A git that prints no version is last."""
    fake_git(tmp_path / "broken", "unknown")
    fake_git(tmp_path / "old", "2.33.0")
    fake_git(tmp_path / "new", "2.54.0")
    monkeypatch.setenv("PATH", os.pathsep.join(str(tmp_path / name) for name in ("broken", "old", "new")))
    monkeypatch.setattr(pr_flow, "GIT_DIRS", (), raising=False)
    assert pr_flow.git("version").strip() == "git version 2.54.0"
    assert pr_flow.has_commit("abc", None) is True
    assert pr_flow.merged_tree("abc", "def") == "git version 2.54.0"
    called = (tmp_path / "new" / "git.log").read_text().splitlines()
    assert [line.split()[0] for line in called if not line.startswith("--version")] == [
        "version",
        "cat-file",
        "merge-tree",
    ]
    assert not (tmp_path / "old" / "git.log").read_text().replace("--version", "").strip()


def test_the_usual_system_folders_are_searched_beside_the_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_git(tmp_path / "old", "2.33.0")
    fake_git(tmp_path / "system", "2.54.0")
    monkeypatch.setenv("PATH", str(tmp_path / "old"))
    monkeypatch.setattr(pr_flow, "GIT_DIRS", (str(tmp_path / "missing"), str(tmp_path / "system")), raising=False)
    assert pr_flow.git("version").strip() == "git version 2.54.0"


@pytest.mark.parametrize("entry", ["planted", ".", ""])
def test_a_relative_folder_on_the_path_is_never_searched_for_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """The gate runs in a checkout of the pull request: a `git` in a folder it names relatively is the PR's own file."""
    fake_git(tmp_path / "old", "2.33.0")
    fake_git(tmp_path / "checkout", "9.99.0")
    fake_git(tmp_path / "checkout" / "planted", "9.98.0")
    monkeypatch.chdir(tmp_path / "checkout")
    monkeypatch.setenv("PATH", os.pathsep.join([entry, str(tmp_path / "old")]))
    monkeypatch.setattr(pr_flow, "GIT_DIRS", ("planted", str(tmp_path / "nowhere")), raising=False)
    assert pr_flow.git("version").strip() == "git version 2.33.0"
    assert not (tmp_path / "checkout" / "git.log").exists()
    assert not (tmp_path / "checkout" / "planted" / "git.log").exists()


REPO = Path(__file__).resolve().parents[2]


def test_the_gate_imports_only_the_standard_library() -> None:
    """ci.yml's `ready` job runs develop's pr_flow.py on its own, outside the checkout and isolated (`python3 -I`), so a
    module of the pull request's scripts/ cannot be imported. That is the whole gate only while it imports nothing
    from scripts/; one that does must be copied from develop beside it (and `-I` replaced) in the same change."""
    tree = ast.parse((REPO / "scripts/pr_flow.py").read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not [m for m in imported if m not in sys.stdlib_module_names and m != "__future__"], imported


# What a strong path is about, as words in a tracked file's path. The test below runs the real list over every tracked
# file that carries one, so a new access, sign-in, key, policy, tenancy, migration, retention or billing file that the
# list misses fails here, and a name that only looks alike has to be listed in STANDARD_ON_PURPOSE in a strong review.
SECURITY_WORDS = re.compile(
    r"(?i)(access|sign[-_]?in|auth(?!or)|polic|rego|tenan|secret|credential|oauth|saml|oidc|(^|[-_/])keys?([-_./]|$)"
    r"|migrat|retention|purge|erase|erasure|billing|^\.github|^deploy/)"
)
# Files with one of those words that stay standard. A document, a picture, a test (the source it checks is strong), mock
# data, an experiment, a dev-only tool or a sample, and a few names that only look alike.
STANDARD_ON_PURPOSE = re.compile(
    "|".join(
        [
            r"^(docs|changelog|examples|experiments|\.claude|\.cursor|builtin-plugins)/",
            r"(^|/)(tests?|__tests__|mock|experiments)/",
            r"\.(test|spec)\.[jt]sx?$",
            r"\.(png|jpe?g|svg|pdf|md)$",
            # The demo video scripts sign a sample person into a fake Salesforce for a recording, as sf_signin does.
            r"^scripts/(sample-team/|videos/|sf_signin\.py$)",
            r"^services/[^/]+/scripts/",
            r"^apps/console/src/components/shared/(delete-dialog|delete-files-dialog|setting/key-value-editor)\.tsx$",
            r"^scripts/roles_matrix\.py$",
        ]
    )
)
STANDARD_PATHS = [
    "apps/console/src/app/agents/page.tsx",
    "services/agents-service/src/ops_agents/api/chat.py",
    "services/agents-service/src/ops_agents/api/author_card.py",
    "docs/architecture/make.md",
    "README.md",
]


def tracked_files() -> list[str]:
    env = os.environ | HOOK_GIT
    out = subprocess.run(["git", "ls-files"], cwd=REPO, env=env, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def test_the_tracked_files_are_listed_from_an_export_that_is_no_checkout(tmp_path: Path) -> None:
    """The push hook runs this file in an export of the commit, with GIT_DIR naming a history folder of its own
    (scripts/hook-checks.sh)."""
    repo, export = tmp_path / "repo", tmp_path / "export"
    export.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "kept.txt").write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "kept.txt"], check=True)
    # The same order as under pytest: the module is imported with the hook's settings, then `_no_git_env` drops them.
    code = (
        "import os, pathlib, sys; sys.path.insert(0, sys.argv[1]); import test_pr_flow as t; "
        "[os.environ.pop(k) for k in list(os.environ) if k.startswith('GIT_')]; "
        "t.REPO = pathlib.Path(sys.argv[2]); print(t.tracked_files())"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(Path(__file__).parent), str(export)],
        env=os.environ | {"GIT_DIR": str(repo / ".git")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.stdout.strip() == "['kept.txt']", out.stdout + out.stderr


def test_every_tracked_file_named_for_a_strong_topic_needs_a_strong_review() -> None:
    strong = pr_flow.read_levels((REPO / pr_flow.LEVELS_FILE).read_text())
    about = [f for f in tracked_files() if SECURITY_WORDS.search(f) and not STANDARD_ON_PURPOSE.search(f)]
    assert len(about) > 400, f"the sweep found {len(about)} files; the words or the tree changed"
    missed = [f for f in about if pr_flow.level_needed({"files": [f], "changed_files": 1}, strong)[0] != "strong"]
    assert missed == [], f"{len(missed)} of {len(about)} files named for a strong topic need only a standard review"


def test_every_line_of_the_list_still_matches_a_tracked_file() -> None:
    files = tracked_files()
    lines = [
        x.split(None, 1)[1] for x in (REPO / pr_flow.LEVELS_FILE).read_text().splitlines() if x.startswith("strong ")
    ]
    dead = [x for x in lines if not any(re.search(x, f) for f in files)]
    assert dead == [], f"these lines point at nothing, after a folder was renamed or never existed: {dead}"


CODEOWNERS = ".github/CODEOWNERS"


def code_owner_entries(text: str) -> list[str]:
    """The paths of a CODEOWNERS file: `/dir/` for a folder and `/file` for one file, each from the repository root.
    GitHub reads more forms (globs, a name with no leading slash), and a form this reader skips would be an owned path
    it never checks, so any other form raises."""
    found = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry = line.split()[0]
        if not entry.startswith("/") or any(c in entry for c in "*?[]!\\"):
            raise ValueError(f"CODEOWNERS entry {entry!r} is not `/dir/` or `/file`")
        found.append(entry)
    return found


def code_owner_gaps(text: str, files: list[str], strong: list[re.Pattern[str]]) -> tuple[list[str], list[str]]:
    """(entries that name no tracked file, owned files that need only a standard review): the two ways the owners and
    config/review-levels.txt drift apart."""
    dead, standard = [], []
    for entry in code_owner_entries(text):
        owned = [f for f in files if (f.startswith(entry[1:]) if entry.endswith("/") else f == entry[1:])]
        if not owned:
            dead.append(entry)
        standard += [
            f for f in owned if pr_flow.level_needed({"files": [f], "changed_files": 1}, strong)[0] != "strong"
        ]
    return dead, sorted(set(standard))


def test_every_file_a_code_owner_must_approve_needs_a_strong_review() -> None:
    strong = pr_flow.read_levels((REPO / pr_flow.LEVELS_FILE).read_text())
    dead, standard = code_owner_gaps((REPO / CODEOWNERS).read_text(), tracked_files(), strong)
    assert dead == [], f"these CODEOWNERS entries name no tracked file: {dead}"
    assert standard == [], f"owned by the gate owners but a standard review in {pr_flow.LEVELS_FILE}: {standard}"


def test_a_code_owner_path_left_standard_and_a_dead_entry_are_both_found() -> None:
    text = "/scripts/gate.py @t/o\n/docs/\n/gone.txt @t/o\n"
    files = ["scripts/gate.py", "docs/a.md", "docs/b.md", "other.py"]
    dead, standard = code_owner_gaps(text, files, [re.compile(r"^scripts/")])
    assert (dead, standard) == (["/gone.txt"], ["docs/a.md", "docs/b.md"])
    for odd in ("scripts/gate.py @t/o", "/scripts/*.py @t/o", "!/docs/ @t/o"):
        with pytest.raises(ValueError):
            code_owner_entries(odd)


def test_ordinary_paths_stay_standard() -> None:
    strong = pr_flow.read_levels((REPO / pr_flow.LEVELS_FILE).read_text())
    got = {p: pr_flow.level_needed({"files": [p], "changed_files": 1}, strong)[0] for p in STANDARD_PATHS}
    assert got == dict.fromkeys(STANDARD_PATHS, "standard")


def test_the_scripts_the_commit_and_push_hooks_run_need_a_strong_review() -> None:
    # A hook runs on every builder's machine before a commit or push; the stand-in script is run by both.
    hook_scripts = [".githooks/pre-push", "scripts/verify-staged.sh", "scripts/hook-uv-shim.sh"]
    strong = pr_flow.read_levels((REPO / pr_flow.LEVELS_FILE).read_text())
    got = {p: pr_flow.level_needed({"files": [p], "changed_files": 1}, strong)[0] for p in hook_scripts}
    assert got == dict.fromkeys(hook_scripts, "strong")


def test_make_queue_judges_the_verdict_as_the_queue_run_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    git(pr.repo, "update-ref", "refs/remotes/origin/develop", develop_tip(pr))
    monkeypatch.setattr(pr_status, "ROOT", pr.repo)
    plant(monkeypatch, pr, pr.reviewed, comments=[say(pr.reviewed), say(pr.reviewed, result="changes", minute=20)])
    assert "says changes" in pr_status.review_verdict(12)
    plant(monkeypatch, pr, pr.reviewed)
    assert pr_status.review_verdict(12) == ""


ENQUEUED = '{"data":{"enqueuePullRequest":{"mergeQueueEntry":{"position":1,"state":"QUEUED"}}}}'


def queue_writes(monkeypatch: pytest.MonkeyPatch, pr: Pr, head: str, log: list[dict[str, str]]) -> list[str]:
    """`make queue` on pull request 12 with GitHub faked after `plant`: it is open at `head` and ci-ok is green.
    Returns each write the command makes, in order, as `remove reviewed`, `give reviewed` or
    `enqueue`; the gate's own reads (the label, the verdict, the carry-over) run for real."""
    git(pr.repo, "update-ref", "refs/remotes/origin/develop", develop_tip(pr))
    writes: list[str] = []
    state = {
        "state": "OPEN",
        "isDraft": False,
        "mergedAt": None,
        "id": "PR_12",
        "headRefOid": head,
        "headRefName": "feat/x",
        "labels": {"nodes": [{"name": "reviewed"}]},
    }

    def run(*cmd: str, **_kw: object) -> str:
        writes.append(
            "enqueue" if "graphql" in cmd else "give reviewed" if "labels[]=reviewed" in cmd else " ".join(cmd)
        )
        return ENQUEUED

    monkeypatch.setattr(pr_status, "ROOT", pr.repo)
    monkeypatch.setattr(pr_status, "prs", lambda nums: {nums[0]: state})
    monkeypatch.setattr(pr_status, "ci_ok", lambda _sha: "success")
    monkeypatch.setattr(
        pr_status, "remove_label", lambda _n, name: writes.append(f"remove {name}") or f"removed {name}"
    )
    monkeypatch.setattr(pr_status, "run", run)
    monkeypatch.setattr(pr_flow, "pushes", lambda _branch: log)
    return writes


def test_make_queue_gives_a_stale_reviewed_label_again_once_a_pass_names_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The label was given at 10:00 and the head, which changed the pull request's own diff, was pushed at 11:00: the
    queue drops the pull request for it, and adding a label that is already on makes no new event, so the label is
    lifted and given again before the enqueue."""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    log = plant(monkeypatch, pr, head)
    writes = queue_writes(monkeypatch, pr, head, log)
    pr_status.cmd_queue(["12", head[:9]])
    assert writes[:3] == ["remove reviewed", "give reviewed", "enqueue"]


def test_make_queue_gives_a_stale_reviewed_label_again_once_a_delta_verdict_names_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delta verdict is a verdict at the head: the reviewer read the added commit; the earlier pass covers the rest"""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    log = plant(monkeypatch, pr, head, comments=[say(pr.reviewed), delta_of(head, pr.reviewed)])
    writes = queue_writes(monkeypatch, pr, head, log)
    pr_status.cmd_queue(["12", head[:9]])
    assert writes[:3] == ["remove reviewed", "give reviewed", "enqueue"]


def test_make_queue_refuses_a_stale_label_when_the_pass_reaches_the_head_only_through_a_develop_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue's verdict rule stretches a pass over a push that only merged develop in; the label, given before the
    reviewed change, is not stretched with it, so a pass that does not name the head cannot stand for a new label."""
    pr = reviewed_pr(tmp_path)
    reviewed_change = save(
        pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")}
    )
    advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    log = [
        {"after": head, "timestamp": "2026-12-10T12:00:00Z"},
        {"after": reviewed_change, "timestamp": "2026-12-10T11:00:00Z"},
        {"after": pr.reviewed, "timestamp": "2026-12-10T09:00:00Z"},
    ]
    plant(monkeypatch, pr, head, comments=[say(reviewed_change)], log=log)
    writes = queue_writes(monkeypatch, pr, head, log)
    with pytest.raises(SystemExit, match="not after the head was pushed at"):
        pr_status.cmd_queue(["12", head[:9]])
    assert writes == []


def test_make_queue_refuses_a_label_older_than_the_head_push_with_the_queue_reason_and_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Label at 10:00, head pushed at 11:00 with a changed diff, and the only pass names the commit reviewed at 09:00:
    the queue's ready job would say so, so `make queue` says it in the queue's words and names the fix."""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    log = plant(monkeypatch, pr, head, comments=[say(pr.reviewed)])
    writes = queue_writes(monkeypatch, pr, head, log)
    with pytest.raises(SystemExit) as refused:
        pr_status.cmd_queue(["12", head[:9]])
    said = str(refused.value)
    assert "`reviewed` was given at 2026-12-10T10:00:00Z, not after the head was pushed at 2026-12-10T11:00:00Z" in said
    assert "a person re-adds `reviewed` after the last push" in said
    assert writes == []


def test_make_queue_enqueues_a_label_given_after_the_head_push_and_leaves_it_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    log = plant(monkeypatch, pr, pr.reviewed)
    writes = queue_writes(monkeypatch, pr, pr.reviewed, log)
    pr_status.cmd_queue(["12", pr.reviewed[:9]])
    assert "remove reviewed" not in writes
    assert "enqueue" in writes


def test_make_queue_leaves_a_label_the_queue_keeps_across_a_develop_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    log = plant(monkeypatch, pr, head)
    writes = queue_writes(monkeypatch, pr, head, log)
    pr_status.cmd_queue(["12", head[:9]])
    assert "remove reviewed" not in writes
    assert "enqueue" in writes


def fake_github(monkeypatch: pytest.MonkeyPatch, changed: dict[int, list[str]]) -> None:
    """`gh pr list` names the open pull requests; `gh api .../pulls/N/files` lists one pull request's files."""

    def gh(*args: str, **_kw: object) -> str:
        if args[:2] == ("pr", "list"):
            return "\n".join(str(n) for n in changed) + "\n"
        endpoint = next(a for a in args if "/pulls/" in a)
        return "\n".join(changed[int(endpoint.split("/pulls/")[1].split("/")[0])]) + "\n"

    monkeypatch.setattr(pr_flow, "gh", gh)
    monkeypatch.setattr(pr_flow, "repo", lambda: "o/r")


def test_two_open_pull_requests_on_one_ci_file_warn_the_newer_and_never_block(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github(
        monkeypatch,
        {
            5: ["scripts/pr_flow.py", "README.md"],
            9: ["docs/page.md", "scripts/other.py"],
            12: ["scripts/pr_flow.py", "make/checks.mk"],
        },
    )
    assert pr_flow.cmd_overlap(12) == 0
    out = capsys.readouterr().out
    assert "::warning" in out
    assert "#5" in out
    assert "scripts/pr_flow.py" in out
    assert "#9" not in out
    assert pr_flow.cmd_overlap(5) == 0
    assert "::warning" not in capsys.readouterr().out


def test_relabel_keeps_the_label_the_queue_would_keep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`make relabel` judges a label as the queue does: a push that only merged develop in leaves it on."""
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "update-ref", "refs/remotes/origin/develop", base)
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    removed: list[str] = []
    state = {
        "state": "OPEN",
        "mergedAt": None,
        "headRefOid": head,
        "headRefName": "feat/x",
        "labels": {"nodes": [{"name": "reviewed"}]},
        "commits": {"nodes": [{"commit": {"committedDate": "2026-12-10T11:00:00Z"}}]},
        "timelineItems": {"nodes": [{"createdAt": "2026-12-10T10:00:00Z", "label": {"name": "reviewed"}}]},
    }
    monkeypatch.setattr(pr_status, "graphql", lambda _body: {"pullRequest": state})
    monkeypatch.setattr(pr_status, "remove_label", lambda _n, name: removed.append(name) or f"removed {name}")
    monkeypatch.setattr(pr_status, "ROOT", pr.repo)
    monkeypatch.setattr(pr_flow, "pushes", lambda _branch: pushed(pr, head))
    pr_status.cmd_relabel(["12"])
    assert removed == []


def test_a_shallow_queue_checkout_fetches_what_it_compares(tmp_path: Path) -> None:
    """The queue's `ready` job checks out one commit; the reviewed sha, the head and develop's tip come by sha."""
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    git(pr.repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", "--branch", "pr", pr.repo.as_uri(), str(shallow))
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    assert not pr_flow.has_commit(pr.reviewed, str(shallow))
    assert pr_flow.carried_over(pr.reviewed, head, base, cwd=str(shallow)) == (True, "")


def test_a_shallow_checkout_that_already_holds_the_shas_is_still_unshallowed(tmp_path: Path) -> None:
    """The three commits are present but their parents are not, so the merge base is unknown until history comes."""
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    git(pr.repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", "--branch", "pr", pr.repo.as_uri(), str(shallow))
    git(shallow, "fetch", "-q", "--depth", "1", "origin", pr.reviewed, base)
    assert all(pr_flow.has_commit(sha, str(shallow)) for sha in (pr.reviewed, head, base))
    assert git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    assert pr_flow.carried_over(pr.reviewed, head, base, cwd=str(shallow)) == (True, "")


# Two functions that start alike: a change moved from one to the other has the same lines and a different meaning.
SRC = (
    "def admin(user):\n    check_auth(user)\n    return secret()\n\n"
    "def log(user):\n    check_auth(user)\n    return 'ok'\n\n" + "".join(f"x{n} = {n}\n" for n in range(40))
)


def reviewed_src_pr(tmp_path: Path, reviewed_text: str) -> Pr:
    """develop holds SRC and other.py; branch `pr` (checked out) has one commit that makes app.py `reviewed_text`."""
    need_merge_tree()
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    save(
        repo,
        "develop",
        {
            "app.py": SRC,
            "other.py": "x = 1\n",
            "config/review-levels.txt": LEVELS,
            "config/docs-public-paths.txt": PAGES,
        },
    )
    git(repo, "switch", "-q", "-c", "pr")
    return Pr(repo, save(repo, "pr", {"app.py": reviewed_text}))


def test_a_removed_line_moved_to_another_function_drops_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewed: the auth check is removed from log(). Pushed: it is removed from admin(); same changed lines."""
    pr = reviewed_src_pr(tmp_path, SRC.replace("    check_auth(user)\n    return 'ok'", "    return 'ok'"))
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = save(
        pr.repo, "move", {"app.py": SRC.replace("    check_auth(user)\n    return secret()", "    return secret()")}
    )
    reasons = judge(monkeypatch, pr, head, base)
    assert len(reasons) == 1
    assert "own diff changed" in reasons[0], reasons


def test_an_added_line_moved_to_another_function_drops_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewed: an early return is added to log(). Pushed: it is added to admin() instead; same changed lines."""
    pr = reviewed_src_pr(tmp_path, SRC.replace("def log(user):\n", "def log(user):\n    return True\n"))
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = save(pr.repo, "move", {"app.py": SRC.replace("def admin(user):\n", "def admin(user):\n    return True\n")})
    reasons = judge(monkeypatch, pr, head, base)
    assert len(reasons) == 1
    assert "own diff changed" in reasons[0], reasons


# Two functions with the same body and different names: a move of one over the other lets the same develop hunk fit
# either place, so the place it is applied at is a choice, and only a real three-way merge makes the right one.
FN = (
    "def {n}(user):\n    p = 1\n    q = 2\n    r = 3\n    s = 4\n    a = load(user)\n    b = shape(a)\n"
    "    t = 5\n    u = 6\n    v = 7\n    w = 8\n    return b\n\n"
)
FILL = "".join(f"z{k} = {k}\n" for k in range(30))
GUARD = ("    a = load(user)\n    b = shape(a)\n", "    a = load(user)\n    check_auth(user)\n    b = shape(a)\n")


def test_a_develop_change_that_lands_in_another_function_drops_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewed: public() moved above admin(). Develop then adds an auth check to admin(). The head records the check
    in public() instead, leaving admin() open: not what merging develop gives, so the review does not carry."""
    need_merge_tree()
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    develop_text = FN.format(n="admin") + FILL + FN.format(n="public")
    save(
        repo,
        "develop",
        {"app.py": develop_text, "config/review-levels.txt": LEVELS, "config/docs-public-paths.txt": PAGES},
    )
    git(repo, "switch", "-q", "-c", "pr")
    reviewed_text = FN.format(n="public") + FN.format(n="admin") + FILL
    pr = Pr(repo, save(repo, "pr", {"app.py": reviewed_text}))
    base = advance_develop(pr, {"app.py": develop_text.replace(*GUARD, 1)})
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "develop")
    wrong_place = reviewed_text.replace(*GUARD, 1)
    assert (repo / "app.py").read_text() != wrong_place, "the real merge must differ from the head under test"
    head = save(repo, "merge develop", {"app.py": wrong_place})
    assert git(repo, "rev-parse", f"{head}^2") == base
    reasons = judge(monkeypatch, pr, head, base)
    assert len(reasons) == 1
    assert "own diff changed" in reasons[0], reasons


def old_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    """The only `git` the gate can find reports `version` and hands every other call to the real one (the gate takes
    the newest git on the machine, so a real newer one beside the shim would win)."""
    real = shutil.which("git")
    shim = tmp_path / "shim"
    shim.mkdir()
    script = (
        f'#!/bin/sh\ncase "$1" in version|--version) echo "git version {version}"; exit 0;; esac\nexec {real} "$@"\n'
    )
    (shim / "git").write_text(script)
    (shim / "git").chmod(0o755)
    monkeypatch.setenv("PATH", str(shim))
    monkeypatch.setattr(pr_flow, "GIT_DIRS", ())


def test_git_older_than_2_38_refuses_the_carry_over_and_never_compares_another_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without `git merge-tree --write-tree` the label is dropped and a new review is asked for; a clean merge of
    develop, which carries on newer git, does not carry here. Develop changes a file of the pull request's diff; a file
    it leaves alone is compared byte for byte and needs no merge (test_git_older_than_2_38_keeps_a_verdict_while...)."""
    pr = reviewed_pr(tmp_path, merge_tree=False)
    base = advance_develop(pr, {"app.py": APP.replace("line1 = 1", "# header\nline1 = 1"), "other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    old_git(tmp_path, monkeypatch, "2.37.9")
    reasons = judge(monkeypatch, pr, head, base)
    assert len(reasons) == 1
    assert "2.38" in reasons[0], reasons


# A failed merge queue run, by failure mode: the retry re-ran the same batch on the same base, so a red carried by a
# pull request ahead failed again and dropped this one; a pull request red on its own re-entered without end; a new
# push could never re-enter; the drop comment did not say which pull request ahead may have carried the red.
QUEUE_HEAD = "b" * 40
BATCH = "c" * 40
# What a red from the runner looks like (an annotation, never a step's log) and what a red from the code looks like.
INFRA_LINE = "The runner has received a shutdown signal. This can happen when the runner service is stopped."
CODE_LINE = "FAILED tests/test_known_traps.py::test_every_folder_has_traps - AssertionError: no Known traps"
# A test of the code under test that sees a 5xx: the service answering 5xx is the red the code carries.
CODE_5XX_LINE = "FAILED usecases/agents/test_x.py::test_create - AssertionError: expected 201, got status 500"
# When the runs below started, and when a closed pause issue was closed relative to them.
EARLIER_STARTED = "2026-12-21T09:00:00Z"
JUDGED_STARTED = "2026-12-21T10:00:00Z"


class QueueGitHub:
    """gh as cmd_queue_failure calls it: the pull request's state, head and comments, the batch commit, the merges ahead
    of it, the run's failed jobs with their log line or annotation, the queue runs before it and the open pause issues.
    Writes (comment, merge, label, issue, rerun) are recorded, never sent.

    `line` is the failed job's first log line (`log=False`: gh returns no log, as it did for 2 of 2 failed queue runs
    tried); `annotations` are the failure annotations of its check run. `earlier` maps the id of each queue run before
    run 77 to the names of the jobs that failed in it (an empty list is a green run). `paused` is the number of an
    open pause issue. `closed_at` is when the newest closed pause issue was closed. `fails` are the leading arguments of
    the calls that fail, as gh does with a message and an exit (`("issue", "create")`, `("run", "view", "70")`)."""

    def __init__(
        self,
        comments: list[str],
        ahead: tuple[int, ...] = (),
        *,
        line: str = INFRA_LINE,
        log: bool = True,
        annotations: tuple[str, ...] = (),
        earlier: dict[str, list[str]] | None = None,
        earlier_pr: dict[str, int] | None = None,
        paused: int | None = None,
        closed_at: str | None = None,
        fails: tuple[tuple[str, ...], ...] = (),
    ) -> None:
        self.comments = comments
        self.ahead = ahead
        self.line = line
        self.log = log
        self.annotations = annotations
        self.earlier = earlier or {}
        self.earlier_pr = earlier_pr or {}
        self.paused = paused
        self.closed_at = closed_at
        self.fails = fails
        self.writes: list[tuple[str, ...]] = []

    def queue_branch(self, run_id: str) -> str:
        """The queue branch of a run: run 77 is pull request 12's, an earlier run is `earlier_pr`'s (default 700)."""
        number = 12 if run_id == "77" else self.earlier_pr.get(run_id, 700)
        return f"gh-readonly-queue/develop/pr-{number}-{'a' * 40}"

    def __call__(self, *args: str, **_kw: object) -> str:
        if any(args[: len(head)] == head for head in self.fails):
            raise SystemExit(f"gh {' '.join(args[:4])}: HTTP 502: Bad Gateway")
        if args[:2] == ("pr", "view"):
            body = [{"body": text} for text in self.comments]
            return json.dumps({"state": "OPEN", "isDraft": False, "headRefOid": QUEUE_HEAD, "comments": body})
        if args[:2] == ("run", "view") and "headSha" in args:
            return json.dumps({"headSha": BATCH})
        if args[:2] == ("run", "view") and "jobs" in args:
            red = self.earlier.get("77", ["checks"]) if args[2] == "77" else self.earlier[args[2]]
            jobs = [{"name": n, "databaseId": 500 + i, "conclusion": "failure"} for i, n in enumerate(red)]
            return json.dumps({"jobs": jobs})
        if args[:2] == ("run", "view"):
            return f"checks\tmake checks\t{self.line}\n" if self.log else ""
        if args[:2] == ("run", "list"):
            # Newest first, the run being judged included, as gh lists them.
            runs = {"77": ["checks"], **self.earlier}
            return json.dumps(
                [
                    {
                        "databaseId": int(i),
                        "conclusion": "failure" if red else "success",
                        "headBranch": self.queue_branch(i),
                        "startedAt": JUDGED_STARTED if i == "77" else EARLIER_STARTED,
                    }
                    for i, red in sorted(runs.items(), key=lambda kv: -int(kv[0]))
                ]
            )
        if args[:2] == ("issue", "list") and "closed" in args:
            return json.dumps([{"closedAt": self.closed_at}] if self.closed_at else [])
        if args[:2] == ("issue", "list"):
            return json.dumps([{"number": self.paused}] if self.paused else [])
        if args[:2] == ("issue", "create"):
            self.writes.append(args)
            return "https://github.com/o/r/issues/91\n"
        if args[0] == "api" and "/annotations" in " ".join(args):
            return json.dumps([{"annotation_level": "failure", "message": m} for m in self.annotations])
        if args[0] == "api" and "/compare/" in " ".join(args):
            return "".join(f"Merge pull request #{n} from x/y\n" for n in (*self.ahead, 12))
        self.writes.append(args)
        return ""


# The token that puts a head back in the queue, by failure mode: an enqueue made with the workflow's own token starts no
# merge_group run, so the pull request waited 90 minutes with nothing said. The put-back now needs QUEUE_TOKEN, a token
# GitHub lets start runs. Without one it hands the pull request to a person; with one, only the merge call carries it.
# Actions gives an unset secret to a step as the empty string, so "" is a missing token and never an enqueue with
# whatever `gh` falls back to. The head is queued once per head however the token is set, or a token that works would
# retry a red head without end.
WORKFLOW_TOKEN = "ghs_workflow_token_0000"
QUEUE_SECRET = "ghp_queue_secret_9999"
QUEUE_RUN_BRANCH = f"gh-readonly-queue/develop/pr-12-{QUEUE_HEAD}"
RETRY_WORKFLOW = REPO / ".github/workflows/queue-retry.yml"


def review_holds(monkeypatch: pytest.MonkeyPatch, reasons: list[str] | None = None) -> None:
    """Stand in for the review gate a put-back asks (pr_flow.review_reasons_of, whose own rules the verdict tests above
    judge): it gives `reasons`, none when the review holds."""
    monkeypatch.setattr(pr_flow, "review_reasons_of", lambda _number, _develop: reasons or [], raising=False)


def queue_failure(
    monkeypatch: pytest.MonkeyPatch,
    github: QueueGitHub,
    token: str | None = QUEUE_SECRET,
    reasons: list[str] | None = None,
) -> None:
    """cmd_queue_failure on the queue run of pull request 12 with `gh` faked whole; `token` is the QUEUE_TOKEN secret
    (None: the repository has none). Which token each call carries is judged by `run_queue_failure` instead."""
    monkeypatch.delenv("QUEUE_TOKEN", raising=False)
    review_holds(monkeypatch, reasons)
    if token is not None:
        monkeypatch.setenv("QUEUE_TOKEN", token)
    monkeypatch.setattr(pr_flow, "gh", github)
    monkeypatch.setattr(pr_flow, "repo", lambda: "o/r")
    pr_flow.cmd_queue_failure("77", 1, "failure", branch=QUEUE_RUN_BRANCH, url="https://run/77", dry=False)


def test_a_first_red_puts_the_pull_request_back_on_a_fresh_batch_and_never_reruns_the_old_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github = QueueGitHub(comments=[])
    queue_failure(monkeypatch, github)
    assert not [w for w in github.writes if w[:2] == ("run", "rerun")], github.writes
    assert ("pr", "merge", "12", "--auto", "--merge") in github.writes, github.writes
    marks = [w for w in github.writes if w[:2] == ("pr", "comment") and QUEUE_HEAD in w[-1]]
    assert len(marks) == 1, github.writes


@pytest.mark.parametrize("token", [QUEUE_SECRET, None], ids=["token set", "no token"])
def test_a_second_red_on_the_same_head_drops_it_and_names_the_pull_request_ahead(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    github = QueueGitHub(comments=[pr_flow.put_back_mark(QUEUE_HEAD)], ahead=(640,))
    queue_failure(monkeypatch, github, token)
    assert ("pr", "merge", "12", "--auto", "--merge") not in github.writes, github.writes
    drop = next(w[-1] for w in github.writes if w[:2] == ("pr", "comment"))
    assert "#640" in drop, drop
    assert any(w[0] == "api" and "labels[]=queue-failed" in w for w in github.writes), github.writes


def test_a_first_red_is_not_put_back_while_its_review_does_not_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """The put-back enqueues with auto-merge, which asks no review question: thirteen heads whose label or verdict no
    longer held went back into the queue and failed `ready` alone. The review gate `make queue` applies runs first, and
    a head that fails it goes to a person with the reason."""
    github = QueueGitHub(comments=[])
    queue_failure(monkeypatch, github, reasons=["#12: no review verdict covers the head"])
    assert ("pr", "merge", "12", "--auto", "--merge") not in github.writes, github.writes
    said = [w[-1] for w in github.writes if w[:2] == ("pr", "comment")]
    assert len(said) == 1 and "no review verdict covers the head" in said[0], said
    assert "queue-put-back" not in said[0], said
    assert any(w[0] == "api" and "labels[]=queue-failed" in w for w in github.writes), github.writes


def test_the_retry_job_fetches_develop_for_the_review_gate_it_asks() -> None:
    """The job checks out the default branch, which holds no develop: the gate reads the strong-path list and compares
    diffs against develop's tip, so the job fetches it and names it to the one step that runs the script."""
    _workflow, job = retry_workflow()
    fetches = [s for s in job["steps"] if "git fetch" in s.get("run", "") and "develop" in s.get("run", "")]
    assert fetches, "no step fetches develop"
    runner = next(s for s in job["steps"] if "pr_flow.py queue-failure" in s.get("run", ""))
    assert runner["env"].get("QUEUE_BASE") == "origin/develop"


def test_a_red_after_a_new_push_puts_the_new_head_back_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    github = QueueGitHub(comments=[pr_flow.put_back_mark("d" * 40)])
    queue_failure(monkeypatch, github)
    assert ("pr", "merge", "12", "--auto", "--merge") in github.writes, github.writes


# One retry, and only for the runner: 11 of the 13 queue runs that failed only at `ready` were two pull requests put
# back 5 and 6 times, and a retry of a red the code carries lands on the same red.
@pytest.mark.parametrize("code_line", [CODE_LINE, CODE_5XX_LINE], ids=["a failed test", "a test that sees a 5xx"])
def test_a_red_the_code_carries_is_handed_to_a_person_at_once_and_never_put_back(
    monkeypatch: pytest.MonkeyPatch, code_line: str
) -> None:
    github = QueueGitHub(comments=[], line=code_line)
    queue_failure(monkeypatch, github)
    assert ("pr", "merge", "12", "--auto", "--merge") not in github.writes, github.writes
    said = [w[-1] for w in github.writes if w[:2] == ("pr", "comment")]
    assert len(said) == 1 and code_line in said[0] and "make requeue PR=12" in said[0], said
    assert "queue-put-back" not in said[0], "no put-back mark: the head was not put back"
    assert any(w[0] == "api" and "labels[]=queue-failed" in w for w in github.writes), github.writes


@pytest.mark.parametrize(
    ("line", "runner_fault"),
    [
        (INFRA_LINE, True),
        ("fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host: github.com", True),
        ("error: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502", True),
        (CODE_5XX_LINE, False),
        ("FAILED tests/test_api.py::test_get - RuntimeError: HTTP 502 from platform-service", False),
        ("E   httpx.HTTPStatusError: status: 503", False),
        ("FAILED tests/test_hosts.py::test_bad_host - gaierror: Temporary failure in name resolution", False),
        ("The job has exceeded the maximum execution time of 60m0s", False),
    ],
    ids=[
        "a shutdown signal",
        "a host the runner cannot resolve",
        "a download the network answers with 5xx",
        "a test that sees a 5xx",
        "a test whose service answers 502",
        "a pytest detail line with a 503",
        "a test that resolves a bad host",
        "a job timeout, which is a hang the code carries",
    ],
)
def test_only_a_runner_or_network_line_outside_a_tests_own_output_is_a_runner_fault(
    line: str, runner_fault: bool
) -> None:
    assert pr_flow.infrastructure_failure([("checks", line)]) is runner_fault


def test_a_failed_job_whose_log_gh_cannot_read_is_named_from_its_annotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner's own failures (a shutdown, a lost connection) are annotations, and `gh run view --log-failed` printed
    nothing for the two failed queue runs tried, so the comment said 'no log of a failed step'."""
    github = QueueGitHub(comments=[], log=False, annotations=(INFRA_LINE,))
    monkeypatch.setattr(pr_flow, "gh", github)
    monkeypatch.setattr(pr_flow, "repo", lambda: "o/r")
    assert pr_flow.failures("77") == [("checks", INFRA_LINE)]


def test_a_job_that_only_sums_up_the_others_is_not_named_as_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = [
        {"name": name, "conclusion": "failure", "databaseId": n} for n, name in enumerate(["checks", "verify", "ci-ok"])
    ]
    monkeypatch.setattr(pr_flow, "gh", lambda *a, **k: json.dumps({"jobs": jobs}))
    assert pr_flow.red_jobs("77") == [("checks", 0)]


@pytest.mark.parametrize(
    ("earlier", "paused"),
    [({"70": ["checks"]}, True), ({"70": ["console"]}, False), ({"70": []}, False)],
    ids=["same job red in the group before", "another job red", "the group before was green"],
)
def test_the_same_job_red_in_two_queue_groups_in_a_row_pauses_the_queue_and_requeues_nothing(
    monkeypatch: pytest.MonkeyPatch, earlier: dict[str, list[str]], paused: bool
) -> None:
    """Each red here is a runner sign, which alone is put back once; the repeat of one job across groups means the
    cause is not one pull request's."""
    github = QueueGitHub(comments=[], earlier=earlier)
    queue_failure(monkeypatch, github)
    merged = ("pr", "merge", "12", "--auto", "--merge") in github.writes
    issues = [w for w in github.writes if w[:2] == ("issue", "create")]
    assert merged != paused, github.writes
    assert len(issues) == (1 if paused else 0), github.writes
    if paused:
        assert "queue-paused" in issues[0] and "checks" in " ".join(issues[0]), issues
        said = [w[-1] for w in github.writes if w[:2] == ("pr", "comment")]
        assert len(said) == 1 and "paused" in said[0] and "make requeue PR=12" in said[0], said


def test_a_part_that_is_red_again_after_the_part_count_changed_is_still_a_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A test job is named i/n and n follows the seconds table, so the same red can come back under another name."""
    earlier = {"77": ["agents-service test 3/7"], "70": ["agents-service test 3/6"]}
    github = QueueGitHub(comments=[], earlier=earlier)
    queue_failure(monkeypatch, github)
    assert [w for w in github.writes if w[:2] == ("issue", "create")], github.writes


def test_a_red_carried_by_the_pull_request_ahead_in_the_batch_is_not_a_second_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run 50834135282 (pull request 756) failed 3 jobs that the run of 745 had failed three minutes before, and 745
    was ahead of 756 in its batch: one red, seen once per entry, would have paused the queue."""
    github = QueueGitHub(comments=[], ahead=(640,), earlier={"70": ["checks"]}, earlier_pr={"70": 640})
    queue_failure(monkeypatch, github)
    assert ("pr", "merge", "12", "--auto", "--merge") in github.writes, github.writes
    assert not [w for w in github.writes if w[:2] == ("issue", "create")], github.writes


@pytest.mark.parametrize(
    ("closed_at", "paused"),
    [("2026-12-21T09:30:00Z", False), ("2026-12-21T08:00:00Z", True)],
    ids=["closed after the earlier red run", "closed before the earlier red run"],
)
def test_a_closed_pause_forgets_the_queue_runs_from_before_it_was_closed(
    monkeypatch: pytest.MonkeyPatch, closed_at: str, paused: bool
) -> None:
    """Someone fixed the cause and closed the issue; the run that caused the pause is still the run before the next red,
    and the next red of the same job, even one pull request's own, must not open the pause again."""
    github = QueueGitHub(comments=[], earlier={"70": ["checks"]}, closed_at=closed_at)
    queue_failure(monkeypatch, github)
    merged = ("pr", "merge", "12", "--auto", "--merge") in github.writes
    issues = [w for w in github.writes if w[:2] == ("issue", "create")]
    assert merged != paused, github.writes
    assert len(issues) == (1 if paused else 0), github.writes


# A gh error in the pause's own reads and writes used to end the run before the hand-off, so the pull request got no
# comment and no queue-failed label and nobody was told.
@pytest.mark.parametrize(
    "fails",
    [(("issue", "create"),), (("run", "view", "70"),)],
    ids=["the pause issue cannot be opened", "the run before cannot be read"],
)
def test_a_gh_error_in_the_pause_check_still_hands_the_pull_request_to_a_person(
    monkeypatch: pytest.MonkeyPatch, fails: tuple[tuple[str, ...], ...]
) -> None:
    github = QueueGitHub(comments=[], earlier={"70": ["checks"]}, fails=fails)
    queue_failure(monkeypatch, github)
    assert ("pr", "merge", "12", "--auto", "--merge") not in github.writes, github.writes
    said = [w[-1] for w in github.writes if w[:2] == ("pr", "comment")]
    assert len(said) == 1 and "make requeue PR=12" in said[0] and "queue-put-back" not in said[0], said
    assert any(w[0] == "api" and "labels[]=queue-failed" in w for w in github.writes), github.writes


def test_an_open_pause_holds_every_put_back_and_opens_no_second_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    github = QueueGitHub(comments=[], paused=90)
    queue_failure(monkeypatch, github)
    assert ("pr", "merge", "12", "--auto", "--merge") not in github.writes, github.writes
    assert not [w for w in github.writes if w[:2] == ("issue", "create")], github.writes
    said = [w[-1] for w in github.writes if w[:2] == ("pr", "comment")]
    assert len(said) == 1 and "#90" in said[0], said


@dataclass
class GhCall:
    """One `gh` process: its arguments and the environment it would get. The environment is left out of the repr, so a
    failed assertion that prints a call never prints the machine's variables (a developer's shell holds real tokens)."""

    args: tuple[str, ...]
    env: dict[str, str] = field(repr=False)


class GhProcesses:
    """Every `gh` process the code starts, seen where it starts (`subprocess.run`): its arguments and the environment
    it would get, which is `env` when one is passed and this process's own otherwise. A test therefore sees which
    token each call carries without naming how the code hands it over. `github` answers the reads; a merge call
    fails when asked."""

    def __init__(self, github: QueueGitHub, refuse_merge: bool = False) -> None:
        self.github = github
        self.refuse_merge = refuse_merge
        self.calls: list[GhCall] = []

    def __call__(self, cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "gh", cmd
        args = tuple(str(a) for a in cmd[1:])
        env = dict(kw["env"]) if kw.get("env") is not None else dict(os.environ)
        self.calls.append(GhCall(args, env))
        if self.refuse_merge and args[:2] == ("pr", "merge"):
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 401: Bad credentials")
        return subprocess.CompletedProcess(cmd, 0, self.github(*args), "")

    def with_head(self, *head: str) -> list[GhCall]:
        return [call for call in self.calls if call.args[: len(head)] == head]

    def comments_on_12(self) -> list[str]:
        return [call.args[-1] for call in self.with_head("pr", "comment", "12")]

    def labelled_queue_failed(self) -> bool:
        labels = self.with_head("api", "-X", "POST", "repos/o/r/issues/12/labels")
        return any("labels[]=queue-failed" in call.args for call in labels)


def run_queue_failure(
    monkeypatch: pytest.MonkeyPatch,
    github: QueueGitHub,
    *,
    token: str | None,
    branch: str = QUEUE_RUN_BRANCH,
    refuse_merge: bool = False,
    app_set: str | None = None,
) -> tuple[GhProcesses, int]:
    """cmd_queue_failure as the workflow runs it: the workflow's token in GH_TOKEN and the QUEUE_TOKEN secret beside it
    (None: no such secret; "": what Actions gives a step for an unset one). `app_set` is QUEUE_APP_SET, the workflow's
    "true" when both App secrets are stored (None: not passed at all). Returns the processes it started and the
    exit status (a `gh` that failed ends the run with a message, which counts as 1)."""
    monkeypatch.setenv("GH_TOKEN", WORKFLOW_TOKEN)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("QUEUE_TOKEN", raising=False)
    monkeypatch.delenv("QUEUE_APP_SET", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    review_holds(monkeypatch)
    if token is not None:
        monkeypatch.setenv("QUEUE_TOKEN", token)
    if app_set is not None:
        monkeypatch.setenv("QUEUE_APP_SET", app_set)
    processes = GhProcesses(github, refuse_merge)
    monkeypatch.setattr(subprocess, "run", processes)
    try:
        rc = pr_flow.cmd_queue_failure("77", 1, "failure", branch=branch, url="https://run/77", dry=False)
    except SystemExit as stop:
        rc = stop.code if isinstance(stop.code, int) else 1
    return processes, rc


def token_of(env: dict[str, str]) -> str | None:
    """The token `gh` takes from an environment: GH_TOKEN before GITHUB_TOKEN."""
    return env.get("GH_TOKEN") or env.get("GITHUB_TOKEN")


@pytest.mark.parametrize("secret", [None, "", "  "], ids=["no secret", "empty secret", "blank secret"])
def test_a_first_red_without_a_queue_token_hands_the_pull_request_to_a_person_and_queues_nothing(
    monkeypatch: pytest.MonkeyPatch, secret: str | None
) -> None:
    """The comment is what the 90-minute silence lacked. It names the command with the real number and carries no
    put-back mark, since the head was not put back: a person's `make requeue` that fails again is the head's second try
    under a working token. The run stays green, because a repository without the secret is unconfigured, not broken."""
    processes, rc = run_queue_failure(monkeypatch, QueueGitHub(comments=[]), token=secret)
    assert not processes.with_head("pr", "merge"), "a merge call without a queue token enqueues with the workflow token"
    said = processes.comments_on_12()
    assert len(said) == 1 and "make requeue PR=12" in said[0] and "https://run/77" in said[0], said
    assert "queue-put-back" not in said[0], said
    assert processes.labelled_queue_failed(), processes.calls
    assert rc == 0


@pytest.mark.parametrize("secret", [None, ""], ids=["no token output", "empty token output"])
def test_a_first_red_after_the_app_made_no_token_hands_off_and_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, secret: str | None
) -> None:
    """The mint step may fail without failing the job, so a wrong App key, a wrong id or a removed installation reaches
    the script as no token. With both App secrets stored (QUEUE_APP_SET "true") that is a broken credential, unlike a
    repository with none: the pull request still gets the hand-off, and the run goes red so the App's owner sees it."""
    processes, rc = run_queue_failure(monkeypatch, QueueGitHub(comments=[]), token=secret, app_set="true")
    assert not processes.with_head("pr", "merge"), "a merge call without a queue token enqueues with the workflow token"
    said = processes.comments_on_12()
    assert len(said) == 1 and "make requeue PR=12" in said[0] and "https://run/77" in said[0], said
    assert "queue-put-back" not in said[0], said
    assert processes.labelled_queue_failed(), processes.calls
    assert rc != 0, "a wrong App key gives a green run"


@pytest.mark.parametrize(
    ("branch", "merges"), [(QUEUE_RUN_BRANCH, True), ("develop", False)], ids=["queue run", "develop push"]
)
def test_the_queue_token_reaches_the_merge_call_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], branch: str, merges: bool
) -> None:
    """Only the call that enqueues needs a token that starts runs. The comment, label and read calls and the rerun of a
    develop push keep the workflow's token, and the secret is in no argument, comment or output."""
    processes, rc = run_queue_failure(monkeypatch, QueueGitHub(comments=[]), token=QUEUE_SECRET, branch=branch)
    assert rc == 0
    merge = processes.with_head("pr", "merge")
    assert bool(merge) == merges, processes.calls
    assert bool(processes.with_head("run", "rerun")) == (not merges), processes.calls
    for call in merge:
        assert token_of(call.env) == QUEUE_SECRET, ("the merge call is sent with the workflow token", call)
    for call in processes.calls:
        assert QUEUE_SECRET not in " ".join(call.args), ("the secret is in an argument", call)
        if call.args[:2] != ("pr", "merge"):
            assert not any(QUEUE_SECRET in value for value in call.env.values()), ("the secret reaches", call)
            assert token_of(call.env) == WORKFLOW_TOKEN, (
                "a call that needs no queue token lost the workflow token",
                call,
            )
    seen = capsys.readouterr()
    assert QUEUE_SECRET not in seen.out + seen.err + "".join(processes.comments_on_12())


def test_a_queue_token_the_merge_call_refuses_is_said_on_the_pull_request_and_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A token that expired or lost its scope fails the merge call after the put-back comment went up, so the pull
    request would claim it is queued again while it is out. It ends with the hand-off comment and the label, and the run
    goes red so the person who owns the secret sees it too."""
    processes, rc = run_queue_failure(monkeypatch, QueueGitHub(comments=[]), token=QUEUE_SECRET, refuse_merge=True)
    said = processes.comments_on_12()
    assert any("make requeue PR=12" in body for body in said), said
    assert processes.labelled_queue_failed(), processes.calls
    assert rc != 0
    seen = capsys.readouterr()
    assert QUEUE_SECRET not in seen.out + seen.err + "".join(said)


def retry_workflow() -> tuple[dict[str, Any], dict[str, Any]]:
    workflow = yaml.safe_load(RETRY_WORKFLOW.read_text())
    return workflow, workflow["jobs"]["retry"]


def test_the_workflow_hands_the_queue_token_to_the_one_step_that_runs_the_script() -> None:
    """A token in the workflow's or the job's `env`, in a `run` line or in the checkout step would reach steps that do
    not need it. The name is pinned, not where it comes from: a repository secret or one minted by an earlier step."""
    workflow, job = retry_workflow()
    assert "QUEUE_TOKEN" not in str(workflow.get("env", {})) + str(job.get("env", {}))
    holders = [s for s in job["steps"] if "QUEUE_TOKEN" in s.get("env", {})]
    assert len(holders) == 1, "exactly one step is given QUEUE_TOKEN"
    step = holders[0]
    assert "pr_flow.py queue-failure" in step["run"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}", "the workflow's token stays the default for every call"
    assert "QUEUE_TOKEN" not in step["run"] and "${{" not in step["run"]
    for other in job["steps"]:
        if other is not step and not other.get("uses", "").startswith("actions/create-github-app-token@"):
            assert "QUEUE_TOKEN" not in str(other) and "secrets." not in str(other), other


def test_the_job_that_holds_the_queue_token_never_runs_code_from_a_pull_request() -> None:
    """The token is safe because the workflow starts from the default branch's file, only for queue and develop runs,
    and checks out the default branch. A run of a pull request (a fork's included) or a checkout of the run's head would
    put a pull request's code beside the token. Unchanged today; it holds the line while the token is added."""
    workflow, job = retry_workflow()
    assert list(workflow.get("on", workflow.get(True))) == ["workflow_run"]
    cond = job["if"]
    assert "workflow_run.event == 'merge_group'" in cond and "pull_request" not in cond
    assert "workflow_run.event == 'push'" in cond and "workflow_run.head_branch == 'develop'" in cond
    for step in job["steps"]:
        if "checkout" in step.get("uses", ""):
            assert not {"ref", "repository"} & set(step.get("with", {})), step
        assert "workflow_run.head_" not in str(step.get("with", {})) + step.get("run", ""), step
        assert "${{" not in step.get("run", ""), "an expression in a run line is shell text a pull request can write"


# A verdict is bound to the diff it judged, and a person's formal GitHub review is a verdict too. Two failures: the
# queue read only the comment line, so an approving review counted for nothing; and a clean develop merge was refused
# as stale when the pull request's own diff had not moved but the carry-over could not be proved (an old git, a bot
# commit).
def formal(sha: str, state: str = "approved", actor: str = "rev", minute: int = 5, body: str = "") -> dict[str, str]:
    """A `reviewed` event of the timeline: a person's formal GitHub review of the commit `sha`, at 10:<minute>."""
    return {
        "event": "reviewed",
        "actor": actor,
        "at": f"2026-12-10T10:{minute:02d}:00Z",
        "body": body,
        "state": state,
        "commit": sha,
    }


def test_an_approving_github_review_of_the_head_counts_as_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    assert judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[formal(pr.reviewed)]) == []


def test_a_github_request_for_changes_after_a_pass_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pr = reviewed_pr(tmp_path)
    comments = [say(pr.reviewed, minute=5), formal(pr.reviewed, state="changes_requested", minute=20)]
    reasons = judge(monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=comments)
    assert len(reasons) == 1
    assert "says changes" in reasons[0], reasons


@pytest.mark.skipif(shutil.which("jq") is None, reason="the filter is run by jq")
def test_the_timeline_filter_keeps_a_formal_review_with_its_state_and_commit() -> None:
    page = [
        {
            "event": "reviewed",
            "user": {"login": "rev"},
            "submitted_at": "t3",
            "state": "approved",
            "commit_id": "abc",
            "body": "",
        }
    ]
    done = subprocess.run(
        ["jq", "-c", pr_flow.TIMELINE_JQ], input=json.dumps(page), capture_output=True, text=True, check=True
    )
    kept = json.loads(done.stdout)
    assert [(e["event"], e["actor"], e["at"], e["state"], e["commit"]) for e in kept] == [
        ("reviewed", "rev", "t3", "approved", "abc")
    ]


def test_git_older_than_2_38_keeps_a_verdict_while_the_pull_requests_own_diff_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path, merge_tree=False)
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = git(pr.repo, "rev-parse", "HEAD")
    old_git(tmp_path, monkeypatch, "2.37.9")
    assert judge(monkeypatch, pr, head, base, comments=[say(pr.reviewed)]) == []


def test_a_bot_commit_that_only_regenerates_generated_files_keeps_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "regenerate", {"services/x/openapi.json": "{}\n", "sdk/typescript/src/generated/a.ts": "a\n"})
    assert judge(monkeypatch, pr, head, develop_tip(pr), comments=[say(pr.reviewed)]) == []


def test_a_delta_verdict_on_the_added_commit_covers_a_head_with_a_further_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    delta = {
        **say(head, minute=20),
        "body": f"Code review at {head[:9]}, level standard, since {pr.reviewed[:9]}: pass",
    }
    assert (
        judge(monkeypatch, pr, head, develop_tip(pr), comments=[say(pr.reviewed), delta], log=relabelled(pr, head))
        == []
    )


def relabelled(pr: Pr, head: str) -> list[dict[str, str]]:
    """Pushes for a head that was pushed before the `reviewed` label: `make queue` gives the label again once a verdict
    names the head, so the label is newer than the head's push."""
    return [
        {"after": head, "timestamp": "2026-12-10T09:30:00Z"},
        {"after": pr.reviewed, "timestamp": "2026-12-10T09:00:00Z"},
    ]


def delta_of(head: str, since: str, level: str = "standard", minute: int = 20) -> dict[str, str]:
    body = f"Code review at {head[:9]}, level {level}, since {since[:9]}: pass"
    return {**say(head, minute=minute), "body": body}


def test_a_delta_verdict_never_covers_a_change_under_a_strong_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The earlier pass is strong, and the added commit touches `secure/`: only a full review of the head clears it."""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "keys", {"secure/keys.py": "k = 1\n"})
    comments = [say(pr.reviewed, level="strong"), delta_of(head, pr.reviewed, level="strong")]
    reasons = judge(
        monkeypatch,
        pr,
        head,
        develop_tip(pr),
        comments=comments,
        files=("app.py", "secure/keys.py"),
        log=relabelled(pr, head),
    )
    assert len(reasons) == 1
    assert "a strong path" in reasons[0], reasons


def test_a_delta_verdict_with_no_earlier_pass_to_build_on_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    reasons = judge(
        monkeypatch, pr, head, develop_tip(pr), comments=[delta_of(head, pr.reviewed)], log=relabelled(pr, head)
    )
    assert len(reasons) == 1
    assert "no earlier pass" in reasons[0], reasons


def test_a_delta_verdict_stands_at_the_level_of_the_full_review_it_builds_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standard pass, then a strong-looking delta: the pull request needs strong, so the standard base refuses."""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    comments = [say(pr.reviewed, level="standard"), delta_of(head, pr.reviewed, level="strong")]
    reasons = judge(
        monkeypatch, pr, head, develop_tip(pr), comments=comments, files=("secure/keys.py",), log=relabelled(pr, head)
    )
    assert len(reasons) == 1
    assert "need a strong review" in reasons[0], reasons


def test_a_generated_path_that_is_also_strong_is_not_split_off(tmp_path: Path) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "regenerate", {"services/x/openapi.json": "{}\n"})
    base = develop_tip(pr)
    assert pr_flow.same_reviewed_diff(pr.reviewed, head, base, pr_flow.read_levels(LEVELS), cwd=str(pr.repo))[0]
    strong_json = pr_flow.read_levels("strong openapi\\.json$\n")
    same, why = pr_flow.same_reviewed_diff(pr.reviewed, head, base, strong_json, cwd=str(pr.repo))
    assert not same and "services/x/openapi.json" in why


@pytest.mark.parametrize(
    "event",
    [
        pytest.param({"actor": "stranger"}, id="someone without write access"),
        pytest.param({"state": "dismissed"}, id="a dismissed review"),
        pytest.param({"state": "commented"}, id="a review that only comments"),
    ],
)
def test_a_github_review_that_is_not_an_approval_by_a_writer_counts_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: dict[str, str]
) -> None:
    pr = reviewed_pr(tmp_path)
    reasons = judge(
        monkeypatch, pr, pr.reviewed, develop_tip(pr), comments=[{**formal(pr.reviewed), **event}], writers=("rev",)
    )
    assert len(reasons) == 1
    assert "no review verdict" in reasons[0], reasons


def test_an_approval_of_another_commit_with_another_diff_does_not_cover_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), comments=[formal(pr.reviewed)], log=relabelled(pr, head))
    assert any("no review verdict" in r for r in reasons), reasons


# Review of the diff-bound verdicts found three ways a head with changed reviewed code kept an old pass: a changed hunk
# that moved to an identical function (the diff was hashed without its `@@` line), a lone carriage return that made a
# patch read as a header of another file (the diff was read as text), and a delta built on a pass a later `changes`
# had refused. The old digest test asserted the first of them (a hunk's place does not matter), so it goes.
GUARDED = (
    "def {n}(user):\n    p = 1\n    q = 2\n    r = 3\n    s = 4\n    ok()\n    t = 5\n    u = 6\n    v = 7\n    w = 8\n"
    "    return t\n\n"
)


def test_a_removed_line_moved_to_an_identical_function_drops_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewed: `ok()` is removed from public(). Pushed: it is removed from admin(), which has the same body, so the
    changed lines and the three lines around them read alike and only their place differs."""
    need_merge_tree()
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    text = GUARDED.format(n="public") + FILL + GUARDED.format(n="admin")
    save(
        repo,
        "develop",
        {
            "app.py": text,
            "other.py": "x = 1\n",
            "config/review-levels.txt": LEVELS,
            "config/docs-public-paths.txt": PAGES,
        },
    )
    git(repo, "switch", "-q", "-c", "pr")
    pr = Pr(repo, save(repo, "pr", {"app.py": text.replace("    ok()\n", "", 1)}))
    base = advance_develop(pr, {"other.py": "x = 2\n"})
    git(repo, "merge", "-q", "--no-edit", "develop")
    last = text.rindex("    ok()\n")
    head = save(repo, "move", {"app.py": text[:last] + text[last + len("    ok()\n") :]})
    reasons = judge(monkeypatch, pr, head, base, comments=[say(pr.reviewed)])
    assert any("own diff changed" in r for r in reasons), reasons


@pytest.mark.parametrize(
    ("marker", "edit"),
    [
        pytest.param(
            "line2 = 22 #\rdiff --git a/sdk/typescript/src/generated/z b/sdk/typescript/src/generated/z",
            ("line4 = 4", "evil()"),
            id="a generated file's header after the carriage return, a later line changed",
        ),
        pytest.param(
            "line2 = 22 #\rindex 1..2", ("index 1..2", "index 1..2 evil()"), id="an index line, its own tail changed"
        ),
    ],
)
def test_a_lone_carriage_return_in_reviewed_code_hides_no_later_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: str, edit: tuple[str, str]
) -> None:
    """A diff read as text is cut at a lone carriage return, so what follows it can read as the header of another file
    or as an index line; the head's edit after it must still count."""
    pr = reviewed_pr(tmp_path)
    marked = (pr.repo / "app.py").read_text().replace("line2 = 2", marker)
    pr = Pr(pr.repo, save(pr.repo, "mark", {"app.py": marked}))
    head = save(pr.repo, "edit", {"app.py": marked.replace(*edit)})
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), comments=[say(pr.reviewed)])
    assert any("own diff changed" in r for r in reasons), reasons


def test_a_lone_carriage_return_in_a_strong_file_hides_no_later_edit_from_a_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = reviewed_pr(tmp_path)
    marked = "k = 1 #\rdiff --git a/services/x/openapi.json b/services/x/openapi.json\n"
    pr = Pr(pr.repo, save(pr.repo, "keys", {"secure/keys.py": marked}))
    head = save(pr.repo, "more keys", {"secure/keys.py": marked + "k = 2\n"})
    comments = [say(pr.reviewed, level="strong"), delta_of(head, pr.reviewed, level="strong")]
    reasons = judge(
        monkeypatch,
        pr,
        head,
        develop_tip(pr),
        comments=comments,
        files=("app.py", "secure/keys.py"),
        log=relabelled(pr, head),
    )
    assert any("a strong path" in r for r in reasons), reasons


def test_a_delta_verdict_cannot_build_on_a_pass_that_a_later_changes_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass, then `changes` on the same commit, then one more push and a delta over it: the reviewer of the delta read
    only the added commit, and the code the `changes` refused is not covered."""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    comments = [
        say(pr.reviewed, minute=5),
        say(pr.reviewed, result="changes", minute=10),
        delta_of(head, pr.reviewed, minute=20),
    ]
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), comments=comments, log=relabelled(pr, head))
    assert len(reasons) == 1, reasons
    assert "says changes" in reasons[0], reasons


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("Code review at {sha}, level standard: change", id="a refusal typed without its s"),
        pytest.param("Code review at {sha}, level standard: needs changes", id="a refusal in other words"),
    ],
)
def test_a_delta_verdict_cannot_build_on_a_commit_whose_newest_verdict_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    """The newest line on the commit is the reviewer's, and the gate cannot read it: a delta over it must not read past
    it to the pass before (a newest unreadable line refuses on its own commit the same way)."""
    pr = reviewed_pr(tmp_path)
    head = save(pr.repo, "more", {"app.py": (pr.repo / "app.py").read_text().replace("line7 = 7", "line7 = 77")})
    comments = [say(pr.reviewed, minute=5), worded(pr, line, minute=10), delta_of(head, pr.reviewed, minute=20)]
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), comments=comments, log=relabelled(pr, head))
    assert len(reasons) == 1, reasons
    assert "malformed" in reasons[0], reasons


def test_a_path_that_ends_in_a_newline_after_a_generated_name_is_not_split_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git names a path exactly, newline included, and `$` also matches before a final newline: the file
    `services/x/openapi.json` plus a newline is not a generated file, and an edit to it after the review must reset."""
    pr = reviewed_pr(tmp_path)
    odd = "services/x/openapi.json\n"
    pr = Pr(pr.repo, save(pr.repo, "odd", {odd: "a\n"}))
    head = save(pr.repo, "edit", {odd: "evil\n"})
    reasons = judge(monkeypatch, pr, head, develop_tip(pr), comments=[say(pr.reviewed)])
    assert any("own diff changed" in r for r in reasons), reasons


def test_a_develop_merge_and_a_regenerate_commit_together_keep_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard for the stricter comparison: develop changes a file of the diff elsewhere and is merged in, then a bot
    commit regenerates generated files. The reviewed paths are what merging develop gives; the pass stays."""
    pr = reviewed_pr(tmp_path)
    base = advance_develop(pr, {"app.py": APP.replace("line1 = 1", "# header\nline1 = 1"), "other.py": "x = 2\n"})
    git(pr.repo, "merge", "-q", "--no-edit", "develop")
    head = save(pr.repo, "regenerate", {"services/x/openapi.json": "{}\n", "sdk/typescript/src/generated/a.ts": "a\n"})
    assert judge(monkeypatch, pr, head, base, comments=[say(pr.reviewed)]) == []
