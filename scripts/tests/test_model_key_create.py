"""`make model-key-create` and `make model-key-revoke` (stg_model_keys.sh, modes gateway and revoke) against a fake
`fly` on PATH: the key an outside client or a local stack presents to staging's model gateway must reach one private
file on this computer and nowhere else, and a bad request must stop before it touches the app. The fake records every
call; no Fly app is touched."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "fly" / "stg_model_keys.sh"
ISSUED = (
    "key outside:acme-agent: issued, cap 5, 60 a minute, expires 2026-12-21\nOPS_MODEL_KEY=mk_the_client_key_value\n"
)
FAKE_FLY = """#!/bin/sh
echo "$*" >> "$FAKE_DIR/calls.log"
case "$1 $2" in
  "machine list") echo m1; exit 0 ;;
  "machine start" | "ssh sftp") exit 0 ;;
  "secrets import") cat > "$FAKE_DIR/imported.env"; exit 0 ;;
esac
cmd=""
while [ $# -gt 0 ]; do [ "$1" = "-C" ] && { cmd=$2; break; }; shift; done
case "$cmd" in
  *connect_model.py*)
    cat "$FAKE_DIR/connect.out"
    exit "${FAKE_CONNECT_EXIT:-0}" ;;
esac
exit 0
"""


def run(
    tmp_path: Path,
    mode: str = "gateway",
    *,
    connect_out: str = ISSUED,
    connect_exit: int = 0,
    existing_key_file: bool = False,
    **given: str,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    bin_dir, fake, conf = tmp_path / "bin", tmp_path / "fake", tmp_path / "conf"
    for d in (bin_dir, fake, conf):
        d.mkdir(parents=True)
    fly = bin_dir / "fly"
    fly.write_text(FAKE_FLY)
    fly.chmod(fly.stat().st_mode | stat.S_IXUSR)
    (conf / "staging.env").write_text("STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\n")
    (conf / "staging-models.env").write_text("OPS_MODELS_KEY_AGENTS=mk_internal_untouched\n")
    if existing_key_file:
        (conf / "model-key-staging").write_text("mk_the_old_key\n")
    (fake / "connect.out").write_text(connect_out)
    (fake / "calls.log").write_text("")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPS_STAGING_CONFIG": str(conf),
        "FAKE_DIR": str(fake),
        "FAKE_CONNECT_EXIT": str(connect_exit),
        **{"ENV": "staging", "NAME": "acme-agent", "CAP": "5", "RATE": "60", **given},
    }
    done = subprocess.run(
        ["sh", str(SCRIPT), mode], env=env, capture_output=True, text=True, cwd=ROOT, timeout=120, check=False
    )
    return done, fake, conf


def calls(fake: Path) -> list[str]:
    return (fake / "calls.log").read_text().splitlines()


def test_the_key_goes_to_one_private_file_and_never_to_a_terminal_a_log_or_a_secret(tmp_path: Path) -> None:
    """Fails when the key's value is printed, put on a command line (visible to every process), set as a Fly secret
    (which restarts the app), or written to a file anyone else can read; or when the run asks the machine for a key
    that has no cap, no rate or no expiry."""
    done, fake, conf = run(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    key_file = conf / "model-key-staging"
    assert key_file.read_text() == "mk_the_client_key_value\n"
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    shown = done.stdout + done.stderr + (fake / "calls.log").read_text()
    assert "mk_" not in shown, "the key's value was printed or passed on a command line"
    assert not any(c.startswith("secrets import") for c in calls(fake)), "a client key was set as an app secret"
    assert (conf / "staging-models.env").read_text() == "OPS_MODELS_KEY_AGENTS=mk_internal_untouched\n"
    (issue,) = [c for c in calls(fake) if c.startswith("ssh console") and "connect_model.py" in c]
    for part in ("--keys-only", "--gateway-key acme-agent", "--budget 5", "--rate-limit 60", "--expires-days 7"):
        assert part in issue, f"{part!r} missing from {issue}"
    assert "--secrets-file" in issue and "--password-stdin" not in issue


@pytest.mark.parametrize(
    ("given", "why"),
    [
        ({"NAME": "Acme Agent"}, "a name that is not a plain word"),
        ({"NAME": ""}, "no name"),
        ({"CAP": "five"}, "a cap that is not a number"),
        ({"CAP": "0"}, "a cap of nothing"),
        ({"RATE": "0"}, "no calls a minute"),
        ({"RATE": "fast"}, "a rate that is not a number"),
        ({"ENV": "production"}, "an environment this does not know"),
        ({"EXPIRES_DAYS": "400"}, "an expiry past the longest one"),
    ],
)
def test_a_request_that_cannot_be_right_stops_before_the_app_is_touched(
    tmp_path: Path, given: dict[str, str], why: str
) -> None:
    """Fails when a bad name, cap, rate, expiry or environment reaches fly (a key would be made that the person did not
    mean to make, or on the wrong app)."""
    done, fake, conf = run(tmp_path, **given)
    assert done.returncode == 2, f"{why}: {done.stdout + done.stderr}"
    assert calls(fake) == [], f"{why}: fly was called"
    assert not (conf / "model-key-staging").exists()


def test_an_existing_key_file_is_not_replaced_unless_asked_and_a_refusal_leaves_none(tmp_path: Path) -> None:
    """Fails when a second run overwrites a key file whose key a client may still use (the only copy of its value is
    lost), or when a refused or failed issue leaves a file that holds no key. The machine's reason must reach the
    terminal, and the value must not."""
    kept, fake, conf = run(tmp_path / "kept", existing_key_file=True)
    assert kept.returncode == 2 and "REPLACE=1" in kept.stdout + kept.stderr, kept.stdout + kept.stderr
    assert calls(fake) == [] and (conf / "model-key-staging").read_text() == "mk_the_old_key\n"
    refused = "model key refused: outside:acme-agent exists; revoke it first with make model-key-revoke\n"
    failed, _, conf = run(tmp_path / "failed", connect_out=refused + "OPS_MODEL_KEY=mk_half\n", connect_exit=1)
    shown = failed.stdout + failed.stderr
    assert failed.returncode != 0 and "outside:acme-agent exists" in shown, shown
    assert "mk_" not in shown and not (conf / "model-key-staging").exists()
    replaced, _, conf = run(tmp_path / "replaced", existing_key_file=True, REPLACE="1")
    assert replaced.returncode == 0 and (conf / "model-key-staging").read_text() == "mk_the_client_key_value\n"


def test_revoking_asks_the_machine_to_end_the_key_and_prints_no_value(tmp_path: Path) -> None:
    """Fails when the revoke issues a key instead, sets a secret, or shows the replacement secret the rotation makes."""
    done, fake, conf = run(
        tmp_path,
        "revoke",
        connect_out="key outside:acme-agent: revoked; its secret no longer works\nOPS_MODEL_KEY=mk_replacement\n",
        existing_key_file=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    (revoke,) = [c for c in calls(fake) if c.startswith("ssh console") and "connect_model.py" in c]
    assert "--revoke-gateway-key acme-agent" in revoke and "--gateway-key acme-agent" not in revoke.replace(
        "--revoke-gateway-key", ""
    )
    assert "outside:acme-agent: revoked" in done.stdout
    assert "mk_" not in done.stdout + done.stderr + (fake / "calls.log").read_text()
    assert not any(c.startswith("secrets import") for c in calls(fake))
    assert (conf / "model-key-staging").read_text() == "mk_the_old_key\n", "revoke must not touch the local file"
