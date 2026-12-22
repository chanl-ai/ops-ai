"""`make queue` refuses a moved head, a hold label, a red ci-ok and a head with no review verdict before it enqueues or
labels anything, and asks for no logged `make ci-local` pass (gh faked)."""

import importlib.util
import json
import os
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("pr_status", Path(__file__).parents[1] / "pr_status.py")
assert spec is not None
assert spec.loader is not None
pr_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_status)

HEAD = "a" * 40
ENQUEUED = '{"data":{"enqueuePullRequest":{"mergeQueueEntry":{"position":1,"state":"QUEUED"}}}}'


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
    monkeypatch.setattr(pr_status, "stale_label", lambda n, pr: (False, ""))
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


def test_queue_goes_on_to_the_ci_ok_check_when_no_ci_local_pass_is_logged(monkeypatch):
    calls = fake(monkeypatch)
    monkeypatch.setattr(pr_status, "ci_ok", lambda sha: "failure")
    with pytest.raises(SystemExit, match="ci-ok on aaaaaaa is failure"):
        pr_status.cmd_queue(["5", "a" * 7])
    assert calls == []


def test_queue_enqueues_on_the_full_head_then_labels(monkeypatch):
    calls = fake(monkeypatch)
    pr_status.cmd_queue(["5", "a" * 7])
    assert f'expectedHeadOid:"{HEAD}"' in calls[0][-1]
    assert calls[1][:5] == ("gh", "api", "-X", "POST", "repos/chanl-ai/ops-ai/issues/5/labels")
    assert "labels[]=reviewed" in calls[1]


def test_review_gate_refuses_a_head_with_no_review_verdict_and_writes_nothing(monkeypatch):
    calls = fake(monkeypatch, verdict="it has no review verdict on its head")
    with pytest.raises(SystemExit, match="no review verdict"):
        pr_status.cmd_review_gate(["5"])
    assert calls == []


def test_review_gate_gives_a_label_older_than_the_head_again_once_a_verdict_names_the_head(monkeypatch):
    calls = fake(monkeypatch)
    removed = []
    monkeypatch.setattr(pr_status, "stale_label", lambda n, pr: (True, ""))
    monkeypatch.setattr(pr_status, "remove_label", lambda n, name: removed.append(name) or f"removed {name}")
    pr_status.cmd_review_gate(["5"])
    assert removed == ["reviewed"]
    assert "labels[]=reviewed" in calls[0]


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


def gh_on_path(tmp_path, monkeypatch, body, code=0):
    """A gh that prints `body` whatever it is asked and exits `code`."""
    (tmp_path / "gh-bin").mkdir()
    (tmp_path / "gh-bin" / "gh").write_text(f"#!/bin/sh\ncat <<'EOF'\n{body}\nEOF\nexit {code}\n")
    (tmp_path / "gh-bin" / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'gh-bin'}{os.pathsep}{os.environ['PATH']}")


def test_ci_ok_is_the_ci_ok_run_whatever_other_runs_gh_lists_with_it(tmp_path, monkeypatch):
    """pr_flow reads ci-ok for this script and for the box gate; a newer green lint run is not a green ci-ok."""
    runs = [
        {"name": "ci-ok", "status": "completed", "conclusion": "failure", "started_at": "2026-12-13T10:00:00Z"},
        {"name": "lint", "status": "completed", "conclusion": "success", "started_at": "2026-12-13T11:00:00Z"},
    ]
    gh_on_path(tmp_path, monkeypatch, json.dumps({"check_runs": runs}))
    assert pr_status.ci_ok(HEAD) == "failure"


def test_ci_ok_is_a_word_not_an_exit_when_gh_fails(tmp_path, monkeypatch):
    gh_on_path(tmp_path, monkeypatch, "HTTP 502", code=1)
    assert pr_status.ci_ok(HEAD) == "unreadable"


def test_stg_sha_prints_the_commit_staging_runs_with_no_pr_number(monkeypatch, capsys):
    """The pm hub reads staging's commit from this command alone (fly faked: a list, as `fly image show` prints)."""
    monkeypatch.setattr(pr_status, "run", lambda *cmd, **kw: json.dumps([{"Tag": HEAD[:12]}]))
    pr_status.cmd_stg_sha([])
    assert capsys.readouterr().out == HEAD[:12] + "\n"


def test_stg_sha_refuses_an_image_tag_that_is_not_a_commit(monkeypatch):
    monkeypatch.setattr(pr_status, "run", lambda *cmd, **kw: json.dumps({"Tag": "latest"}))
    with pytest.raises(SystemExit, match="stg-sha: staging image tag 'latest' is not a commit sha"):
        pr_status.cmd_stg_sha([])
