"""stg_deploy.sh's refusal when the Fly secret OPENAI_API_KEY is missing, run against a fake `fly` on PATH.

The fake prints what flyctl prints: a box-drawn table with a leading space and │ columns, or JSON under --json. A check
that greps the table for `^OPENAI_API_KEY` never matches, so every deploy was refused with the secret set. Any fly
command after `secrets list` is the build; the fake stops there, so no Fly app is ever touched."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TABLE = (
    " │ NAME             │ DIGEST           │ CREATED AT │\n"
    " │ OPENAI_API_KEY   │ 3f9a1c2b4d5e6f70 │ 2d ago     │\n"
    " │ OPS_SECRETS_KEY  │ 0a1b2c3d4e5f6071 │ 9d ago     │\n"
)
FAKE_FLY = """#!/bin/sh
if [ "$1 $2" = "secrets list" ]; then
  [ -z "$FAKE_FLY_ERROR" ] || { echo "$FAKE_FLY_ERROR" >&2; exit 1; }
  case "$*" in
    *--json*) printf '%s' "$FAKE_FLY_JSON" ;;
    *) printf '%s' "$FAKE_FLY_TABLE" ;;
  esac
  exit 0
fi
echo "fake fly: reached the build" >&2
exit 99
"""


def _others() -> list[str]:
    """Every ${NAME} in processes.toml at origin/develop, the commit these runs ship (REF below), except the secret
    under test. The staging env check refuses a deploy while one is unset, so the fake app holds them all."""
    text = subprocess.run(
        ["git", "-C", str(ROOT), "show", "origin/develop:deploy/fly/processes.toml"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted({*re.findall(r"\$\{([A-Z_][A-Z0-9_]*)\}", text)} - {"OPENAI_API_KEY"})


def _deploy(tmp_path: Path, names: list[str], error: str = "") -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fly = bin_dir / "fly"
    fly.write_text(FAKE_FLY)
    fly.chmod(fly.stat().st_mode | stat.S_IXUSR)
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "staging.env").write_text("STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\n")
    table = TABLE if "OPENAI_API_KEY" in names else TABLE.replace("OPENAI_API_KEY  ", "OTHER_KEY       ")
    env = {
        # stg_deploy.sh refuses a PG* variable before it calls fly, so one in the caller's shell would end every run
        # here at the refusal.
        **{k: v for k, v in os.environ.items() if not k.startswith("PG")},
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPS_STAGING_CONFIG": str(conf),
        # The migration check before the secret check compares REF with develop; develop against itself passes on any
        # branch. STG_ALLOW_NEW_MIGRATIONS=1 skips it too, but then a snapshot (fly proxy, pg_dump) precedes the build.
        "REF": "origin/develop",
        "FAKE_FLY_JSON": json.dumps([{"Name": n} for n in [*names, *_others()]]),
        "FAKE_FLY_TABLE": table,
        "FAKE_FLY_ERROR": error,
    }
    return subprocess.run(
        ["sh", str(ROOT / "deploy/fly/stg_deploy.sh")],
        env=env,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=300,
        check=False,
    )


def test_a_set_secret_in_flys_table_lets_the_deploy_reach_the_build(tmp_path: Path) -> None:
    """Fails when the check cannot see a secret flyctl lists (the refusal message, exit 2, instead of the build)."""
    done = _deploy(tmp_path, ["OPENAI_API_KEY", "OPS_SECRETS_KEY"])
    assert "reached the build" in done.stderr, done.stderr
    assert "is not set" not in done.stderr, done.stderr


def test_a_missing_secret_refuses_before_the_build_naming_it(tmp_path: Path) -> None:
    """Fails when a deploy without the secret goes on to build, or the refusal does not name the secret."""
    done = _deploy(tmp_path, ["OPS_SECRETS_KEY"])
    assert done.returncode == 2, done.stderr
    assert "OPENAI_API_KEY is not set" in done.stderr and "reached the build" not in done.stderr, done.stderr


def test_a_fly_error_is_shown_not_hidden_behind_a_missing_secret_message(tmp_path: Path) -> None:
    """Fails when flyctl's own error (not logged in, no such app) is swallowed."""
    done = _deploy(tmp_path, [], error="Error: no access token available. Please login with 'fly auth login'")
    assert done.returncode != 0
    assert "fly auth login" in done.stderr, done.stderr
    assert "reached the build" not in done.stderr, done.stderr
