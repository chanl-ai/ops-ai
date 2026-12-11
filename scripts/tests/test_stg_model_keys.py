"""stg_model_keys.sh against a fake `fly` on PATH, by failure mode: a secret value reaching the terminal or a log, keys
issued but not set (or set before they were issued), a failed issue that still restarts the app, and a deploy that
goes on with a key models-service does not know. The fake records every call and the stdin of `secrets import`; no
Fly app is touched."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "fly" / "stg_model_keys.sh"
NAMES = ("OPS_MODELS_KEY_AGENTS", "OPS_MODELS_KEY_KB", "OPS_MODELS_KEY_DOCUMENTS")
ISSUED = (
    "OPS_MODELS_KEY_AGENTS=mk_new_agents_value\n"
    "OPS_MODELS_KEY_KB=mk_new_agents_value\n"
    "OPS_MODELS_KEY_DOCUMENTS=mk_new_documents_value\n"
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
    printf 'key purpose:agents: issued, budget 25\\r\\n'
    cat "$FAKE_DIR/connect.out"
    exit "${FAKE_CONNECT_EXIT:-0}" ;;
  *check_model_keys.py*)
    # The second call is the one after the secrets were set.
    cat "$FAKE_DIR/check.out"
    exit "${FAKE_CHECK_EXIT:-0}" ;;
esac
exit 0
"""


