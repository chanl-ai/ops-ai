"""deploy/fly/rollback_safe.sh on a throwaway repository. Failure modes: a rollback offered after a deploy that added a
migration, which swaps staging to an image that refuses to start on the migrated database; a rollback refused after a
deploy of an older commit over a newer one, which is the case that needs the newer image back; and a pair of commits
that cannot be compared, which must not read as safe."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/fly/rollback_safe.sh"
MIGRATION = "services/documents-service/migrations/versions/0026_documents_jobs.py"


def commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def check(repo: Path, before: str, now: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", str(SCRIPT), before, now], cwd=repo, capture_output=True, text=True, check=False)


def start(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    return repo, commit(repo, {"app.py": "1", "services/documents-service/migrations/versions/0025_x.py": "a"})


def test_a_deploy_that_added_no_migration_may_be_rolled_back(tmp_path: Path) -> None:
    repo, before = start(tmp_path)
    now = commit(repo, {"app.py": "2"})
    assert check(repo, before, now).returncode == 0


def test_a_deploy_that_added_a_migration_is_not_rolled_back_and_the_file_is_named(tmp_path: Path) -> None:
    """Fails when the older image is offered a database it has no revision for."""
    repo, before = start(tmp_path)
    now = commit(repo, {MIGRATION: "b"})
    proc = check(repo, before, now)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert MIGRATION in proc.stdout


def test_an_older_commit_deployed_over_a_newer_one_may_be_rolled_back_to_the_newer_one(tmp_path: Path) -> None:
    """Fails when the check is symmetric: the newer image is the one that can run on the newer database."""
    repo, older = start(tmp_path)
    newer = commit(repo, {MIGRATION: "b"})
    assert check(repo, newer, older).returncode == 0


def test_commits_that_cannot_be_compared_are_not_read_as_safe(tmp_path: Path) -> None:
    repo, before = start(tmp_path)
    proc = check(repo, "0" * 40, before)
    assert proc.returncode == 2, proc.stdout + proc.stderr
