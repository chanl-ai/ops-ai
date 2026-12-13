"""`make queue` refuses a moved head, a hold label, a red ci-ok and a head with no review verdict before it enqueues or
labels anything, and does not ask for a logged `make ci-local` pass (gh faked; the tree's walks.log is empty)."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("pr_status", Path(__file__).parents[1] / "pr_status.py")
assert spec is not None
assert spec.loader is not None
pr_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_status)

HEAD = "a" * 40
ENQUEUED = '{"data":{"enqueuePullRequest":{"mergeQueueEntry":{"position":1,"state":"QUEUED"}}}}'


@pytest.fixture(autouse=True)
def tree(tmp_path, monkeypatch):
    """The tree `make queue` runs in: a throwaway repo with an empty walks.log, so no test needs a ci-local pass."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for key in set(os.environ) - set(env):
        monkeypatch.delenv(key)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=env)
    (tmp_path / ".git/walks.log").write_text("")
    monkeypatch.setattr(pr_status, "ROOT", tmp_path)
    return tmp_path


def fake(monkeypatch, labels=(), verdict=""):
    calls = []
    pr = {
        "state": "OPEN",
        "isDraft": False,
        "mergedAt": None,
        "id": "PR_1",
        "headRefOid": HEAD,
        "labels": {"nodes": [{"name": x} for x in labels]},
    }
    monkeypatch.setattr(pr_status, "prs", lambda nums: {nums[0]: pr})
    monkeypatch.setattr(pr_status, "ci_ok", lambda sha: "success")
    monkeypatch.setattr(pr_status, "review_verdict", lambda n: verdict)
    monkeypatch.setattr(pr_status, "run", lambda *cmd, **kw: calls.append(cmd) or ENQUEUED)
    return calls


@pytest.mark.parametrize(
    ("sha", "labels", "verdict", "why"),
    [
        ("b" * 7, (), "", "head is"),
        ("a" * 7, ("hold",), "", "hold label"),
        ("a" * 7, (), "it has no review verdict on its head", "no review verdict"),
    ],
)
def test_queue_refuses_before_any_write(monkeypatch, sha, labels, verdict, why):
    calls = fake(monkeypatch, labels, verdict)
    with pytest.raises(SystemExit, match=why):
        pr_status.cmd_queue(["5", sha])
    assert calls == []


def test_queue_goes_on_to_the_ci_ok_check_when_no_ci_local_pass_is_logged(monkeypatch, tree):
    calls = fake(monkeypatch)
    monkeypatch.setattr(pr_status, "ci_ok", lambda sha: "failure")
    assert (tree / ".git/walks.log").read_text() == ""
    with pytest.raises(SystemExit, match="ci-ok on aaaaaaa is failure"):
        pr_status.cmd_queue(["5", "a" * 7])
    assert calls == []


def test_queue_enqueues_on_the_full_head_then_labels(monkeypatch):
    calls = fake(monkeypatch)
    pr_status.cmd_queue(["5", "a" * 7])
    assert f'expectedHeadOid:"{HEAD}"' in calls[0][-1]
    assert calls[1][:5] == ("gh", "api", "-X", "POST", "repos/chanl-ai/ops-ai/issues/5/labels")
    assert "labels[]=reviewed" in calls[1]


def test_a_shell_word_is_not_a_pr_number():
    with pytest.raises(SystemExit, match="not a PR number"):
        pr_status.number("5; echo hi")


def reply(monkeypatch, code, err):
    monkeypatch.setattr(
        pr_status.subprocess, "run", lambda cmd, **_: pr_status.subprocess.CompletedProcess(cmd, code, "", err)
    )


def test_relabel_treats_only_an_http_404_as_already_gone(monkeypatch):
    reply(monkeypatch, 1, "gh: Not Found (HTTP 404)")
    assert "already gone" in pr_status.remove_label(5, "reviewed")


def test_relabel_fails_on_a_server_error_that_mentions_404_elsewhere(monkeypatch):
    reply(monkeypatch, 1, "gh: Server Error (HTTP 502) request 4040-ABCD")
    with pytest.raises(SystemExit, match="could not remove"):
        pr_status.remove_label(5, "reviewed")