def run(
    tmp_path: Path,
    *args: str,
    connect_out: str = ISSUED,
    connect_exit: int = 0,
    check_out: str = "",
    check_exit: int = 0,
    budget: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    bin_dir, fake, conf = tmp_path / "bin", tmp_path / "fake", tmp_path / "conf"
    for d in (bin_dir, fake, conf):
        d.mkdir()
    fly = bin_dir / "fly"
    fly.write_text(FAKE_FLY)
    fly.chmod(fly.stat().st_mode | stat.S_IXUSR)
    (conf / "staging.env").write_text("STG_APP_PREFIX=stgtest\nSTG_APP=stgtest-app\nSTG_DB_APP=stgtest-db\n")
    # What an old, dead issue left behind, and a line that is not a key.
    (conf / "staging-models.env").write_text("OPS_MODELS_KEY_AGENTS=mk_dead_old\nOTHER=kept\n")
    (fake / "connect.out").write_text(connect_out)
    (fake / "check.out").write_text(check_out or "".join(f"ok model key {n}: models-service knows it\n" for n in NAMES))
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPS_STAGING_CONFIG": str(conf),
        "FAKE_DIR": str(fake),
        "FAKE_CONNECT_EXIT": str(connect_exit),
        "FAKE_CHECK_EXIT": str(check_exit),
        **({"BUDGET": budget} if budget else {}),
    }
    done = subprocess.run(
        ["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True, cwd=ROOT, timeout=120, check=False
    )
    return done, fake, conf


def calls(fake: Path) -> list[str]:
    return (fake / "calls.log").read_text().splitlines()


def test_issued_secrets_are_set_after_issue_and_never_printed_or_logged(tmp_path: Path) -> None:
    """Fails when a value reaches the terminal or the call log (argv is visible to every process), when the app is
    restarted before the keys exist, or when the owner's local file keeps the dead value one-secrets would restore."""
    done, fake, conf = run(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (fake / "imported.env").read_text() == ISSUED
    shown = done.stdout + done.stderr + (fake / "calls.log").read_text()
    assert "mk_" not in shown, "a secret value was printed or passed on a command line"
    log = calls(fake)
    issue = next(i for i, c in enumerate(log) if "connect_model.py" in c)
    imported = next(i for i, c in enumerate(log) if c.startswith("secrets import"))
    checked = max(i for i, c in enumerate(log) if "check_model_keys.py" in c)
    assert issue < imported < checked, log
    models = conf / "staging-models.env"
    assert models.read_text() == f"OTHER=kept\n{ISSUED}"
    assert stat.S_IMODE(models.stat().st_mode) == 0o600
    assert "ok model key OPS_MODELS_KEY_KB" in done.stdout


def test_the_issue_runs_keys_only_with_agents_signing_key_and_the_budget(tmp_path: Path) -> None:
    """Fails when the issue would sign in, rebind the provider or add an alias (it must run keys-only), or sign with
    a key the running services do not hold."""
    _, fake, _ = run(tmp_path, budget="7")
    (issue,) = [c for c in calls(fake) if c.startswith("ssh console") and "connect_model.py" in c]
    assert "--keys-only" in issue and "--budget 7" in issue
    assert "OPS_SERVICE_SIGNING_KEY=$OPS_SVC_KEY_AGENTS" in issue
    assert "OPS_SERVICE_SIGNING_KID=svc-agents-1" in issue
    assert "--alias" not in issue and "--password-stdin" not in issue


def test_a_failed_issue_sets_nothing_and_does_not_restart_the_app(tmp_path: Path) -> None:
    """Fails when half-issued keys are set (the restart would then break a working purpose) or the error is hidden."""
    done, fake, conf = run(
        tmp_path,
        connect_out="OPS_MODELS_KEY_AGENTS=mk_half_issued\nPOST /v1/models/keys: 500 boom\n",
        connect_exit=1,
    )
    assert done.returncode != 0
    assert not any(c.startswith("secrets import") for c in calls(fake))
    assert "boom" in done.stdout + done.stderr and "mk_" not in done.stdout + done.stderr
    assert (conf / "staging-models.env").read_text() == "OPS_MODELS_KEY_AGENTS=mk_dead_old\nOTHER=kept\n"


def test_keys_that_still_fail_after_they_were_set_fail_the_run(tmp_path: Path) -> None:
    """Fails when the run ends green although models-service still refuses a key (a swallowed exit status)."""
    done, _, _ = run(
        tmp_path,
        check_out="ok model key OPS_MODELS_KEY_AGENTS: models-service knows it\n",
        check_exit=0,
    )
    assert done.returncode != 0, "two of three keys were never confirmed"


def test_the_deploy_check_stops_naming_the_secret_and_the_command(tmp_path: Path) -> None:
    """Fails when a deploy goes on to the smoke with a key models-service does not know, or the stop does not say
    which secret or how to repair it."""
    fail = "FAIL model key OPS_MODELS_KEY_DOCUMENTS: models-service does not know it (401 invalid_key)\n"
    done, fake, _ = run(
        tmp_path,
        "check",
        check_out="ok model key OPS_MODELS_KEY_AGENTS: x\nok model key OPS_MODELS_KEY_KB: x\n" + fail,
        check_exit=1,
    )
    out = done.stdout + done.stderr
    assert done.returncode == 1
    assert "FAIL model key OPS_MODELS_KEY_DOCUMENTS" in out and "make stg-model-keys" in out, out
    assert not any("connect_model.py" in c or c.startswith("secrets import") for c in calls(fake)), (
        "check must not issue"
    )
    # The deployed image may predate the script (a rollback), so the check runs this checkout's copy.
    assert any(c.startswith("ssh sftp put") and "check_model_keys.py" in c for c in calls(fake)), calls(fake)
    assert any("python3 /tmp/stg-model-keys/check_model_keys.py" in c for c in calls(fake)), calls(fake)


def test_the_deploy_check_passes_when_every_key_is_known(tmp_path: Path) -> None:
    done, _, _ = run(tmp_path, "check")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("ok model key") == 3


def test_a_secret_that_follows_other_text_never_reaches_the_terminal(tmp_path: Path) -> None:
    """Fails when the filter knows only lines that start with the secret's name. The script deletes carriage returns
    from the machine's output, so a progress line that ends in a bare one joins the next line; a secret that follows
    any other text is then shown."""
    glued = (
        "Connecting... complete OPS_MODELS_KEY_AGENTS=mk_glued_value\n"
        "Progress 50%\rOPS_MODELS_KEY_KB=mk_joined_by_return\n"
        "POST /v1/models/keys: 500 boom\n"
    )
    done, _, _ = run(tmp_path, connect_out=glued, connect_exit=1)
    shown = done.stdout + done.stderr
    # The error line must still show, which also proves the run got as far as printing the machine's output.
    assert "boom" in shown, shown
    leaked = [v for v in ("mk_glued_value", "mk_joined_by_return") if v in shown]
    assert not leaked, f"secret values reached the terminal: {leaked}"


def test_keys_issued_but_not_readable_fail_the_run_and_are_not_called_working(tmp_path: Path) -> None:
    """Fails when the machine reports a key issued (its status line) yet no line matches the strict secret pattern,
    and the run ends green saying every key already works: the old secret is dead, nothing holds the new one, and the
    owner is told nothing was needed."""
    unreadable = (
        "OPS_MODELS_KEY_AGENTS=mk_new_agents_value (new)\nOPS_MODELS_KEY_DOCUMENTS=mk_new_documents_value (new)\n"
    )
    done, _, _ = run(tmp_path, connect_out=unreadable)
    out = done.stdout + done.stderr
    assert done.returncode != 0, out
    assert "already works" not in out, out
    assert "failed" in out.lower() or "could not be read" in out.lower(), out
    assert "mk_" not in out, "an unreadable secret line was shown to find out why"
