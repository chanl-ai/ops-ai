"""scripts/pr_flow.py judging a `reviewed` label after develop was merged into the pull request, by failure mode: a
clean merge of develop made the review start over; a change to the pull request's own diff kept a review it should
have lost; a conflict fix in a file of the diff kept it; a changed line moved to another place in the file kept it; a
checkout holding the commits but not their history could not compare them (gh faked, git real). Also the warning for
two open pull requests that edit the same shared CI file."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pr_flow
import pr_status

APP = "".join(f"line{n} = {n}\n" for n in range(1, 9))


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
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@dataclass
class Pr:
    repo: Path
    reviewed: str


def reviewed_pr(tmp_path: Path) -> Pr:
    """develop holds app.py and other.py; branch `pr` (checked out) has one commit that changes line 6 of app.py."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    save(repo, "develop", {"app.py": APP, "other.py": "x = 1\n"})
    git(repo, "switch", "-q", "-c", "pr")
    return Pr(repo, save(repo, "pr", {"app.py": APP.replace("line6 = 6", "line6 = 66")}))


def advance_develop(pr: Pr, files: dict[str, str]) -> str:
    git(pr.repo, "switch", "-q", "develop")
    tip = save(pr.repo, "develop moves", files)
    git(pr.repo, "switch", "-q", "pr")
    return tip


def pushed(pr: Pr, head: str) -> list[dict[str, str]]:
    """The branch's pushes, newest first: the reviewed sha at 09:00, the head at 11:00."""
    return [
        {"after": head, "timestamp": "2026-12-10T11:00:00Z"},
        {"after": pr.reviewed, "timestamp": "2026-12-10T09:00:00Z"},
    ]


def judge(monkeypatch: pytest.MonkeyPatch, pr: Pr, head: str, base: str) -> list[str]:
    """What the queue's `ready` job says about pull request 12, reviewed (label at 10:00) while its head was
    `pr.reviewed` (pushed at 09:00), now at `head` (pushed at 11:00), with develop at `base`."""
    info = {
        "base": "develop",
        "labels": ["reviewed"],
        "head": "feat/x",
        "author": "dev",
        "fork": False,
        "head_sha": head,
        "pushes": pushed(pr, head),
    }
    label = {"event": "labeled", "label": "reviewed", "actor": "rev", "at": "2026-12-10T10:00:00Z"}
    facts = (info, [label], "2026-12-10T11:00:00Z")
    monkeypatch.setattr(pr_flow, "review_facts", lambda _number: facts)
    monkeypatch.setattr(pr_flow, "permission_of", lambda _actor: "write")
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
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    save(repo, "develop", {"app.py": SRC, "other.py": "x = 1\n"})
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
