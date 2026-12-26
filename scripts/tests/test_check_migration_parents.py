"""check_migration_parents.py, by failure mode: a migration already on develop gets a different parent. A database
migrated before the change has that revision recorded, so alembic never runs the revisions now placed before it, and
`make up` still says it migrated. The check reads a throwaway git repository with an explicit --base, so the CI
variables (GITHUB_EVENT_NAME, BASE_SHA) cannot change what it decides."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = "services/a-service/migrations/versions"
MIGRATION = '"""{name}"""\n\nfrom __future__ import annotations\n\nrevision = "{name}"\ndown_revision = {down}\n'
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env={**os.environ, **GIT_ENV})


def write(repo: Path, name: str, down: str, file: str | None = None) -> None:
    folder = repo / VERSIONS
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{file or name}.py").write_text(MIGRATION.format(name=name, down=down))


def chain(repo: Path) -> None:
    """Three revisions on the base, as develop holds them."""
    git(repo, "init", "-q")
    write(repo, "0001_first", "None")
    write(repo, "0002_runs", '"0001_first"')
    write(repo, "0003_claims", '"0002_runs"')
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")


def run(repo: Path) -> tuple[int, str]:
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_migration_parents.py"), "--root", str(repo), "--base", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        env={k: v for k, v in os.environ.items() if k not in ("GITHUB_EVENT_NAME", "BASE_SHA", "GITHUB_ACTIONS")},
    )
    return done.returncode, done.stdout


def test_a_migration_already_on_the_base_cannot_change_its_parent(tmp_path: Path) -> None:
    chain(tmp_path)
    assert run(tmp_path)[0] == 0, "a branch that changes nothing passes"
    write(tmp_path, "0003_claims", '"0001_first"')
    code, out = run(tmp_path)
    assert code == 1 and "0003_claims" in out and "0002_runs" in out and "0001_first" in out, out
    assert "merge revision" in out, "the author is told what to add instead"
    write(tmp_path, "0003_claims", '"0002_runs"')
    write(tmp_path, "0004_cases", '"0003_claims"')
    write(tmp_path, "0005_merge", '("0004_cases", "0002_runs")')
    assert run(tmp_path)[0] == 0, "new revisions, a merge revision among them, are what the author should add"


def test_deleting_a_revision_or_changing_its_id_on_the_base_fails(tmp_path: Path) -> None:
    """A database records the id, so a revision that is gone from the chain strands it as surely as a new parent."""
    chain(tmp_path)
    (tmp_path / VERSIONS / "0002_runs.py").unlink()
    code, out = run(tmp_path)
    assert code == 1 and "0002_runs" in out, out
    write(tmp_path, "0002_runs", '"0001_first"')
    assert run(tmp_path)[0] == 0, "put back, nothing is missing"
    write(tmp_path, "0003_cases", '"0002_runs"', file="0003_claims")
    code, out = run(tmp_path)
    assert code == 1 and "0003_claims" in out, out


def test_renaming_the_file_does_not_hide_the_new_parent(tmp_path: Path) -> None:
    chain(tmp_path)
    (tmp_path / VERSIONS / "0003_claims.py").unlink()
    write(tmp_path, "0003_claims", '"0001_first"', file="0003_claims_renamed")
    code, out = run(tmp_path)
    assert code == 1 and "0003_claims" in out, out
