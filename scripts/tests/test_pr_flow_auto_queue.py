"""auto-queue (scripts/pr_flow.py): what a push and a label do to a pull request's `reviewed` label and auto-merge."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pr_flow


class FakeGh:
    """Stands in for the gh command: records every call, fails the ones named in `fail`, answers the API reads."""

    def __init__(
        self, *, fail: tuple[str, ...] = (), permission: str = "write", armed: bool = True, head: str = "fix/x"
    ) -> None:
        self.calls: list[str] = []
        self.fail, self.permission, self.armed, self.head = fail, permission, armed, head
        self.base = "develop"
        # Repository activity, newest first; the head of pull request 7 is "headsha".
        self.pushes = [{"after": "headsha", "timestamp": "2026-11-28T09:00:00Z"}]

    def __call__(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        line = " ".join(cmd[1:])
        self.calls.append(line)
        if any(f in line for f in self.fail):
            return subprocess.CompletedProcess(cmd, 1, "", "boom")
        if line.endswith(".head.ref"):
            return subprocess.CompletedProcess(cmd, 0, self.head + "\n", "")
        if "/permission" in line:
            return subprocess.CompletedProcess(cmd, 0, self.permission + "\n", "")
        if "auto_merge != null" in line:
            return subprocess.CompletedProcess(cmd, 0, str(self.armed).lower() + "\n", "")
        if "/activity?" in line:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.pushes), "")
        if "/timeline" in line:
            marks = [{"event": "labeled", "label": "reviewed", "actor": "maint", "at": "2026-11-28T10:00:00Z"}]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(marks) + "\n", "")
        if line.startswith("api repos/o/r/pulls/7"):
            info = {
                "base": {"ref": self.base, "repo": {"full_name": "o/r"}},
                "head": {"ref": "fix/x", "sha": "headsha", "repo": {"full_name": "o/r"}},
                "user": {"login": "dev"},
                "labels": [{"name": "reviewed"}],
                "draft": False,
                "auto_merge": {"x": 1} if self.armed else None,
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(info), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    gh = FakeGh()
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(subprocess, "run", gh)
    return gh


def test_any_push_takes_the_label_off_and_disarms_and_a_failed_removal_still_disarms_and_fails(fake: FakeGh) -> None:
    assert pr_flow.cmd_auto_queue(7, "synchronize", False) == 0
    assert any("-X DELETE repos/o/r/issues/7/labels/reviewed" in c for c in fake.calls) and any(
        "--disable-auto" in c for c in fake.calls
    )
    fake.calls.clear()
    fake.fail = ("/labels/reviewed",)
    assert pr_flow.cmd_auto_queue(7, "synchronize", False) == 1
    assert any("--disable-auto" in c for c in fake.calls)


def test_the_push_that_arms_a_merge_back_does_not_disarm_it(fake: FakeGh) -> None:
    fake.head = "merge-back/release-1.2.1"
    assert pr_flow.cmd_auto_queue(7, "synchronize", False) == 0
    assert not any("--disable-auto" in c or "/labels/reviewed" in c for c in fake.calls)


def test_the_reviewed_label_of_someone_without_write_rights_comes_off_with_one_comment(fake: FakeGh) -> None:
    fake.permission = "triage"
    assert pr_flow.cmd_auto_queue(7, "labeled", False, label="reviewed", actor="someone") == 0
    assert (
        sum("-X DELETE repos/o/r/issues/7/labels/reviewed" in c for c in fake.calls) == 1
        and sum(" comment " in c for c in fake.calls) == 1
    )
    assert not any("merge 7 --auto" in c for c in fake.calls)


def _pr(**kw: Any) -> dict[str, Any]:
    return {"labels": ["reviewed"], "head": "fix/x", "author": "dev", "fork": False, **kw}


def _mark(event: str, at: str, actor: str = "maint") -> dict[str, str]:
    return {"event": event, "label": "reviewed", "actor": actor, "at": at}


@pytest.mark.parametrize(
    ("pr", "events", "access", "passes"),
    [
        (_pr(), [_mark("labeled", "2026-11-28T10:00:00Z")], "write", True),
        (_pr(), [_mark("labeled", "2026-11-28T08:00:00Z")], "write", False),  # before the last push
        (_pr(), [_mark("labeled", "2026-11-28T10:00:00Z")], "triage", False),  # by someone without write
        (_pr(), [_mark("labeled", "2026-11-28T10:00:00Z"), _mark("unlabeled", "2026-11-28T11:00:00Z")], "write", False),
        (_pr(labels=["reviewed", "hold"]), [_mark("labeled", "2026-11-28T10:00:00Z")], "write", False),
        (_pr(head="merge-back/release-1.2.1", author="github-actions[bot]", labels=[]), [], "", True),
        (_pr(head="merge-back/release-1.2.1", labels=[]), [], "", False),  # a person's merge-back needs the label
    ],
)
def test_the_queue_takes_only_a_pull_request_reviewed_by_a_maintainer_after_its_last_push(
    pr: dict[str, Any], events: list[dict[str, str]], access: str, passes: bool
) -> None:
    assert (pr_flow.review_problems(pr, events, "2026-11-28T09:00:00Z", lambda _a: access) == []) is passes


def test_the_queue_run_judges_the_pull_request_its_own_branch_names(
    fake: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROUP_REF", "refs/heads/gh-readonly-queue/develop/pr-7-abc123")
    assert pr_flow.queue_review_reasons() == []
    fake.base = "feat/stacked"
    assert any("not develop" in why for why in pr_flow.queue_review_reasons())
    monkeypatch.setenv("GROUP_REF", "refs/heads/gh-readonly-queue/develop/other")
    assert pr_flow.queue_review_reasons() == ["the queue branch names no pull request"]


def test_the_push_time_is_the_activity_entry_for_the_head_and_a_missing_entry_or_error_fails_closed(
    fake: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert pr_flow.pushed_at("fix/x", "headsha") == "2026-11-28T09:00:00Z"
    monkeypatch.setenv("GROUP_REF", "refs/heads/gh-readonly-queue/develop/pr-7-abc123")
    # The head was pushed to another branch first; this branch's activity never shows it.
    fake.pushes = [{"after": "older", "timestamp": "2026-11-28T08:00:00Z"}]
    with pytest.raises(ValueError, match="no push"):
        pr_flow.pushed_at("fix/x", "headsha")
    assert "fails closed" in pr_flow.queue_review_reasons()[0]
    fake.pushes = [{"after": "headsha", "timestamp": "2026-11-28T09:00:00Z"}]
    fake.fail = ("/activity?",)
    assert "fails closed" in pr_flow.queue_review_reasons()[0]


def reply(monkeypatch: pytest.MonkeyPatch, code: int, err: str) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, code, "", err))


def test_removing_a_label_that_is_not_there_counts_as_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    reply(monkeypatch, 1, "gh: Not Found (HTTP 404)")
    assert pr_flow.label_remove(7, "reviewed") is True


def test_a_server_error_that_mentions_404_elsewhere_is_not_a_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    reply(monkeypatch, 1, "gh: Server Error (HTTP 502) request 4040-ABCD")
    assert pr_flow.label_remove(7, "reviewed") is False
