"""scripts/commit-paths.sh commits only the given paths and runs both hooks, by failure mode: a feat on
services/ with no card reaches HEAD because a private-index commit skipped commit-msg; a good commit does not land, or
lands with someone else's staged work. Each case runs the tree's script in a throwaway clone, so nothing lands here."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def clone(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", "--shared", str(ROOT), str(repo)], check=True)
    # A runner has no git identity, and a commit without one stops with exit 128.
    for key, value in (("user.name", "Commit Paths Test"), ("user.email", "commit-paths@example.test")):
        subprocess.run(["git", "config", key, value], cwd=repo, check=True)
    for name in ("commit-paths.sh", "commit-lock.sh", "commit-message-check.mjs"):
        shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
    for dep in (".venv", "node_modules"):
        if (ROOT / dep).exists():
            (repo / dep).symlink_to(ROOT / dep)
    return repo


def commit(repo: Path, message: str, *paths: str) -> subprocess.CompletedProcess[str]:
    (repo / "message.txt").write_text(message, encoding="utf-8")
    argv = ["bash", "scripts/commit-paths.sh", "message.txt", *paths]
    return subprocess.run(argv, cwd=repo, capture_output=True, text=True, check=False)


def head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout


def test_a_feat_on_services_with_no_card_is_refused(tmp_path: Path) -> None:
    repo = clone(tmp_path)
    before = head(repo)
    readme = repo / "services" / "tools-service" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nA probe line.\n", encoding="utf-8")
    done = commit(repo, "feat(tools): a probe line in the readme\n", "services/tools-service/README.md")
    out = done.stdout + done.stderr
    assert done.returncode != 0 and "changelog" in out.lower(), out[-2000:]
    assert head(repo) == before, "the refused commit reached HEAD"


def test_a_scope_with_no_changed_path_under_it_is_refused(tmp_path: Path) -> None:
    repo = clone(tmp_path)
    before = head(repo)
    readme = repo / "services" / "tools-service" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nA probe line.\n", encoding="utf-8")
    done = commit(repo, "fix(kb): a probe line in the readme\n", "services/tools-service/README.md")
    out = done.stdout + done.stderr
    assert done.returncode != 0 and "right message file" in out, out[-2000:]
    assert head(repo) == before, "the mislabelled commit reached HEAD"


def test_a_good_commit_lands_with_only_its_paths(tmp_path: Path) -> None:
    repo = clone(tmp_path)
    readme = repo / "services" / "tools-service" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nA probe line.\n", encoding="utf-8")
    # Someone else's staged change in the shared index must not come along.
    other = repo / "docs" / "README.md"
    other.write_text(other.read_text(encoding="utf-8") + "\nNot mine.\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs/README.md"], cwd=repo, check=True)
    done = commit(
        repo, "docs(tools): a probe line in the readme\n\nChangelog: readme-probe\n", "services/tools-service/README.md"
    )
    assert done.returncode == 0, (done.stdout + done.stderr)[-2000:]
    changed = subprocess.run(
        ["git", "show", "--name-only", "--format=", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.split()
    assert changed == ["services/tools-service/README.md"], changed


def lock_repo(tmp_path: Path) -> Path:
    """A tiny repo whose pre-commit hook takes a moment, so a second commit has to wait for the first."""
    repo = tmp_path / "lock-repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / ".githooks").mkdir()
    for name in ("commit-paths.sh", "commit-lock.sh", "commit-message-check.mjs"):
        shutil.copy2(ROOT / "scripts" / name, repo / "scripts" / name)
    (repo / ".githooks" / "commit-msg").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (repo / ".githooks" / "pre-commit").write_text("#!/bin/sh\nsleep 2\n", encoding="utf-8")
    for hook in (repo / ".githooks").iterdir():
        hook.chmod(0o755)
    for cmd in (["init", "-q"], ["config", "user.name", "T"], ["config", "user.email", "t@example.test"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    (repo / "seed").write_text("seed\n", encoding="utf-8")
    subprocess.run("git add -A && git commit -qm seed", shell=True, cwd=repo, check=True)
    return repo


def two_commits_at_once_queue_and_both_land(tmp_path: Path) -> None:
    repo = lock_repo(tmp_path)
    procs = []
    for name in ("a", "b"):
        (repo / name).write_text(name, encoding="utf-8")
        (repo / f"{name}.msg").write_text(f"docs: add {name}\n", encoding="utf-8")
        argv = ["bash", "scripts/commit-paths.sh", f"{name}.msg", name]
        procs.append(subprocess.Popen(argv, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    outs = [p.communicate() for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    assert "waiting for the commit lock" in "".join(e for _, e in outs)
    count = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert count == "3", count


def test_concurrent_commits_queue_and_both_land(tmp_path: Path) -> None:
    two_commits_at_once_queue_and_both_land(tmp_path)


@pytest.mark.usefixtures("mkdir_accepts_an_existing_folder")
def test_concurrent_commits_queue_when_mkdir_accepts_an_existing_folder(tmp_path: Path) -> None:
    """Both commits held the lock at once, and the second was refused because HEAD had moved under it."""
    two_commits_at_once_queue_and_both_land(tmp_path)


def test_a_lock_left_by_a_dead_process_is_taken_over(tmp_path: Path) -> None:
    repo = lock_repo(tmp_path)
    dead = subprocess.Popen(["true"])
    dead.wait()
    lock = repo / ".git" / "commit.lock"
    lock.mkdir()
    (lock / "pid").write_text(str(dead.pid), encoding="utf-8")
    (repo / "a").write_text("a", encoding="utf-8")
    (repo / "a.msg").write_text("docs: add a\n", encoding="utf-8")
    start = time.monotonic()
    done = subprocess.run(
        ["bash", "scripts/commit-paths.sh", "a.msg", "a"], cwd=repo, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0 and "took over" in done.stderr, done.stderr
    assert time.monotonic() - start < 20
    assert not lock.exists()


def test_many_waiters_on_a_dead_owners_lock_never_hold_it_together(tmp_path: Path) -> None:
    """A waiter that had read the dead owner's pid removed the lock another one had taken over meanwhile."""
    repo = lock_repo(tmp_path)
    # Each look at the pid is followed by a wait, so that others act between the look and what follows from it.
    (tmp_path / "cat").write_text('#!/bin/sh\n/bin/cat "$@"; code=$?\nsleep "0.0$(($$ % 5))"\nexit $code\n')
    (tmp_path / "cat").chmod(0o755)
    waiter = """
    . scripts/commit-lock.sh
    commit_lock_acquire waiter 2>/dev/null || exit 1
    (set -C; : >held) 2>/dev/null || { echo "two hold the lock"; exit 1; }
    sleep 0.02; rm held; commit_lock_release
    """
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "COMMIT_LOCK_POLL": "0"}
    dead = subprocess.Popen(["true"])
    dead.wait()
    lock = repo / ".git" / "commit.lock"
    for _ in range(12):
        lock.mkdir()
        (lock / "pid").write_text(str(dead.pid), encoding="utf-8")
        waiters = [
            subprocess.Popen(["bash", "-c", waiter], cwd=repo, env=env, stdout=subprocess.PIPE) for _ in range(6)
        ]
        try:
            said = [w.communicate(timeout=30)[0].decode() for w in waiters]
        finally:
            for w in waiters:
                w.kill()
        assert [w.returncode for w in waiters] == [0] * 6, said
        assert not list((repo / ".git").glob("commit.lock*"))

    def shell(script: str) -> int:
        command = ["bash", "-c", f". scripts/commit-lock.sh; {script}"]
        return subprocess.run(command, cwd=repo, capture_output=True, timeout=30, check=False).returncode

    # The owner ends right after the first look, and the lock is another's at the second one.
    lock.mkdir()
    (lock / "pid").write_text(str(dead.pid), encoding="utf-8")
    assert shell(f"commit_lock_left {lock}") == 0
    assert shell(f'cat() {{ command cat "$@"; echo $$ >"$1"; }}; commit_lock_left {lock}') == 1
    # A folder with no pid is an owner about to write it, until it is over a minute old.
    (lock / "pid").unlink()
    assert shell(f"commit_lock_left {lock}") == 1
    # Left by killed ones: a folder with no pid, and beside it the guard of a waiter that was clearing it.
    guard = repo / ".git" / "commit.lock.takeover"
    guard.touch()
    for left in (lock, guard):
        os.utime(left, (time.time() - 180,) * 2)
    take = "COMMIT_LOCK_TIMEOUT={} commit_lock_acquire waiter && commit_lock_release"
    assert shell(take.format(5)) == 0
    assert not list((repo / ".git").glob("commit.lock*"))
    # The guard of a waiter that is only paused stays, however old; one of a dead waiter goes at once.
    for owner, code in ((os.getpid(), 1), (dead.pid, 0)):
        lock.mkdir(exist_ok=True)
        (lock / "pid").write_text(str(dead.pid), encoding="utf-8")
        guard.write_text(str(owner), encoding="utf-8")
        if code:
            os.utime(guard, (time.time() - 180,) * 2)
        assert (shell(take.format(3)), guard.exists()) == (code, bool(code))


def test_a_dead_owners_folder_that_holds_more_than_its_pid_stops_the_commit_at_once(tmp_path: Path) -> None:
    repo = lock_repo(tmp_path)
    dead = subprocess.Popen(["true"])
    dead.wait()
    lock = repo / ".git" / "commit.lock"
    lock.mkdir()
    (lock / "pid").write_text(str(dead.pid), encoding="utf-8")
    (lock / "notes.txt").write_text("a person's", encoding="utf-8")
    (repo / "a").write_text("a", encoding="utf-8")
    (repo / "a.msg").write_text("docs: add a\n", encoding="utf-8")
    argv = ["bash", "scripts/commit-paths.sh", "a.msg", "a"]
    env = {**os.environ, "COMMIT_LOCK_TIMEOUT": "20"}
    done = subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 1 and "gave up" not in done.stderr, done.stderr
    assert str(lock) in done.stderr and "notes.txt" in done.stderr and "delete the folder" in done.stderr, done.stderr
    assert sorted(p.name for p in lock.iterdir()) == ["notes.txt", "pid"]
