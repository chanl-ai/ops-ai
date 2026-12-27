"""stg_deploy.sh's refusals that must come before its first call to Fly, run from a copy of its scripts against a fake
`fly` that logs each call to a file. Failure modes: a pin file that cannot be read taken for no pin, so the deploy
replaces the build an open release PR is being tested on; a PG variable that is refused only at the grants step, after
the build and the machine replacement, which leaves staging on the new image without its grants; a rollback that asks
the database with one of the same variables set, or is refused over it without naming the way past, or is still refused
once told not to ask, so a bad deploy cannot be undone from that shell; and a prototype app (stg_prototype.sh) deployed
without the expiry its sweep reads, or a staging deploy that gets one. Nothing here reaches Fly or a database."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = "stgtest-app"
# The app's secrets: OPENAI_API_KEY and every ${NAME} processes.toml hands a process, so the staging env check, which
# refuses a deploy while one is unset, lets these runs through to the steps they are about.
_NEEDED = {*re.findall(r"\$\{([A-Z_][A-Z0-9_]*)\}", (ROOT / "deploy/fly/processes.toml").read_text()), "OPENAI_API_KEY"}
SECRETS = json.dumps([{"name": n} for n in sorted(_NEEDED)])
# Logs every call. The secret checks pass and any other command stops the run, so no Fly app is ever touched.
FAKE_FLY = """#!/bin/sh
echo "fly $*" >> "$FAKE_FLY_LOG"
[ "$1 $2" != "secrets list" ] || { echo "$FAKE_FLY_SECRETS"; exit 0; }
exit 99
"""
# The same, and the fly.toml a `fly deploy` is given is kept where the test reads it.
FAKE_FLY_KEEPING_TOML = FAKE_FLY.replace("exit 99", '[ "$1" != deploy ] || cp "$4" "$FAKE_TOML_COPY"\nexit 99')


def deploy(
    tmp_path: Path, pin_is_directory: bool = False, fly: str = FAKE_FLY, toml_extra: str = "", **env: str
) -> tuple[subprocess.CompletedProcess[str], str]:
    """stg_deploy.sh from a copy of the repo's scripts; its environment holds PATH, HOME and `env`, and no PG variable
    unless `env` sets one. Returns the process and the log of the fly commands it ran."""
    repo, bin_dir, conf = tmp_path / "repo", tmp_path / "bin", tmp_path / "conf"
    (repo / "deploy/fly").mkdir(parents=True)
    (repo / "deploy/host").mkdir(parents=True)
    for name in (
        "stg_deploy.sh",
        "stg_env.sh",
        "stg_db.sh",
        "fly.toml",
        "processes.toml",
        "env.sh",
        "check_staging_env.py",
    ):
        shutil.copy(ROOT / "deploy/fly" / name, repo / "deploy/fly" / name)
    # The staging env check reads processes.toml, fly.toml and env.sh from the commit and loads the host from beside it.
    shutil.copy(ROOT / "deploy/host/ops_host.py", repo / "deploy/host/ops_host.py")
    with (repo / "deploy/fly/fly.toml").open("a") as toml:
        toml.write(toml_extra)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    # The migration check compares the commit with origin/develop; the commit against itself passes.
    subprocess.run([*git, "update-ref", "refs/remotes/origin/develop", "HEAD"], check=True)
    bin_dir.mkdir()
    conf.mkdir()
    (bin_dir / "fly").write_text(fly)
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
            "FAKE_FLY_SECRETS": SECRETS,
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


def test_a_pg_variable_stops_a_checked_rollback_before_it_calls_fly_and_names_the_way_past(tmp_path: Path) -> None:
    """Fails when a rollback that asks the database goes on with a PG variable set, or when the refusal names only the
    variable and not the switch that rolls back without asking."""
    done, calls = deploy(tmp_path, STG_ROLLBACK="1", PGHOST="db.example")
    assert calls == "", calls
    assert done.returncode != 0, done.stderr
    assert "PGHOST is set" in done.stderr and "STG_ROLLBACK_UNCHECKED=1" in done.stderr, done.stderr


def test_an_unchecked_rollback_goes_on_with_a_pg_variable_set_and_reaches_fly(tmp_path: Path) -> None:
    """Fails when a rollback told not to ask the database is refused over a PG variable, or opens the proxy anyway."""
    done, calls = deploy(tmp_path, STG_ROLLBACK="1", STG_ROLLBACK_UNCHECKED="1", PGHOST="db.example")
    assert "is set in the environment" not in done.stderr, done.stderr
    assert "fly proxy" not in calls, calls
    assert f"fly machine list -a {APP}" in calls, calls


def test_a_prototype_deploy_adds_its_expiry_as_machine_metadata_and_staging_does_not(tmp_path: Path) -> None:
    """Fails when STG_PROTO_EXPIRES does not reach the fly.toml that `fly deploy` is given (the sweep then never ends
    the app), or when a deploy without it gets a metadata table."""
    kept = tmp_path / "kept.toml"
    for name, extra in (("proto", {"STG_PROTO_EXPIRES": "1797000000"}), ("staging", {})):
        deploy(tmp_path / name, fly=FAKE_FLY_KEEPING_TOML, SKIP_BUILD="1", FAKE_TOML_COPY=str(kept), **extra)
        text = kept.read_text()
        assert ('proto_expires = "1797000000"' in text) == (name == "proto"), (name, text[-200:])
        assert ("[metadata]" in text) == (name == "proto"), (name, text[-200:])
        kept.unlink()


def test_a_prototype_deploy_refuses_a_fly_toml_that_has_its_own_metadata(tmp_path: Path) -> None:
    """Fails when the expiry is appended to a second [metadata] table, which Fly would reject after the build."""
    own = '\n[metadata]\n  x = "1"\n'
    done, calls = deploy(tmp_path, toml_extra=own, SKIP_BUILD="1", STG_PROTO_EXPIRES="1797000000")
    assert done.returncode == 2, done.stderr
    assert "[metadata]" in done.stderr, done.stderr
    assert "fly deploy" not in calls, calls
