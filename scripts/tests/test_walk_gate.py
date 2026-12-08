"""The pre-push walk gate: a lane branch is pushed only after a local walk of that exact commit is logged, and a third
push without a new walk is refused. One test per way the gate can fail to hold."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
BRANCH = "refs/heads/feat/walk-demo"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=GIT_ENV)
    return done.stdout.strip()


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / ".githooks").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / ".githooks/pre-push").write_text((ROOT / ".githooks/pre-push").read_text())
    (repo / "scripts/walk_log.py").write_text((ROOT / "scripts/walk_log.py").read_text())
    (repo / "app.txt").write_text("1\n")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/develop", base)
    return repo, base


def commit(repo: Path, name: str, text: str = "x\n") -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


def push(repo: Path, since: str, to: str, **env: str) -> subprocess.CompletedProcess[str]:
    refs = f"{BRANCH} {to} {BRANCH} {since}\n"
    full = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo), **env}
    return subprocess.run(
        ["sh", str(repo / ".githooks/pre-push")],
        cwd=repo,
        input=refs,
        capture_output=True,
        text=True,
        env=full,
        check=False,
    )


def walk(repo: Path, sha: str, result: str = "pass") -> None:
    subprocess.run(
        [
            "python3",
            str(repo / "scripts/walk_log.py"),
            "log",
            "--sha",
            sha,
            "--result",
            result,
            "--journey",
            "j1",
            "--tree",
            str(repo),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def test_a_push_with_no_walk_line_is_refused_and_names_the_commands(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    done = push(repo, base, head)
    assert done.returncode != 0 and "make walk-log" in done.stdout and head[:9] in done.stdout, done.stdout


def test_a_walk_of_an_older_commit_does_not_cover_the_new_head(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    first = commit(repo, "app.txt", "2\n")
    walk(repo, first)
    head = commit(repo, "app.txt", "3\n")
    done = push(repo, base, head)
    assert done.returncode != 0 and head[:9] in done.stdout, done.stdout


def test_a_passing_clean_walk_of_head_allows_the_push(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    done = push(repo, base, head)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_third_push_since_the_walk_is_refused(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    walk(repo, head)
    assert push(repo, base, head).returncode == 0
    assert push(repo, base, head).returncode == 0
    done = push(repo, base, head)
    assert done.returncode != 0 and "third push" in done.stdout, done.stdout
    walk(repo, head)  # a new walk resets the count
    assert push(repo, base, head).returncode == 0


def test_a_diff_of_only_docs_workflows_and_markdown_needs_no_walk(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    commit(repo, "docs/guide/a.html")
    commit(repo, ".github/workflows/ci.yml")
    head = commit(repo, "README.md")
    done = push(repo, base, head)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_override_pushes_and_logs_a_catch_line(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    out = tmp_path / "catch.txt"
    fake = tmp_path / "pm-log.sh"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {out}\n')
    done = push(repo, base, head, WALK_SKIP="stack is down", WALK_PM_LOG=f"sh {fake}")
    assert done.returncode == 0, done.stdout + done.stderr
    line = out.read_text()
    assert "--kind catch" in line and f"walk skipped on feat/walk-demo {head[:9]}: stack is down" in line, line


def test_a_docs_only_commit_on_top_of_pushed_unwalked_code_is_not_exempt(tmp_path: Path) -> None:
    # The exempt rule reads the whole branch against develop, not only what the remote has not seen yet.
    repo, base = make_repo(tmp_path)
    code = commit(repo, "app.txt", "2\n")
    assert push(repo, base, code, WALK_SKIP="stack is down").returncode == 0
    docs = commit(repo, "README.md")
    done = push(repo, code, docs)
    assert done.returncode != 0 and docs[:9] in done.stdout, done.stdout


def test_an_unreadable_walk_log_refuses_with_one_clear_line(tmp_path: Path) -> None:
    repo, base = make_repo(tmp_path)
    head = commit(repo, "app.txt", "2\n")
    (repo / ".git/walks.log").write_bytes(b"\xff\xfe\x00walk\n")
    done = push(repo, base, head)
    out = done.stdout + done.stderr
    assert done.returncode != 0 and "walks.log unreadable" in out and "Traceback" not in out, out
