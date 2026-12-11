"""stg_deploy.sh's refusals that must come before its first call to Fly, run from a copy of its scripts against a fake
`fly` that logs each call to a file. Failure modes: a pin file that cannot be read taken for no pin, so the deploy
replaces the build an open release PR is being tested on; a PG variable that is refused only at the grants step, after
the build and the machine replacement, which leaves staging on the new image without its grants; and a rollback refused
over the same variables although it runs no psql, so a bad deploy cannot be undone from a shell that has one set.
Nothing here reaches Fly or a database."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = "stgtest-app"
# Logs every call. The secret check passes and any other command stops the run, so no Fly app is ever touched.
FAKE_FLY = """#!/bin/sh
echo "fly $*" >> "$FAKE_FLY_LOG"
[ "$1 $2" != "secrets list" ] || { echo '[{"name":"OPENAI_API_KEY"}]'; exit 0; }
exit 99
"""


def deploy(tmp_path: Path, pin_is_directory: bool = False, **env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """stg_deploy.sh from a copy of the repo's scripts; its environment holds PATH, HOME and `env`, and no PG variable
    unless `env` sets one. Returns the process and the log of the fly commands it ran."""
    repo, bin_dir, conf = tmp_path / "repo", tmp_path / "bin", tmp_path / "conf"
    (repo / "deploy/fly").mkdir(parents=True)
    for name in ("stg_deploy.sh", "stg_env.sh", "stg_db.sh", "fly.toml"):
        shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    # The migration check compares the commit with origin/develop; the commit against itself passes.
    subprocess.run([*git, "update-ref", "refs/remotes/origin/develop", "HEAD"], check=True)
    bin_dir.mkdir()
    conf.mkdir()
    (bin_dir / "fly").write_text(FAKE_FLY)
    (bin_dir / "fly").chmod(0o755)
    (conf / "staging.env").write_text(f"STG_APP_PREFIX=stgtest\nSTG_APP={APP}\nSTG_DB_APP=stgtest-db\n")
    if pin_is_directory:
        (conf / "staging-pin").mkdir()
    log = tmp_path / "fly.log"
    log.touch()
    proc = subprocess.run(
        ["sh", str(repo / "deploy/fly/stg_deploy.sh")],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "OPS_STAGING_CONFIG": str(conf),
            "FAKE_FLY_LOG": str(log),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        stdin=subprocess.DEVNULL,
    )
    return proc, log.read_text()


def test_a_pin_that_cannot_be_read_stops_the_deploy_before_it_calls_fly(tmp_path: Path) -> None:
    """Fails when an unreadable pin is read as no pin (the deploy goes on to fly) or the refusal does not say why."""
    done, calls = deploy(tmp_path, pin_is_directory=True)
    assert done.returncode == 2, done.stderr
    assert "cannot be read" in done.stderr, done.stderr
    assert calls == "", calls


def test_a_pg_variable_stops_the_deploy_before_it_calls_fly(tmp_path: Path) -> None:
    """Fails when the refusal waits for the grants step, which comes after the build and the machine replacement."""
    done, calls = deploy(tmp_path, PGHOSTADDR="127.0.0.2")
    assert done.returncode == 2, done.stderr
    assert "PGHOSTADDR is set" in done.stderr, done.stderr
    assert calls == "", calls


def test_a_rollback_goes_on_with_a_pg_variable_set_and_reaches_fly(tmp_path: Path) -> None:
    """Fails when a rollback, which runs no psql, is refused over a PG variable (no fly call is made)."""
    done, calls = deploy(tmp_path, STG_ROLLBACK="1", PGHOST="db.example")
    assert "is set in the environment" not in done.stderr, done.stderr
    assert f"fly machine list -a {APP}" in calls, calls
